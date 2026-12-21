"""Locate Homebrew and read its JSON output.

Every decision is made from what brew reports at that moment; nothing is
cached between runs, so a newly outdated cask or a changed tap is seen on
the next pass.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

# Where brew installs itself by default, searched when PATH has no brew.
BREW_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin")

# Environment for every brew call. Auto-update is off because the runner runs
# `brew update` itself as the first step. Sudo is disabled because a launchd
# job has nobody to type a password: a step that needs root must fail loudly
# instead of hanging on a prompt.
BREW_ENV = {
    "HOMEBREW_NO_AUTO_UPDATE": "1",
    "HOMEBREW_NO_ANALYTICS": "1",
    "HOMEBREW_NO_ENV_HINTS": "1",
    "HOMEBREW_NO_SUDO": "1",
}

DETAIL_LIMIT = 500


class BrewError(RuntimeError):
    """Raised when brew is missing or prints something the runner cannot read."""


def _fail(argv: list[str], detail: str) -> BrewError:
    """Build a BrewError naming the command that failed."""
    return BrewError(f"{' '.join(argv)}: {detail}")


def find_brew() -> Path:
    """Return the brew executable, or raise BrewError when none is found."""
    directories = os.environ.get("PATH", "").split(os.pathsep)
    for directory in (*directories, *BREW_DIRS):
        if not directory:
            continue
        candidate = Path(directory) / "brew"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    message = "brew executable not found on PATH or in the default install locations"
    raise BrewError(message)


DEFAULT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def brew_env(brew: Path) -> dict[str, str]:
    """Return the environment for brew and for commands brew installs.

    launchd starts a job with a minimal PATH and no guarantee of one at all,
    so the brew directory is put first and the standard system directories
    are kept: formulae such as a version manager need to be found by the
    post-upgrade commands even when the job never saw a login shell.
    """
    env = dict(os.environ)
    path = env.get("PATH") or DEFAULT_PATH
    prefix = str(brew.parent)
    if path.split(os.pathsep)[0] != prefix:
        path = f"{prefix}{os.pathsep}{path}"
    env["PATH"] = path
    env.update(BREW_ENV)
    return env


def _run(brew: Path, args: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Run one brew command with closed stdin and return the completed process."""
    argv = [str(brew), *args]
    try:
        return subprocess.run(  # noqa: S603 - argv is a fixed list, never shell-interpreted
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=brew_env(brew),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        message = f"timed out after {timeout}s"
        raise _fail(argv, message) from exc
    except OSError as exc:
        message = f"could not start: {exc}"
        raise _fail(argv, message) from exc


def run_json(brew: Path, args: list[str], timeout: int = 600) -> object:
    """Run brew with JSON output and return the parsed document."""
    proc = _run(brew, args, timeout)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:DETAIL_LIMIT]
        message = f"exited {proc.returncode}: {detail}"
        raise _fail([str(brew), *args], message)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        message = f"did not print JSON: {exc}"
        raise _fail([str(brew), *args], message) from exc


def caskroom(brew: Path) -> str:
    """Return brew's cask staging directory, e.g. /opt/homebrew/Caskroom."""
    proc = _run(brew, ["--caskroom"], 60)
    value = proc.stdout.strip()
    if proc.returncode != 0 or not value:
        detail = (proc.stderr or "").strip()[:DETAIL_LIMIT]
        message = f"exited {proc.returncode}: {detail}"
        raise _fail([str(brew), "--caskroom"], message)
    return value


def installed_casks(brew: Path) -> list[dict[str, Any]]:
    """Return brew's metadata for every installed cask, outdated flag included."""
    document = run_json(brew, ["info", "--cask", "--json=v2", "--installed"])
    casks = document.get("casks") if isinstance(document, dict) else None
    if not isinstance(casks, list):
        message = "brew info --cask --json=v2 --installed returned no casks array"
        raise BrewError(message)
    return [cask for cask in casks if isinstance(cask, dict)]


def outdated_casks(brew: Path) -> list[dict[str, Any]]:
    """Return metadata for installed casks brew reports as outdated."""
    return [cask for cask in installed_casks(brew) if cask.get("outdated") is True]


def _plain_token(token: str) -> bool:
    """True for a token that is exactly one safe path segment."""
    return bool(token) and token not in (".", "..") and not set(token) & set("/\\\0\r\n")


def _receipt_artifacts(text: str) -> list[object] | None:
    """Return the receipt's uninstall artifacts, or None when unreadable.

    A receipt that records uninstall flight blocks means brew keeps a Ruby
    caskfile and evaluates it during an upgrade; that code cannot be checked
    here, so the receipt counts as unreadable and the cask is skipped.
    """
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or raw.get("uninstall_flight_blocks"):
        return None
    artifacts = raw.get("uninstall_artifacts")
    if artifacts is None:
        return []
    return artifacts if isinstance(artifacts, list) else None


