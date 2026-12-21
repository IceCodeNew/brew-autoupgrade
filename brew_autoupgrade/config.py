"""Read and write the per-user configuration file.

The config file holds the commands that run after Homebrew formulae are
upgraded. The schedule lives in the LaunchAgent itself, so there is one
place to read it and no copy that can go stale.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


class ConfigError(ValueError):
    """Raised when the config file holds a value the runner cannot honour."""


@dataclass(frozen=True)
class Config:
    """Settings for the upgrade run."""

    post_upgrade_commands: tuple[tuple[str, ...], ...] = ()

    def validated(self) -> Config:
        """Return self when every field is usable, else raise ConfigError."""
        for command in self.post_upgrade_commands:
            if not command or not all(isinstance(part, str) and part for part in command):
                message = f"post_upgrade_commands entry must be non-empty argv: {command!r}"
                raise ConfigError(message)
        return self

    def to_json(self) -> dict[str, object]:
        """Return the JSON representation written to disk."""
        return {"post_upgrade_commands": [list(command) for command in self.post_upgrade_commands]}


def load(path: Path) -> Config:
    """Load the config file, falling back to defaults when it is absent."""
    if not path.exists():
        return Config()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        message = f"{path} is not valid JSON: {exc}"
        raise ConfigError(message) from exc
    if not isinstance(raw, dict):
        message = f"{path} must contain a JSON object"
        raise ConfigError(message)
    commands = raw.get("post_upgrade_commands", [])
    if not isinstance(commands, list):
        message = "post_upgrade_commands must be a list of argv arrays"
        raise ConfigError(message)
    if not all(isinstance(command, list) for command in commands):
        message = "post_upgrade_commands entries must be lists of strings"
        raise ConfigError(message)
    parsed = tuple(tuple(part for part in command) for command in commands)
    return Config(post_upgrade_commands=parsed).validated()


def save(path: Path, config: Config) -> None:
    """Write the config file, replacing it atomically.

    The file is created with 0600 because a configured command's argv is
    written here and may carry a token.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    payload = json.dumps(config.to_json(), indent=2) + "\n"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
    temporary.chmod(0o600)
    temporary.replace(path)
