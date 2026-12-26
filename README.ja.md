# brew-autoupgrade

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

macOS 上で Homebrew を毎日無人でアップグレードする、ユーザー単位の LaunchAgent。

```
brew update  →  brew upgrade --formula -y  →  任意のコマンド  →  brew upgrade --cask <ゲート通過分>
```

Homebrew の cask には、パスワードを尋ねるインストーラ、自己更新するアプリ、アンインストール時にスクリプトを実行したりファイルを削除したりするパッケージが含まれます。launchd のジョブにはプロンプトに答える人も、エラーを読む人もいません。そこで安全ゲートがアップグレードしてよい cask を判定し、スキップした cask は理由付きでログに残します。

## インストール

```sh
git clone https://github.com/IceCodeNew/brew-autoupgrade ~/brew-autoupgrade
~/brew-autoupgrade/bin/brew-autoupgrade install
```

`install` はプログラムを `~/.local/share/brew-autoupgrade/` にコピーし、無ければ `~/.config/brew-autoupgrade/config.json` を作成し、そのコピーを指す `~/Library/LaunchAgents/local.brew-autoupgrade.plist` を書き出して `launchctl bootstrap` でジョブを登録します。

plist はチェックアウトではなくインストール済みコピーを指すので、`git pull` やブランチ切替で 04:00 に動くものが変わることはありません。pull のあとは `install` を再実行してコピーを更新してください。

要件：macOS と Python 3.9 以上（システムの `/usr/bin/python3` で十分）。ジョブはあなたのユーザーで動き、sudo も対話も使いません。プログラム本体にサードパーティ依存はなく、ruff は開発時のみ、バージョンは `uv.lock` に固定されています。

## 使い方

```sh
brew-autoupgrade gate      # 何がアップグレードされるか、残りがなぜスキップされるか
brew-autoupgrade run       # 今すぐ 1 回実行（LaunchAgent が呼ぶものと同じ）
brew-autoupgrade status    # ジョブの状態、実行予定、前回の結果
```

| コマンド | 内容 |
| --- | --- |
| `brew-autoupgrade install [--hour H] [--minute M]` | プログラムをコピーし plist を書いてジョブを登録。引数なしなら既存のスケジュールを維持 |
| `brew-autoupgrade uninstall` | ジョブを解除して plist を削除 |
| `brew-autoupgrade status` | ジョブの状態、実行予定、前回の結果、総所要時間、最も時間がかかった処理、失敗、更新したパッケージ。スキップした cask は理由別にまとめ、手動確認が必要なものから表示します。 |
| `brew-autoupgrade status --verbose` | ログから読み取れるバージョンの変更、`launchctl print` の出力、現行ログと `.1` に残る直近 1 回分の記録も表示します。共有前にコマンド引数に機密情報がないか確認してください。 |
| `brew-autoupgrade gate` | 現在古くなっている各 cask に対するゲートの判定を表示 |
| `brew-autoupgrade run` | 今すぐ 1 回実行。LaunchAgent が呼ぶのはこれ |

出力を 1 行読み取るたびに、UTC オフセット付きの時刻を記録します。処理中にログへ書き込めなくなった場合は、通常のタイムアウトまでその処理の終了を待ち、その後に実行を中断してログのエラーを報告します。古いログでは処理の終了時刻が各行に付いていることがあります。Homebrew の出力と、`--bump` を指定せずに正常終了した `mise upgrade` の出力から更新項目を取得します。ログのローテーションで実行開始の記録が失われた場合は、記録が不完全であることを表示します。ログで判別できる場合は、更新対象の cask がない場合と全件スキップした場合を区別します。

`run` はどこかのステップが失敗すれば非ゼロを返し、失敗しても後続のステップは実行して各ステップの結果をログに残します。別の run がロックを保持している場合も非ゼロを返します。ジョブは 1 日 1 回しか起動しないので、スキップされた回は静かな成功ではなく失敗として見える必要があります。

## 設定

スケジュールは LaunchAgent にだけ存在します。二重管理も設定値のズレもありません：

```sh
brew-autoupgrade install --hour 4 --minute 0
```

フラグなしの `install` は plist にある現在のスケジュールを引き継ぎます（初回は 04:00）。

`~/.config/brew-autoupgrade/config.json` には、formula のアップグレード後、cask の前に実行するコマンドを書きます：

```json
{
  "post_upgrade_commands": [["mise", "upgrade", "--yes"]]
}
```

`post_upgrade_commands` は自己更新するツール向けの argv 配列のリストです。各項目は空でない文字列のリストである必要があります。コマンドは stdin を閉じて実行され、`PATH` の先頭は brew のディレクトリです。

パスはすべてホームディレクトリからの固定位置です：

| パス | 用途 |
| --- | --- |
| `~/.local/share/brew-autoupgrade/` | LaunchAgent が実行するインストール済みコピー |
| `~/.config/brew-autoupgrade/config.json` | `post_upgrade_commands`、パーミッション 0600 |
| `~/Library/LaunchAgents/local.brew-autoupgrade.plist` | LaunchAgent |
| `~/Library/Logs/brew-autoupgrade/brew-autoupgrade.log` | 実行ログ、0600、1 MB 超で 1 世代ローテート |
| `~/Library/Caches/brew-autoupgrade/run.lock` | `flock`、実行の重複を防ぐ |

## ゲートが許可するもの

cask は次のすべてを満たす場合にのみアップグレードされます：