def _full_token_name(token: str) -> str:
    """Return the bare token brew derives from a possibly qualified name.

    brew splits into at most three fields and takes the third, keeping the
    rest of the name intact; a name without two slashes is kept as it is.
    """
    _, first, rest = token.partition("/")
    if not first:
        return token
    _, second, tail = rest.partition("/")
    return tail if second else token


def _installed_caskfile(caskroom: str, tokens: list[str]) -> tuple[str, Path] | None:
    """Return the caskfile brew would load, and the token it lives under.

    brew checks the cask's own directory first and then each old token's,
    skipping symlinked directories; within a directory it takes the newest
    timestamp and the first of json, internal.json, rb that exists. An old
    token may be a full name, in which case brew keeps the third part.
    """
    for candidate in tokens:
        token = _full_token_name(candidate)
        if not _plain_token(token):
            continue
        directory = Path(caskroom) / token
        if not directory.is_dir() or directory.is_symlink():
            continue
        # brew's Pathname.glob skips dot-prefixed names at every level.
        metadata = directory / ".metadata"
        stamps = [
            path
            for path in metadata.glob("*/*")
            if not any(part.startswith(".") for part in path.relative_to(metadata).parts)
        ]
        if not stamps:
            continue
        newest = max(stamps, key=lambda path: path.name)
        for suffix in ("json", "internal.json", "rb"):
            path = newest / "Casks" / f"{token}.{suffix}"
            if path.exists():
                return token, path
    return None


def _json_carries_artifacts(path: Path) -> bool:
    """True when a JSON caskfile declares its own artifacts.

    brew prefers a caskfile's artifacts over the receipt's, so those would be
    what runs on upgrade and they cannot be checked here.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return True
    if not isinstance(raw, dict):
        return True
    artifacts = raw.get("artifacts")
    return bool(artifacts) if isinstance(artifacts, list) else artifacts is not None


def _caskfile_artifacts(found: tuple[str, Path], caskroom: str) -> list[object] | None:
    """Return the artifacts brew runs for an installed caskfile.

    A Ruby caskfile or an internal JSON is evaluated by brew and cannot be
    checked here; a JSON caskfile that declares its own artifacts takes
    precedence over the receipt, so that one cannot be checked either.
    """
    found_token, caskfile = found
    if caskfile.suffix == ".rb" or caskfile.name.endswith(".internal.json"):
        return None
    if _json_carries_artifacts(caskfile):
        return None
    receipt = Path(caskroom) / found_token / ".metadata" / "INSTALL_RECEIPT.json"
    try:
        text = receipt.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        return None
    return _receipt_artifacts(text)


def receipt_uninstall_artifacts(
    caskroom: str, token: str, old_tokens: tuple[str, ...] = ()
) -> list[object] | None:
    """Return the uninstall artifacts brew will run for this cask.

    brew runs the uninstall stanza recorded in the installed receipt during an
    upgrade, not the one in the current tap definition, so the gate has to
    read both. It finds that receipt through the installed caskfile, which may
    live under an old token after a rename, so the same search is repeated
    here.

    An empty list means there is nothing to check: either no caskfile is
    installed or the receipt records no uninstall artifacts, and brew then
    falls back to the current definition, which the gate checks anyway.
    None means the caskfile or receipt cannot be checked - it is Ruby, an
    internal JSON, a JSON that declares its own artifacts, or a token that
    is not a plain name - and the gate skips the cask because it cannot tell
    what brew would run.
    """
    if not _plain_token(token):
        return None
    candidates = [token, *old_tokens]
    found = _installed_caskfile(caskroom, candidates)
    if found is not None:
        return _caskfile_artifacts(found, caskroom)
    # A candidate whose name is not one path segment cannot be looked up the
    # way brew does, so what brew would load is unknown.
    if any(not _plain_token(_full_token_name(candidate)) for candidate in candidates):
        return None
    return []


def official_taps(brew: Path, taps: set[str]) -> frozenset[str]:
    """Return the subset of taps Homebrew itself marks as official."""
    if not taps:
        return frozenset()
    document = run_json(brew, ["tap-info", "--json", *sorted(taps)])
    entries = document if isinstance(document, list) else []
    return frozenset(
        entry["name"]
        for entry in entries
        if isinstance(entry, dict) and entry.get("official") is True and isinstance(entry.get("name"), str)
    )
