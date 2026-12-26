"""Run one unattended upgrade pass and append everything to the log file.

A pass is: `brew update`, formula upgrade, the configured post-upgrade
commands, then only the casks the gate accepts. Each step has its own
timeout and a failing step never stops the later ones; the exit code is
non-zero when any step failed.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import selectors
import signal
import stat
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from brew_autoupgrade import brew as brew_mod
from brew_autoupgrade.cask_gate import TOKEN_RE, GateContext, Selection, select

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from brew_autoupgrade.config import Config
    from brew_autoupgrade.paths import Paths

UPDATE_TIMEOUT = 1800
UPGRADE_TIMEOUT = 7200
LOG_MAX_BYTES = 1_000_000
KILL_GRACE_SECONDS = 30


@dataclass
class Logger:
    """Append timestamped lines to one log file, keeping one previous copy.

    The log is created with 0600 because a configured command's argv is
    written to it and may carry a token.
    """

    path: Path

    def write(self, message: str) -> None:
        """Append one timestamped line."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._rotate()
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.path, flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                message = "log path is not a regular file"
                raise OSError(message)
            # os.open's mode only applies on creation; tighten a log left wider.
            os.fchmod(fd, 0o600)
            message = "\\n".join(message.splitlines())
            handle.write(f"{stamp} {message}\n")

    def _rotate(self) -> None:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISREG(info.st_mode) and info.st_size > LOG_MAX_BYTES:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                os.fchmod(fd, 0o600)
                self.path.replace(self.path.with_name(self.path.name + ".1"))
            finally:
                os.close(fd)


@dataclass(frozen=True)
class Step:
    """One external command in a pass."""

    label: str
    argv: tuple[str, ...]
    timeout: int


