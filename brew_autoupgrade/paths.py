"""Filesystem locations, all derived from the user's home directory."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

LABEL = "local.brew-autoupgrade"


@dataclass(frozen=True)
class Paths:
    """Every path the tool writes to, rooted at one home directory."""

    home: Path

    @property
    def config(self) -> Path:
        """User-editable settings file."""
        return self.home / ".config" / "brew-autoupgrade" / "config.json"

    @property
    def plist(self) -> Path:
        """LaunchAgent definition loaded by launchd."""
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    @property
    def log_dir(self) -> Path:
        """Directory holding the run log and the launchd capture log."""
        return self.home / "Library" / "Logs" / "brew-autoupgrade"

    @property
    def log_file(self) -> Path:
        """Log written by the runner itself."""
        return self.log_dir / "brew-autoupgrade.log"

    @property
    def launchd_log(self) -> Path:
        """Log launchd writes before the runner has opened its own log."""
        return self.log_dir / "launchd.log"

    @property
    def lock_file(self) -> Path:
        """File locked with flock so two runs never overlap."""
        return self.home / "Library" / "Caches" / "brew-autoupgrade" / "run.lock"

    @property
    def install_dir(self) -> Path:
        """Copy of the checkout that the LaunchAgent actually runs.

        The plist must not point into a git working tree: a pull or a branch
        switch would silently change what runs at 04:00 every day.
        """
        return self.home / ".local" / "share" / "brew-autoupgrade"

    @property
    def program(self) -> Path:
        """Entry point the LaunchAgent invokes."""
        return self.install_dir / "bin" / "brew-autoupgrade"
