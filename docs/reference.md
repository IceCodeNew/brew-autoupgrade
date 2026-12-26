# Runtime reference

[English](../README.md) · [中文](../README.zh-CN.md) · [日本語](../README.ja.md)

## Schedule and configuration

The LaunchAgent stores the daily schedule in `StartCalendarInterval` in `~/Library/LaunchAgents/local.brew-autoupgrade.plist`. From the checkout, run `install` with `--hour` (0–23) or `--minute` (0–59) to replace that part of the schedule. An omitted flag keeps its value from the plist. If the schedule cannot be read or converted to integers, `install` falls back to 04:00. Out-of-range values are rejected. The LaunchAgent starts at the scheduled time rather than on registration.

Each pass runs `brew update`, `brew upgrade --formula -y`, any configured commands, then the eligible cask upgrades. Add a `post_upgrade_commands` array to `~/.config/brew-autoupgrade/config.json` to run commands between formulae and casks.

```json
{
  "post_upgrade_commands": [["mise", "upgrade", "--yes"]]
}
```

Each command must be a non-empty array of non-empty strings. Each string is a separate argument. The runner starts commands directly, without a shell, and closes stdin. The LaunchAgent may have a different `PATH` from a terminal session. The runner searches `PATH` and then Homebrew's default locations, including `/opt/homebrew/bin` and `/usr/local/bin` on macOS. It puts Homebrew's bin directory first on the child process's `PATH`. Use an absolute executable path for other tools outside that `PATH`. Homebrew calls set `HOMEBREW_NO_SUDO=1` and disable Homebrew's automatic update because the runner calls `brew update` itself.

The default configuration has no extra commands. `install` creates a missing configuration with mode `0600` and preserves an existing file. Invalid JSON or an invalid `post_upgrade_commands` value stops a run and is reported in the run log if the log is writable.

## Logs and recovery

- The runner timestamps each line as it reads it, with the local UTC offset. It replaces invalid UTF-8 bytes. Older logs can show several lines stamped at step exit.
- The runner sets `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` to mode `0600`. Before appending to a log larger than 1,000,000 bytes, it rotates the log to `brew-autoupgrade.log.1`, replacing the previous archive. Check `~/Library/Logs/brew-autoupgrade/launchd.log` for the agent's captured stdout and stderr, including errors that happen before the runner opens its log.
- `status` reports the LaunchAgent state and schedule separately from the latest result in the shared log. That result may come from a manual run. The summary includes elapsed time, the slowest measured step, failures, and upgrades when supported by the retained log. It groups skipped casks by reason and lists self-updating apps and pins last. When the log has enough detail, it distinguishes no outdated casks from all outdated casks being skipped. Missing start markers can make the report incomplete.
- Upgrade names come from recognised Homebrew output and successful `mise upgrade` commands without `--bump` or its recognised short forms. `status --verbose` adds version changes when available, `launchctl print` output, and the latest run's lines retained in the current log and `.1`. Check for sensitive arguments before sharing raw logs or verbose output.
- A step that times out has its process group killed and is logged with exit code `124`. A step the runner cannot start is logged with `127`. Later steps continue after these failures, and `run` returns a non-zero exit status. If logging fails while the runner captures a step's output, the step still has its usual timeout, then the runner stops the pass and reports the logging error.
- `run` also returns non-zero while another run holds the `flock` on `~/Library/Caches/brew-autoupgrade/run.lock`. The operating system releases the lock when the runner exits. If the lock is busy, wait for the active run and check `status` before retrying.
- If replacing the installed program directory fails, the installer attempts to restore the previous copy. A later failure while writing the plist or registering the job can leave the installed copy updated. Check the error and rerun `install` from the checkout to retry installation.
- `uninstall` attempts to unload the LaunchAgent and removes its plist. The installed copy, configuration, logs, and Homebrew packages stay in place.

## Cask eligibility

`gate` checks the casks that Homebrew reports as outdated, using current Homebrew metadata and installed receipts. It prints `upgrade <token>` for eligible casks and `skip <token>: <reason>` for rejected casks. It prints nothing when Homebrew reports no outdated casks and exits non-zero if a Homebrew query fails. For a cask that needs manual review, check the reason before deciding whether to run `brew upgrade --cask <token>` yourself.

| Check | What the gate accepts |
| --- | --- |
| Token and tap | A plain package token with no leading dash, from a tap that Homebrew marks as official in `brew tap-info --json`. |
| Version and metadata | Unpinned casks that are enabled, undeprecated, and do not declare `auto_updates`. A fixed version and a checksum are required. Cask dependencies and downloads with a non-empty `url_specs.using` are rejected. |
| Download | `.dmg`, `.zip`, `.tar.gz`, `.tgz`, `.tar.xz`, or an extensionless download whose only payload artifact is one `binary`. Installer downloads (`.pkg` and `.sh`) are rejected. |
| Payload artifacts | One or more `app`, `binary`, or `command_wrapper` artifacts, with the path restrictions below. The gate also handles `uninstall`, `zap`, and `target` metadata. It skips unrecognised artifact kinds. |
| `app` paths | A relative `.app` source and, when present, a `.app` target under `/Applications/`, `~/Applications/`, or `$APPDIR/`, or a relative target under the application directory. |
| `binary` and `command_wrapper` paths | A source or executable in the cask's payload or app bundle. Link targets must be bare names or under Homebrew's bin directory. Wrappers require a plain name and reject inline scripts or shell metacharacters in the executable and `env` values after recognised Homebrew placeholders are removed. |
| `uninstall` directives | `quit`, `signal`, `login_item`, and `launchctl` with plain service names. Wildcards are rejected in `launchctl` names. Directives such as `pkgutil`, `kext`, `script`, `delete`, `trash`, `rmdir`, and `on_upgrade` are rejected. |

Homebrew may use the installed caskfile and its receipt during an upgrade. The gate looks for the caskfile under the current token first, then under old tokens after a rename. For each candidate directory it uses the newest metadata timestamp and checks the `.json`, `.internal.json`, and `.rb` caskfiles in that order. When a plain JSON caskfile can use a receipt, the gate also checks the recorded uninstall artifacts in `Caskroom/<token>/.metadata/INSTALL_RECEIPT.json` under the matching token.

The gate skips Ruby and internal JSON caskfiles, plain JSON caskfiles with their own artifacts, and receipts that are unreadable or declare uninstall flight blocks. When there is no installed caskfile or receipt to check, the current definition is still checked. Homebrew ignores `zap` during upgrades. In a receipt, fonts, manpages, and shell completions can pass if their removal targets are bare names. A source path can also pass when it resolves to a valid basename. Font sources additionally reject absolute paths, `~`, and `..` path segments. `generate_completions_from_executable` is rejected because rollback can execute the recorded command.

The runner uses `brew upgrade --cask -y --no-quit --require-sha --skip-cask-deps -- <tokens>` for the eligible casks. `--no-quit` avoids asking Homebrew to quit running apps. A running app picks up the updated bundle when restarted. `--require-sha` enforces a checksum, `--skip-cask-deps` prevents additional cask dependencies from being installed, and `--` ends option parsing.

The rules build on nanobrew's `unsupportedReason` in `src/cask/upgrade.zig`. The check is implemented in `select` and `skip_reason` in [cask_gate.py](../brew_autoupgrade/cask_gate.py). Installed receipt lookup starts at `receipt_uninstall_artifacts` in [brew.py](../brew_autoupgrade/brew.py).
