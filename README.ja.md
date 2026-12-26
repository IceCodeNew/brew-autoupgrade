# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

brew-autoupgrade は macOS のユーザー単位の LaunchAgent で、Homebrew を毎日自動でアップグレードします。formula をアップグレードし、更新がある cask は条件を満たすものだけを更新します。スキップした cask の理由は実行ログに記録します。

## インストール

Git、Homebrew、Python 3.9 以降が必要です。macOS のデスクトップセッションでターミナルを開き、以下を実行してください。サードパーティー製の Python パッケージは不要です。

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade "$HOME/brew-autoupgrade"
"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install
```

初回のインストールでは、毎日**現地時刻の 04:00** に実行するよう設定します。LaunchAgent はインストール先のコピーを実行します。チェックアウトを更新したら、上の `install` コマンドを再実行してください。設定済みの実行時刻を維持したまま、コピーを更新できます。

## 使い方

実行後は、ジョブの状態と直近の結果を確認できます。以下は、更新対象の cask がなく、処理が正常に完了したときの出力例です。

```console
$ "$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status
Job: idle
Schedule: daily at 04:00 (Asia/Shanghai, UTC+08:00)
Last run: 2026-01-02 04:00:00+08:00 — succeeded (12s total)
Slowest step: brew update (8s)
Upgraded: jq
No outdated casks
```

| 操作 | コマンド |
| --- | --- |
| 更新条件を満たす cask と、スキップされる理由を確認する | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" gate` |
| 今すぐ 1 回アップグレードする | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" run` |
| ジョブの生の出力と、保持されている直近の実行ログを表示する | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" status --verbose` |
| 毎日の実行時刻を 06:30 に変更する | `"$HOME/brew-autoupgrade/bin/brew-autoupgrade" install --hour 6 --minute 30` |
| ジョブの登録を解除し、plist を削除する | `"$HOME/.local/share/brew-autoupgrade/bin/brew-autoupgrade" uninstall` |

詳細出力を共有する前に、コマンドの引数に機密情報が含まれていないか確認してください。

## パス

| ファイル | パス |
| --- | --- |
| インストール済みの実行ファイル | `~/.local/share/brew-autoupgrade/bin/brew-autoupgrade` |
| 設定ファイル | `~/.config/brew-autoupgrade/config.json` |
| LaunchAgent の plist | `~/Library/LaunchAgents/local.brew-autoupgrade.plist` |
| 実行ログ | `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` |

## リファレンスと開発への参加

- [設定、ログ、障害からの復旧、cask の判定条件（英語）](docs/reference.md)
- [開発とテスト（英語）](CONTRIBUTING.md)

## ライセンス

MITNC-1.0 は、通知の保持と再配布先への条件の継承を条件に、MIT に準じた利用を許諾します。第 2 節で定義する除外対象に対しては、すべての権利を留保します。除外対象には Anthropic, PBC とその関連会社が含まれます。[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)
