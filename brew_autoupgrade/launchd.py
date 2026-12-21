"""Render the LaunchAgent and talk to launchd for this user's session."""

from __future__ import annotations

import os
import plistlib
import subprocess
from typing import TYPE_CHECKING

from brew_autoupgrade.paths import LABEL

if TYPE_CHECKING:
    from pathlib import Path

    from brew_autoupgrade.paths import Paths

DEFAULT_HOUR = 4
DEFAULT_MINUTE = 0
LAST_HOUR = 23
LAST_MINUTE = 59


def render(program: Path, paths: Paths, hour: int, minute: int) -> dict[str, object]:
    """Return the LaunchAgent property list for one install location."""
    return {
        "Label": LABEL,
        "ProgramArguments": [str(program), "run"],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "RunAtLoad": False,
        "ProcessType": "Background",
        "Nice": 10,
        "StandardOutPath": str(paths.launchd_log),
        "StandardErrorPath": str(paths.launchd_log),
    }


def write(paths: Paths, program: Path, hour: int, minute: int) -> None:
    """Write the plist atomically, creating its directory first.

    launchd reads the file when it loads the agent; an in-place truncate
    would let it see a half-written plist.
    """
    paths.plist.parent.mkdir(parents=True, exist_ok=True)
    paths.log_dir.mkdir(parents=True, exist_ok=True)
    temporary = paths.plist.with_name(paths.plist.name + ".tmp")
    with temporary.open("wb") as handle:
        plistlib.dump(render(program, paths, hour, minute), handle, sort_keys=True)
    temporary.replace(paths.plist)


def domain() -> str:
    """Return the launchd domain for the current user's GUI session."""
    return f"gui/{os.getuid()}"


def _launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run launchctl and return the completed process."""
    return subprocess.run(  # noqa: S603 - argv is a fixed list, never shell-interpreted
        ["/bin/launchctl", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def bootstrap(paths: Paths) -> None:
    """Load the LaunchAgent, replacing any previous registration."""
    bootout()
    result = _launchctl(["bootstrap", domain(), str(paths.plist)])
    if result.returncode != 0:
        message = f"launchctl bootstrap failed: {result.stderr.strip()}"
        raise RuntimeError(message)


def bootout() -> None:
    """Unload the LaunchAgent if it is registered; absence is not an error."""
    _launchctl(["bootout", f"{domain()}/{LABEL}"])


def status_text() -> str:
    """Return the `launchctl print` output for the registered job."""
    result = _launchctl(["print", f"{domain()}/{LABEL}"])
    return result.stdout if result.returncode == 0 else result.stderr