@contextlib.contextmanager
def exclusive_lock(path: Path) -> Iterator[bool]:
    """Yield True while holding an exclusive lock, False when another run holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def brew_steps(brew: Path, config: Config) -> list[Step]:
    """Return the steps that run before casks are considered."""
    steps = [
        Step("brew update", (str(brew), "update"), UPDATE_TIMEOUT),
        Step("brew upgrade formulae", (str(brew), "upgrade", "--formula", "-y"), UPGRADE_TIMEOUT),
    ]
    steps += [Step("post-upgrade command", tuple(command), UPGRADE_TIMEOUT) for command in config.post_upgrade_commands]
    return steps


def cask_step(brew: Path, selection: Selection) -> Step | None:
    """Return the cask upgrade step, or None when the gate allowed nothing."""
    if not selection.allowed:
        return None
    # --no-quit: a background job must not drive other apps through AppleScript,
    # which can raise a permission prompt or wait on a save dialog. The bundle
    # on disk is still replaced; a running app picks it up when restarted.
    # --require-sha and --skip-cask-deps keep the upgrade to what the gate saw.
    # "--" ends the option list so no cask name can be read as a flag.
    argv = (
        str(brew),
        "upgrade",
        "--cask",
        "-y",
        "--no-quit",
        "--require-sha",
        "--skip-cask-deps",
        "--",
        *selection.allowed,
    )
    return Step("brew upgrade casks", argv, UPGRADE_TIMEOUT)


def _drain(proc: subprocess.Popen[bytes], emit: Callable[[str], None], deadline: float, pending: bytearray) -> None:
    # Check the same deadline even under continuous output or after early EOF.
    after_cr = False
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while (remaining := deadline - time.monotonic()) > 0 and selector.select(remaining):
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            if after_cr and chunk.startswith(b"\n"):
                chunk = chunk[1:]
            after_cr = chunk.endswith(b"\r")
            for part in chunk.splitlines(keepends=True):
                pending.extend(part)
                if part.endswith((b"\n", b"\r")):
                    emit("    " + pending.rstrip(b"\r\n").decode(errors="replace"))
                    pending.clear()
        else:
            raise subprocess.TimeoutExpired(proc.args, 0)
    if pending:
        emit("    " + pending.decode(errors="replace"))
        pending.clear()
    proc.wait(timeout=max(0, deadline - time.monotonic()))


def _capture(proc: subprocess.Popen[bytes], logger: Logger, step: Step) -> tuple[int, OSError | None]:
    pending = bytearray()
    failure = None

    def emit(message: str) -> None:
        nonlocal failure
        if failure is None:
            try:
                logger.write(message)
            except OSError as exc:
                # Killing an upgrade on log failure can interrupt Homebrew's rollback.
                failure = exc

    with proc.stdout:
        try:
            _drain(proc, emit, time.monotonic() + step.timeout, pending)
        except subprocess.TimeoutExpired:
            emit(f"--- {step.label} timed out after {step.timeout}s; killing process group")
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            try:
                _drain(proc, emit, time.monotonic() + KILL_GRACE_SECONDS, pending)
            except subprocess.TimeoutExpired:
                if pending:
                    emit("    " + pending.decode(errors="replace"))
                emit(f"--- {step.label} pipes still held after kill; abandoning output")
                proc.kill()
                proc.wait()
            return 124, failure
        return proc.returncode, failure


def run_step(logger: Logger, step: Step, env: dict[str, str]) -> int:
    """Run one step, log its output, and return its exit code.

    The step runs in its own process group so a timeout kills the whole tree:
    brew spawns git, curl and the formulae's own scripts, and a killed brew
    alone would leave them writing to the log and holding the lock's lockfile.
    """
    logger.write(f"--- {step.label}: {' '.join(step.argv)}")
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv comes from config or fixed brew args
            list(step.argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        logger.write(f"    {exc}")
        logger.write(f"--- {step.label} exit=127")
        return 127

    try:
        code, log_error = _capture(proc, logger, step)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise
    if log_error is not None:
        message = f"could not log {step.label} (step exited with code {code}): {log_error}"
        raise RuntimeError(message) from log_error
    logger.write(f"--- {step.label} exit={code}")
    return code


def run_steps(logger: Logger, steps: list[Step], env: dict[str, str]) -> int:
    """Run every step in order and return how many failed."""
    failures = 0
    for step in steps:
        failures += run_step(logger, step, env) != 0
    return failures


def pick_casks(brew: Path) -> Selection:
    """Ask brew which casks are outdated and return the gate's decision."""
    outdated = brew_mod.outdated_casks(brew)
    if not outdated:
        return Selection((), ())
    taps = {cask["tap"] for cask in outdated if isinstance(cask.get("tap"), str)}
    caskroom = brew_mod.caskroom(brew)
    context = GateContext(
        official_taps=brew_mod.official_taps(brew, taps),
        caskroom=caskroom,
    )
    # brew runs the uninstall stanza recorded in the installed receipt, not
    # the one in the current definition, so both have to pass the gate. Only
    # tokens that already passed the name check become a path segment, and a
    # renamed cask's receipt may still sit under an old token.
    receipts = {
        cask["token"]: brew_mod.receipt_uninstall_artifacts(
            caskroom,
            cask["token"],
            tuple(t for t in cask.get("old_tokens") or [] if isinstance(t, str)),
        )
        for cask in outdated
        if isinstance(cask.get("token"), str) and TOKEN_RE.match(cask["token"])
    }
    return select(outdated, context, receipts)


def run_pass(brew: Path, config: Config, logger: Logger) -> int:
    """Run every step for one pass; return 0 when all of them succeeded."""
    env = brew_mod.brew_env(brew)
    failures = run_steps(logger, brew_steps(brew, config), env)

    try:
        selection = pick_casks(brew)
    except brew_mod.BrewError as exc:
        logger.write(f"error: cannot list outdated casks: {exc}")
        return 1

    for skipped in selection.skipped:
        logger.write(f"skip {skipped.token}: {skipped.reason}")
    step = cask_step(brew, selection)
    if step is None:
        logger.write("no outdated cask passed the safety gate" if selection.skipped else "no outdated casks")
        return 1 if failures else 0
    failures += run_step(logger, step, env) != 0
    return 1 if failures else 0


def run_once(paths: Paths, config: Config, logger: Logger) -> int:
    """Run one full pass under the lock; return 0 when every step succeeded.

    A run that cannot take the lock exits non-zero: the schedule fires once a
    day, so a skipped pass must show up as a failure rather than look like a
    successful no-op.
    """
    with exclusive_lock(paths.lock_file) as acquired:
        if not acquired:
            logger.write("another run holds the lock; exiting")
            return 1
        logger.write("=== start ===")
        try:
            brew = brew_mod.find_brew()
        except brew_mod.BrewError as exc:
            logger.write(f"error: {exc}")
            return 1
        code = run_pass(brew, config, logger)
        logger.write("=== done ===")
        return code
