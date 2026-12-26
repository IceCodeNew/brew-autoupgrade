"""Command line entry point for the unattended Homebrew upgrade runner."""

from __future__ import annotations

import argparse
import errno
import os
import plistlib
import shutil
import stat
import sys
from pathlib import Path

from brew_autoupgrade import brew as brew_mod
from brew_autoupgrade import config as config_mod
from brew_autoupgrade import launchd, status
from brew_autoupgrade.paths import Paths
from brew_autoupgrade.runner import Logger, pick_casks, run_once


def _paths() -> Paths:
    return Paths(Path.home())


def _checkout() -> Path:
    """Return the checkout this process was started from."""
    return Path(__file__).resolve().parent.parent


def _install_copy(paths: Paths) -> Path:
    """Copy the package and entry point to install_dir and return the entry point.

    The LaunchAgent must not run code out of a git working tree: a pull or a
    branch switch would silently change what runs every day. Re-running
    `install` after a pull refreshes the copy.

    The old copy is moved aside rather than deleted first, so a failure in
    between leaves the previous install recoverable instead of a plist that
    points at nothing.
    """
    source = _checkout()
    staging = paths.install_dir.with_name(paths.install_dir.name + ".new")
    previous = paths.install_dir.with_name(paths.install_dir.name + ".old")
    for leftover in (staging, previous):
        if leftover.exists():
            shutil.rmtree(leftover)
    shutil.copytree(source / "brew_autoupgrade", staging / "brew_autoupgrade")
    (staging / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "bin" / "brew-autoupgrade", staging / "bin" / "brew-autoupgrade")
    if paths.install_dir.exists():
        paths.install_dir.replace(previous)
    try:
        staging.replace(paths.install_dir)
    except OSError:
        if previous.exists() and not paths.install_dir.exists():
            previous.replace(paths.install_dir)
        raise
    if previous.exists():
        shutil.rmtree(previous)
    return paths.program


def _say(line: str) -> None:
    """Print one line to stdout."""
    sys.stdout.write(line + "\n")


def installed_schedule(paths: Paths) -> tuple[int, int]:
    """Return the schedule already written in the plist, or the defaults.

    A plist that cannot be read is treated as absent: the schedule is
    rewritten by the caller anyway, so a corrupt file must not block install.
    """
    defaults = (launchd.DEFAULT_HOUR, launchd.DEFAULT_MINUTE)
    if not paths.plist.exists():
        return defaults
    try:
        with paths.plist.open("rb") as handle:
            interval = plistlib.load(handle).get("StartCalendarInterval", {})
        if not isinstance(interval, dict):
            return defaults
        hour = int(interval.get("Hour", launchd.DEFAULT_HOUR))
        minute = int(interval.get("Minute", launchd.DEFAULT_MINUTE))
    except (plistlib.InvalidFileException, ValueError, TypeError, OSError, AttributeError):
        return defaults
    return hour, minute


def command_run(_args: argparse.Namespace) -> int:
    """Run one upgrade pass."""
    paths = _paths()
    logger = Logger(paths.log_file)
    try:
        config = config_mod.load(paths.config)
    except config_mod.ConfigError as exc:
        logger.write(f"error: could not load configuration: {exc}")
        return 1
    return run_once(paths, config, logger)


def command_gate(_args: argparse.Namespace) -> int:
    """Print the safety gate's decision for currently outdated casks."""
    selection = pick_casks(brew_mod.find_brew())
    for token in selection.allowed:
        _say(f"upgrade {token}")
    for skipped in selection.skipped:
        _say(f"skip {skipped.token}: {skipped.reason}")
    return 0


def command_install(args: argparse.Namespace) -> int:
    """Write the plist and load it, keeping the existing schedule unless overridden."""
    paths = _paths()
    entry = _checkout() / "bin" / "brew-autoupgrade"
    if not entry.is_file():
        _say(f"error: {entry} is missing; run this from a checkout of the repository")
        return 1
    if not paths.config.exists():
        config_mod.save(paths.config, config_mod.Config())
    hour, minute = installed_schedule(paths)
    if args.hour is not None:
        hour = args.hour
    if args.minute is not None:
        minute = args.minute
    if not 0 <= hour <= launchd.LAST_HOUR or not 0 <= minute <= launchd.LAST_MINUTE:
        _say(f"error: schedule {hour:02d}:{minute:02d} is out of range")
        return 1
    program = _install_copy(paths)
    launchd.write(paths, program, hour, minute)
    launchd.bootstrap(paths)
    _say(f"installed {paths.plist}")
    _say(f"program {program}")
    _say(f"config {paths.config}")
    _say(f"runs daily at {hour:02d}:{minute:02d}")
    return 0


def command_uninstall(_args: argparse.Namespace) -> int:
    """Unload the LaunchAgent and delete its plist."""
    paths = _paths()
    launchd.bootout()
    paths.plist.unlink(missing_ok=True)
    _say(f"removed {paths.plist}")
    return 0


def _regular_file_id(info: os.stat_result) -> tuple[int, int] | None:
    return (info.st_dev, info.st_ino) if stat.S_ISREG(info.st_mode) else None


def _log_path_id(path: Path) -> tuple[int, int] | None:
    try:
        return _regular_file_id(path.lstat())
    except FileNotFoundError:
        return None


def _read_log(path: Path) -> tuple[tuple[int, int] | None, list[str]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ELOOP):
            raise
        return None, []
    try:
        identity = _regular_file_id(os.fstat(fd))
        if identity is None:
            return None, []
        with os.fdopen(fd, encoding="utf-8", errors="replace", closefd=False) as handle:
            return identity, [line.removesuffix("\n") for line in handle]
    finally:
        os.close(fd)


def _read_logs(current: Path) -> tuple[list[str], bool]:
    rotated = current.with_name(current.name + ".1")
    for _ in range(3):
        archive_unreadable = False
        try:
            rotated_id, prefix = _read_log(rotated)
        except PermissionError:
            rotated_id, prefix = _log_path_id(rotated), []
            archive_unreadable = True
        current_id, suffix = _read_log(current)
        # Rotation replaces .1 before it creates the next current log.
        if rotated_id == _log_path_id(rotated) and current_id == _log_path_id(current):
            return prefix + suffix, archive_unreadable
    return [], False


def command_status(args: argparse.Namespace) -> int:
    """Show a summary and optionally the raw job state and latest run."""
    paths = _paths()
    raw = launchd.status_text()
    lines, archive_unreadable = _read_logs(paths.log_file)
    _say(status.summary(raw, paths.plist, lines, verbose=args.verbose))
    if archive_unreadable:
        _say("Log archive is unreadable. Showing the current log only.")
    if args.verbose:
        _say(raw.rstrip())
        if lines:
            _say("\n".join(status.latest(lines)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(prog="brew-autoupgrade", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="run one upgrade pass").set_defaults(func=command_run)
    sub.add_parser("gate", help="show which outdated casks the gate accepts").set_defaults(func=command_gate)
    install = sub.add_parser("install", help="install the daily LaunchAgent")
    install.add_argument("--hour", type=int, default=None, help="hour of day to run (0-23)")
    install.add_argument("--minute", type=int, default=None, help="minute of the hour to run (0-59)")
    install.set_defaults(func=command_install)
    sub.add_parser("uninstall", help="remove the LaunchAgent").set_defaults(func=command_uninstall)
    report = sub.add_parser("status", help="show job state, schedule and latest run")
    report.add_argument("--verbose", action="store_true", help="show versions, launchctl and retained run log")
    report.set_defaults(func=command_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch."""
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (brew_mod.BrewError, config_mod.ConfigError, RuntimeError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
