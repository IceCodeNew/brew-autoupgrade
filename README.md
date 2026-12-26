# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

brew-autoupgrade runs daily unattended Homebrew upgrades on macOS as a per-user LaunchAgent. It upgrades formulae and checks each outdated cask before upgrading it. The run log records why each cask was skipped.

## Install

In a Terminal window in your macOS desktop session, run the following. You need Git, Homebrew, and Python 3.9 or later. The runner has no third-party Python dependencies.

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade "$HOME/brew-autoupgrade"
"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install
```

The first install schedules a daily run at **04:00 local time**. The LaunchAgent runs the installed copy. After updating the checkout, rerun the `install` command above to refresh that copy and keep the schedule.

## Use

Check the job and the latest result after a run. This example shows output for a completed run with no outdated casks.

```console
$ "$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status
Job: idle
Schedule: daily at 04:00 (Asia/Shanghai, UTC+08:00)
Last run: 2026-01-02 04:00:00+08:00 — succeeded (12s total)
Slowest step: brew update (8s)
Upgraded: jq
No outdated casks
```

| Task | Command |
| --- | --- |
| Preview which outdated casks qualify and why others are skipped | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" gate` |
| Run an upgrade now | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" run` |
| Show raw job output and retained log lines for the latest run | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status --verbose` |
| Change the daily schedule to 06:30 | `"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install --hour 6 --minute 30` |
| Unload the job and remove its plist | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" uninstall` |

Check verbose output for sensitive command arguments before sharing it.

## Paths

| File | Path |
| --- | --- |
| Installed executable | `~/.local/share/brew-autoupgrade/bin/brew-autoupgrade` |
| Configuration | `~/.config/brew-autoupgrade/config.json` |
| LaunchAgent plist | `~/Library/LaunchAgents/local.brew-autoupgrade.plist` |
| Run log | `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` |

## Reference and contributing

- [Configuration, logs, recovery, and cask rules](docs/reference.md)
- [Development and tests](CONTRIBUTING.md)

## License

MITNC-1.0 grants MIT-style permissions subject to its notice and downstream licensing conditions. Section 2 reserves all rights against its defined Excluded Parties, including Anthropic, PBC and its affiliates. [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)
