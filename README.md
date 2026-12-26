# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

Unattended daily Homebrew upgrades on macOS, run by a per-user LaunchAgent.

```
brew update  →  brew upgrade --formula -y  →  your commands  →  brew upgrade --cask <gated>
```

Homebrew casks include installers that ask for a password, apps that update themselves,
and packages whose uninstall stanza runs a script or deletes files. A launchd job has
nobody to answer a prompt or read a failure, so a safety gate decides which casks may be
upgraded, and every skipped cask is logged with its reason.

## Install

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade ~/brew-autoupgrade
~/brew-autoupgrade/bin/brew-autoupgrade install
```

`install` copies the program to `~/.local/share/brew-autoupgrade/`, creates
`~/.config/brew-autoupgrade/config.json` if it is missing, writes
`~/Library/LaunchAgents/local.brew-autoupgrade.plist` pointing at the copy, and loads the
job with `launchctl bootstrap`.

The plist points at the installed copy rather than your checkout, so a `git pull` or a
branch switch cannot change what runs at 04:00. Run `install` again after pulling to
refresh the copy.

Requirements: macOS and Python 3.9 or newer (the system `/usr/bin/python3` is enough).
The job runs as your user, with no sudo and no interaction. The program itself has no
third-party dependencies; ruff is pinned in `uv.lock` for development only.

## Usage

```sh
brew-autoupgrade gate      # what would be upgraded, and why the rest is skipped
brew-autoupgrade run       # run one pass now, same as the LaunchAgent
brew-autoupgrade status    # job, schedule and last run
```

| Command | What it does |
| --- | --- |
| `brew-autoupgrade install [--hour H] [--minute M]` | Copy the program, write the plist, load the job; keeps the existing schedule unless given |
| `brew-autoupgrade uninstall` | Unload the job and delete the plist |
| `brew-autoupgrade status` | Job state, schedule, result, total time, slowest step, failures and upgraded packages. Skipped casks appear by reason, with manual checks first. |
| `brew-autoupgrade status --verbose` | Adds version changes when available, `launchctl print` and the latest run’s retained lines from the current log and `.1`. Check for sensitive command arguments before sharing. |
| `brew-autoupgrade gate` | Print the gate's decision for every currently outdated cask |
| `brew-autoupgrade run` | Run one pass now; this is what the LaunchAgent calls |

The runner timestamps each line as it reads it and includes the UTC offset. If writing the log fails during a step, the runner lets the step finish under its usual timeout, then stops the pass and reports the logging error. Older logs may group lines at step exit. The report lists upgrades confirmed by Homebrew or a successful `mise upgrade` without `--bump`. If log rotation removes the start of the run, the report marks it incomplete. It distinguishes no outdated casks from all skipped when the log records enough detail.

`run` returns non-zero when any step failed, and keeps going after a failure so the log
shows every step's outcome. It also returns non-zero when another run holds the lock: the
job fires once a day, so a skipped pass must look like a failure, not a quiet success.

## Configuration

The schedule lives in the LaunchAgent — one copy, no config key to drift:

```sh
brew-autoupgrade install --hour 4 --minute 0
```

Without the flags, `install` reuses the schedule already in the plist (04:00 the first
time).

`~/.config/brew-autoupgrade/config.json` holds the commands that run after formulae are
upgraded and before casks:

```json
{
  "post_upgrade_commands": [["mise", "upgrade", "--yes"]]
}
```

`post_upgrade_commands` is a list of argv arrays for tools that upgrade themselves. Each
entry must be a list of non-empty strings; commands run with stdin closed and the brew
directory first on `PATH`.

Paths are fixed relative to your home directory:

| Path | Purpose |
| --- | --- |
| `~/.local/share/brew-autoupgrade/` | The installed copy the LaunchAgent runs |
| `~/.config/brew-autoupgrade/config.json` | `post_upgrade_commands`, mode 0600 |
| `~/Library/LaunchAgents/local.brew-autoupgrade.plist` | The LaunchAgent |
| `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` | Run log, mode 0600, one rotated copy at 1 MB |
| `~/Library/Caches/brew-autoupgrade/run.lock` | `flock` so two runs never overlap |

## What the gate accepts

A cask is upgraded only when every one of these holds:

| Rule | Why |
| --- | --- |
| Official tap (`brew tap-info --json`), not a third-party tap | Upstream provenance |
| Token is a plain package name, no leading dash | Cannot be read by brew as a flag |
| Not `auto_updates`, disabled, or deprecated | Self-updating apps, dead casks |
| Version is not `:latest` and the download has a checksum | `--require-sha` needs something to check |
| No cask dependency, no `using: :post` download | Extra casks are not gated; POST needs a form |
| Download is not `.pkg` or `.sh` | Installers cannot be rolled back |
| Download is `.dmg`, `.zip`, `.tar.gz`, `.tgz`, `.tar.xz`, or extensionless with exactly one binary | Known-safe archive shapes |
| Artifacts are only `app`, `binary`, `command_wrapper`, at least one | Everything else needs a person |
| `app` target under `/Applications/`, `~/Applications/`, or `$APPDIR/`; relative target under the app directory | brew expands `~/...` to your home directory |
| `binary` source inside this cask's own payload or one of its app bundles | Another cask's payload is not covered by this checksum |
| `binary` and `command_wrapper` target is a bare name or under the brew bin directory | No links outside the bin directories |
| `command_wrapper` names an executable in the payload, no inline script, no shell metacharacters in executable or `env` | brew writes them into a bash script inside double quotes |
| Uninstall stanza uses only `quit`, `signal`, `login_item`, and `launchctl` with a plain service name | No `pkgutil`, `kext`, `script`, `delete`, `trash`, `rmdir`, and no `*` wildcard |

The installed receipt is checked too, because brew runs the uninstall stanza recorded in
`Caskroom/<token>/.metadata/INSTALL_RECEIPT.json` during an upgrade, not the one in the
current tap definition. The gate finds the receipt the way brew does — the cask's own
directory first, then each old token after a rename, newest timestamp, first of `json`,
`internal.json`, `rb` — and applies the same checks to its artifacts. A cask is skipped
when its caskfile is Ruby or an internal JSON, when a JSON caskfile declares its own
artifacts, when the receipt cannot be read or records uninstall flight blocks, or when a
`generate_completions_from_executable` entry is present (brew runs its install phase with
the recorded command if an upgrade is rolled back). Zap stanzas never run on upgrade.
Fonts, manpages and shell completions pass when every path they carry is a bare name; a
`font` source is also rejected if it is absolute, starts with `~`, or contains `..`.

Casks are upgraded with `--no-quit --require-sha --skip-cask-deps -- <names>`: the job
does not drive other apps through AppleScript, the checksum the gate saw is enforced, no
extra cask dependencies are pulled in, and `--` stops brew reading a cask name as an
option.

The rules follow nanobrew's cask upgrade gate (`src/cask/upgrade.zig`,
`unsupportedReason`), tightened for a background job. A cask the gate does not recognise
is skipped, never upgraded on the assumption that the unknown part is harmless.

## Failure and recovery

- A step that times out is killed with its whole process group and logged as exit code
  124; later steps still run. A step that cannot be started is logged as exit code 127.
- Step output is decoded as UTF-8 with replacement, so build logs that are not valid
  UTF-8 do not abort the pass.
- Every brew call runs with `HOMEBREW_NO_SUDO=1`, so a cask that would ask for a password
  fails instead of waiting.
- A run that dies leaves the lock released: `flock` is held by the process, not a file.
- A malformed `config.json` is logged and makes `run` exit non-zero.
- `install` moves the previous copy aside before replacing it, so a failed install leaves
  the old copy and its plist intact; re-run `install` to recover.
- A plist whose schedule is unreadable or not a pair of integers falls back to 04:00
  rather than blocking `install`.
- To see what happened: `brew-autoupgrade status`, or read the log file directly.
- To undo: `brew-autoupgrade uninstall`, then `brew install <cask>` for anything you want
  back on the manual path.

## Contributing

```sh
uv sync --locked --no-install-project   # installs ruff from uv.lock
uv run --no-sync ruff check .
python3 -m unittest discover -s tests -v
```

`tests/fixtures/casks.json` holds cask records derived from real `brew info --cask
--json=v2` output with the zap stanzas removed, so the gate tests need no network and no
brew call. CI runs the suite under `/usr/bin/python3` to enforce the 3.9 floor, and
`--locked` so `pyproject.toml` and `uv.lock` cannot disagree. Renovate updates the pinned
GitHub Actions, the ruff pin in `uv.lock`, and nothing else.

The package index is declared in `pyproject.toml` (`[[tool.uv.index]]`, pointing at
`https://pypi.flatt.tech/simple/`), so uv, CI and Renovate all resolve from the same
mirror regardless of any machine-local uv config.

## License

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) — permissive MIT-style terms for everyone
except Anthropic, PBC and its affiliates. Full text in [LICENSE](LICENSE).
