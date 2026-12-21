"""Command line entry point for the unattended Homebrew upgrade runner."""

from __future__ import annotations

import argparse
import plistlib
import shutil
import sys
from pathlib import Path

from brew_autoupgrade import brew as brew_mod
from brew_autoupgrade import config as config_mod
from brew_autoupgrade import launchd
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
        logger.write(f"error: {exc}")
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


def command_status(_args: argparse.Namespace) -> int:
    """Show the launchd registration and the last log lines."""
    paths = _paths()
    _say(launchd.status_text().rstrip())
    if paths.log_file.exists():
        lines = paths.log_file.read_text(encoding="utf-8").splitlines()[-20:]
        _say("\n".join(lines))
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
    sub.add_parser("status", help="show launchd state and recent log lines").set_defaults(func=command_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch."""
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (brew_mod.BrewError, config_mod.ConfigError, RuntimeError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