| ルール | 理由 |
| --- | --- |
| 公式 tap（`brew tap-info --json`）由来で、サードパーティ tap でない | 上流の信頼性 |
| token が通常のパッケージ名で、`-` で始まらない | brew にオプションとして解釈されない |
| `auto_updates`、disabled、deprecated のいずれでもない | 自己更新アプリ、廃止 cask |
| バージョンが `:latest` でなく、ダウンロードにチェックサムがある | `--require-sha` が検証できる対象 |
| 他の cask に依存せず、`using: :post` のダウンロードでない | 追加 cask はゲートを通らない。POST はフォーム入力が必要 |
| ダウンロードが `.pkg` でも `.sh` でもない | インストーラはロールバックできない |
| ダウンロードが `.dmg`、`.zip`、`.tar.gz`、`.tgz`、`.tar.xz`、または拡張子なしで binary が 1 つだけ | 既知の安全なアーカイブ形式 |
| artifact が `app`、`binary`、`command_wrapper` のみで、少なくとも 1 つある | それ以外は人が確認する必要がある |
| `app` の target が `/Applications/`、`~/Applications/`、`$APPDIR/` の下、または相対 target が app ディレクトリの下 | brew は `~/...` をホームディレクトリに展開する |
| `binary` の source がこの cask 自身の payload か app bundle 内 | 他の cask の payload はこのチェックサムの対象外 |
| `binary` と `command_wrapper` の target が裸の名前か brew の bin ディレクトリの下 | bin ディレクトリ外にリンクを作らない |
| `command_wrapper` が payload 内の実行ファイルを指し、インラインスクリプトなし、executable と `env` にシェルメタ文字なし | brew はこれらを二重引用符内の bash スクリプトに埋め込む |
| uninstall stanza が `quit`、`signal`、`login_item`、およびサービス名が通常の識別子の `launchctl` のみ | `pkgutil`、`kext`、`script`、`delete`、`trash`、`rmdir` を使わず、`*` ワイルドカードも不可 |

インストール済みの receipt も同じ検査を受けます。アップグレード時に brew が実行するのは現在の tap 定義ではなく `Caskroom/<token>/.metadata/INSTALL_RECEIPT.json` に記録された uninstall stanza だからです。ゲートは brew と同じ手順で receipt を探します — cask 自身のディレクトリ、リネーム後は旧 token の各ディレクトリ、最新のタイムスタンプ、`json`、`internal.json`、`rb` の順に最初に存在するもの — そしてその artifact に同じルールを適用します。次の場合は cask をスキップします：caskfile が Ruby か internal JSON、JSON caskfile が独自の artifacts を持つ、receipt が読めないか uninstall flight blocks を記録している、`generate_completions_from_executable` の項目がある（アップグレードがロールバックされると brew は記録されたコマンドで install phase を実行する）。zap stanza はアップグレードでは実行されません。font、manpage、shell completion は、保持するパスがすべて裸の名前なら通過します。`font` の source が絶対パス、`~` で始まる、または `..` を含む場合は拒否します。

cask のアップグレードは `--no-quit --require-sha --skip-cask-deps -- <names>` で行います：AppleScript で他のアプリを操作せず、ゲートが見たチェックサムを強制検証し、cask 依存を余分に取り込まず、`--` によって brew が cask 名をオプションと読むのを防ぎます。

ルールは nanobrew の cask アップグレードゲート（`src/cask/upgrade.zig` の `unsupportedReason`）をバックグラウンドジョブ向けに厳しくしたものです。ゲートが理解できない cask はスキップし、未知の部分は無害だろうという前提でアップグレードすることは決してありません。

## 失敗と復旧

- タイムアウトしたステップはプロセスグループごと終了させ、終了コード 124 として記録します。後続のステップは実行されます。起動できないステップは終了コード 127 です。
- ステップの出力は UTF-8 でデコードし不正なバイトを置換するので、ビルドログが有効な UTF-8 でなくてもパス全体が中止されません。
- brew の呼び出しはすべて `HOMEBREW_NO_SUDO=1` 付きなので、パスワードを要求する cask は待たずに失敗します。
- プロセスが落ちてもロックは解放されます。`flock` はファイルではなくプロセスが保持します。
- `config.json` の書式が壊れている場合はログに記録され、`run` は非ゼロを返します。
- `install` は古いコピーを退避してから置き換えるので、途中で失敗しても古いコピーと plist はそのまま残ります。`install` を再実行すれば復旧します。
- plist のスケジュールが読めない、または整数の組でない場合は 04:00 にフォールバックし、`install` を止めません。
- 何が起きたか見るには：`brew-autoupgrade status`、またはログファイルを直接読む。
- 元に戻すには：`brew-autoupgrade uninstall` のあと、必要なものを `brew install <cask>` で手動に戻す。

## 開発

```sh
uv sync --locked --no-install-project   # uv.lock から ruff をインストール
uv run --no-sync ruff check .
python3 -m unittest discover -s tests -v
```

`tests/fixtures/casks.json` は実際の `brew info --cask --json=v2` 出力から派生した cask レコード（zap stanza は削除）なので、ゲートのテストにネットワークも brew の呼び出しも不要です。CI は `/usr/bin/python3` でテストを実行して 3.9 の下限を強制し、`--locked` で `pyproject.toml` と `uv.lock` の不一致を防ぎます。Renovate が更新するのは固定した GitHub Actions と `uv.lock` 内の ruff バージョンだけです。

パッケージインデックスは `pyproject.toml`（`[[tool.uv.index]]`、`https://pypi.flatt.tech/simple/`）で宣言しているので、uv・CI・Renovate はどれも同じミラーから解決し、マシンローカルの uv 設定に左右されません。

## ライセンス

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) — Anthropic, PBC とその関連会社を除くすべての利用者に MIT 同等の条項で許諾します。全文は [LICENSE](LICENSE) を参照してください。
