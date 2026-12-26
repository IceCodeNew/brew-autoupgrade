# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

在 macOS 上通过用户级 LaunchAgent 每天无人值守地升级 Homebrew。

```
brew update  →  brew upgrade --formula -y  →  自定义命令  →  brew upgrade --cask <过闸门的>
```

Homebrew 的 cask 里有要输密码的安装器、自己会更新的应用，还有卸载时会跑脚本或删文件的包。launchd 任务没人应答提示、也没人读报错，所以由一个安全闸门决定哪些 cask 可以升级，每个被跳过的 cask 都会把原因写进日志。

## 安装

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade ~/brew-autoupgrade
~/brew-autoupgrade/bin/brew-autoupgrade install
```

`install` 会把程序复制到 `~/.local/share/brew-autoupgrade/`，在缺失时创建 `~/.config/brew-autoupgrade/config.json`，写入指向该副本的 `~/Library/LaunchAgents/local.brew-autoupgrade.plist`，并用 `launchctl bootstrap` 加载任务。

plist 指向安装副本而不是你的仓库，所以 `git pull` 或切分支都不会改变 04:00 跑的是什么。拉取之后重新跑一次 `install` 来刷新副本。

环境要求：macOS 和 Python 3.9 或更高（系统自带的 `/usr/bin/python3` 就够）。任务以你的用户身份运行，不用 sudo，也不交互。程序本身没有第三方依赖，ruff 只在开发时用，版本锁在 `uv.lock` 里。

## 用法

```sh
brew-autoupgrade gate      # 看这次会升级哪些，其余的为什么被跳过
brew-autoupgrade run       # 立刻跑一轮，和 LaunchAgent 调用的相同
brew-autoupgrade status    # 任务状态、计划时间和最近一次运行结果
```

| 命令 | 作用 |
| --- | --- |
| `brew-autoupgrade install [--hour H] [--minute M]` | 复制程序、写 plist、加载任务；不给参数就沿用现有调度 |
| `brew-autoupgrade uninstall` | 卸载任务并删除 plist |
| `brew-autoupgrade status` | 任务状态、计划时间、最近一轮结果、总耗时、最慢步骤、失败和已升级的包。跳过的 cask 按原因分组，需人工处理的排在前面。 |
| `brew-autoupgrade status --verbose` | 另列日志中可识别的版本变化、`launchctl print` 输出和当前日志及 `.1` 中保留的最近一轮记录。分享前请检查命令参数中是否有敏感信息。 |
| `brew-autoupgrade gate` | 打印闸门对当前每个过时 cask 的判定 |
| `brew-autoupgrade run` | 立刻跑一轮；LaunchAgent 调用的就是它 |

程序读到每行输出时就记录时间和 UTC 偏移。步骤执行期间如果无法写入日志，程序会按原超时设置等待当前步骤结束，然后停止本轮并报告日志错误。旧日志可能在步骤结束时才统一打时间戳。摘要根据 Homebrew 输出和成功完成的 `mise upgrade` 记录已升级项，排除带 `--bump` 的命令。如果日志轮转导致本轮起点丢失，摘要会标为不完整。日志信息足够时，摘要会区分没有过期的 cask 和全部跳过。

`run` 只要有任何一步失败就返回非零，并且失败后继续跑后面的步骤，让日志里能看到每一步的结果。另一个 run 还持着锁时它也返回非零：任务每天只触发一次，被跳过的这一轮必须表现为失败，而不是看起来什么都没发生。

## 配置

调度只存在 LaunchAgent 里——只有一份，没有会漂移的配置项：

```sh
brew-autoupgrade install --hour 4 --minute 0
```

不带参数时 `install` 会沿用 plist 里已有的调度（第一次是 04:00）。

`~/.config/brew-autoupgrade/config.json` 存放 formula 升级之后、cask 之前要跑的命令：

```json
{
  "post_upgrade_commands": [["mise", "upgrade", "--yes"]]
}
```

`post_upgrade_commands` 是一组 argv 数组，给那些自己会升级的工具用。每项必须是非空字符串组成的列表；命令运行时 stdin 关闭，`PATH` 第一位是 brew 目录。

路径都固定在主目录下：

| 路径 | 用途 |
| --- | --- |
| `~/.local/share/brew-autoupgrade/` | LaunchAgent 实际运行的安装副本 |
| `~/.config/brew-autoupgrade/config.json` | `post_upgrade_commands`，权限 0600 |
| `~/Library/LaunchAgents/local.brew-autoupgrade.plist` | LaunchAgent |
| `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` | 运行日志，权限 0600，超过 1 MB 轮转保留一份 |
| `~/Library/Caches/brew-autoupgrade/run.lock` | `flock`，保证两轮不会重叠 |

## 闸门放行什么

一个 cask 只有同时满足下面每一条才会升级：

| 规则 | 原因 |
| --- | --- |
| 来自官方 tap（`brew tap-info --json`），不是第三方 tap | 上游来源可信 |
| token 是普通包名，不以 `-` 开头 | 不会被 brew 当成命令行选项 |
| 不是 `auto_updates`、disabled 或 deprecated | 自更新应用、已失效的 cask |
| 版本不是 `:latest`，下载有校验和 | `--require-sha` 得有东西可校验 |
| 不依赖其他 cask，下载不用 `using: :post` | 附加的 cask 没过闸门；POST 要填表单 |
| 下载不是 `.pkg` 或 `.sh` | 安装器无法回滚 |
| 下载是 `.dmg`、`.zip`、`.tar.gz`、`.tgz`、`.tar.xz`，或无扩展名且恰好带一个 binary | 已知安全的归档形态 |
| artifact 只有 `app`、`binary`、`command_wrapper`，且至少有一个 | 其余类型需要人来看 |
| `app` 的 target 在 `/Applications/`、`~/Applications/` 或 `$APPDIR/` 下；相对 target 在 app 目录下 | brew 会把 `~/...` 展开到主目录 |
| `binary` 的源在本 cask 自己的 payload 或它的 app bundle 内 | 别的 cask 的 payload 不受这份校验和覆盖 |
| `binary` 和 `command_wrapper` 的 target 是裸名或在 brew 的 bin 目录下 | 不在 bin 目录外建链接 |
| `command_wrapper` 指向 payload 里的可执行文件，没有内联脚本，executable 和 `env` 里没有 shell 元字符 | brew 把它们插值进双引号内的 bash 脚本 |
| uninstall stanza 只用 `quit`、`signal`、`login_item`，以及服务名是普通标识符的 `launchctl` | 不用 `pkgutil`、`kext`、`script`、`delete`、`trash`、`rmdir`，也不能有 `*` 通配符 |

已安装的 receipt 也要过同一套检查，因为升级时 brew 跑的是 `Caskroom/<token>/.metadata/INSTALL_RECEIPT.json` 里记的 uninstall stanza，不是当前 tap 定义里的那份。闸门按 brew 的方式找 receipt——先看 cask 自己的目录，改名后依次看每个旧 token，取最新的时间戳目录，按 `json`、`internal.json`、`rb` 的顺序取第一个存在的——并对它的 artifact 套用同样的规则。以下情况会跳过该 cask：caskfile 是 Ruby 或 internal JSON；JSON caskfile 自带 artifacts；receipt 读不出来或记录了 uninstall flight blocks；出现 `generate_completions_from_executable` 条目（升级回滚时 brew 会用记录的命令跑它的 install phase）。zap stanza 在升级时不会执行。font、manpage 和 shell completion 只在它们携带的每条路径都是裸名时放行；`font` 的源如果是绝对路径、以 `~` 开头或含 `..` 也会被拒。

升级 cask 时用 `--no-quit --require-sha --skip-cask-deps -- <names>`：任务不通过 AppleScript 去操作别的应用，闸门看到的校验和会被强制校验，不额外拉 cask 依赖，`--` 让 brew 不会把 cask 名当选项读。

规则沿用 nanobrew 的 cask 升级闸门（`src/cask/upgrade.zig` 的 `unsupportedReason`），并为后台任务收紧。闸门认不出的 cask 一律跳过，绝不在「未知部分应该无害」的假设下升级。

## 失败与恢复

- 超时的步骤会连同整个进程组一起被杀掉并记成退出码 124，后面的步骤照常跑。无法启动的步骤记为退出码 127。
- 步骤输出按 UTF-8 解码并替换非法字节，构建日志不是合法 UTF-8 也不会让整轮中止。
- 每次调用 brew 都带 `HOMEBREW_NO_SUDO=1`，需要密码的 cask 会直接失败而不是卡在等待。
- 进程死掉后锁会释放：`flock` 由进程持有，不是文件。
- `config.json` 格式错误会写进日志并让 `run` 返回非零。
- `install` 先把旧副本挪到一边再替换，安装中途失败时旧副本和 plist 都还在；重跑 `install` 即可恢复。
- plist 里的调度读不出来或不是一对整数时回退到 04:00，不阻塞 `install`。
- 查看发生了什么：`brew-autoupgrade status`，或直接读日志文件。
- 想撤销：`brew-autoupgrade uninstall`，再用 `brew install <cask>` 把需要的装回手动路径。

## 参与开发

```sh
uv sync --locked --no-install-project   # 从 uv.lock 安装 ruff
uv run --no-sync ruff check .
python3 -m unittest discover -s tests -v
```

`tests/fixtures/casks.json` 是从真实 `brew info --cask --json=v2` 输出派生的 cask 记录（zap stanza 已删除），所以闸门测试不需要网络也不调用 brew。CI 用 `/usr/bin/python3` 跑测试以强制 3.9 下限，并用 `--locked` 保证 `pyproject.toml` 与 `uv.lock` 不会不一致。Renovate 只更新固定的 GitHub Actions 和 `uv.lock` 里的 ruff 版本。

包索引声明在 `pyproject.toml` 里（`[[tool.uv.index]]`，指向 `https://pypi.flatt.tech/simple/`），所以 uv、CI 和 Renovate 都从同一个镜像取包，不受各机器本地 uv 配置影响。

## 协议

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) —— 对除 Anthropic, PBC 及其关联方以外的所有人按 MIT 式条款授权。完整文本见 [LICENSE](LICENSE)。
