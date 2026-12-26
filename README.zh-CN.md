# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

brew-autoupgrade 通过 macOS 用户级 LaunchAgent，每天在后台自动升级 Homebrew 的 formula。它会逐个检查有更新的 cask，只升级符合规则的项目，并在运行日志中记录跳过的原因。

## 安装

需要 Git、Homebrew 和 Python 3.9 或更高版本。在 macOS 桌面会话的终端中运行以下命令。程序无需第三方 Python 依赖。

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade "$HOME/brew-autoupgrade"
"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install
```

首次安装后，任务每天在**本地时间 04:00** 运行。LaunchAgent 使用安装副本。更新仓库后，重新运行上面的 `install` 命令即可更新副本并保留现有时间设置。

## 使用

任务运行后，可查看状态和最近一次结果。下面是任务成功完成、没有 cask 需要更新时的输出示例。

```console
$ "$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status
Job: idle
Schedule: daily at 04:00 (Asia/Shanghai, UTC+08:00)
Last run: 2026-01-02 04:00:00+08:00 — succeeded (12s total)
Slowest step: brew update (8s)
Upgraded: jq
No outdated casks
```

| 操作 | 命令 |
| --- | --- |
| 预览哪些 cask 可以升级，以及其余项目被跳过的原因 | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" gate` |
| 立即执行一轮升级 | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" run` |
| 查看任务的原始状态输出和最近一次运行留存的日志 | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status --verbose` |
| 将每日运行时间改为 06:30 | `"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install --hour 6 --minute 30` |
| 卸载任务并删除其 plist | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" uninstall` |

分享详细输出前，检查命令参数中是否含有敏感信息。

## 路径

| 文件 | 路径 |
| --- | --- |
| 安装后的可执行文件 | `~/.local/share/brew-autoupgrade/bin/brew-autoupgrade` |
| 配置文件 | `~/.config/brew-autoupgrade/config.json` |
| LaunchAgent plist | `~/Library/LaunchAgents/local.brew-autoupgrade.plist` |
| 运行日志 | `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` |

## 参考与贡献

- [配置、日志、故障恢复与 cask 规则（英文）](docs/reference.md)
- [开发与测试（英文）](CONTRIBUTING.md)

## 许可证

MITNC-1.0 授予类似 MIT 的权限，须遵守声明保留与下游授权条件。第 2 节对其定义的排除对象保留所有权利，排除对象包括 Anthropic, PBC 及其关联方。[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)
