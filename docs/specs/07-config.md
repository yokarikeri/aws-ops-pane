# 07. 設定と状態 (`CFG`)

## 1. 目的

利用者が書く設定と、アプリが覚える状態を分けて管理する。設定が無くても起動でき、誤った設定は起動時に分かるようにする。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| CFG-01 | 設定ファイル無しで動く | 設定ファイルが無くても既定値で起動する | 01 |
| CFG-02 | 設定ファイルの検証 | 未知のキー、型の誤り、存在しないタイムゾーンや言語は、起動時にファイル名・キー・理由を示して終了する | 01 |
| CFG-03 | アプリは設定ファイルを書き換えない | 設定ファイルは読み取りのみ。画面で変えた内容は状態ファイルに保存する | 01 |
| CFG-04 | 状態の保存と復元 | 前回のプロファイルとリージョン、言語、タイムゾーン、ビューごとの表示列、サイドバーの開閉を復元する | 01, 02 |
| CFG-05 | 状態ファイルの破損に耐える | 状態ファイルが読めない場合は既定値で起動し、警告をログに残す | 01 |
| CFG-06 | 値の優先順位 | コマンドライン引数、環境変数、状態ファイル、設定ファイル、既定値の順に優先する | 01 |
| CFG-07 | XDG に従う配置 | 設定、状態、データの場所が XDG Base Directory の環境変数に従う | 01 |
| CFG-08 | 環境の診断 | `aws-ops-pane doctor` が、AWS CLI、Git、エディタ、クリップボード、設定ファイルの状態を表示する | 02 |

## 3. 設計

### 3.1 ファイルの場所

| 用途 | 既定の場所 | 上書き |
| --- | --- | --- |
| 設定 | `$XDG_CONFIG_HOME/aws-ops-pane/config.toml` (`~/.config/…`) | `--config`、`AWS_OPS_PANE_CONFIG` |
| 状態 | `$XDG_STATE_HOME/aws-ops-pane/state.json` (`~/.local/state/…`) | — |
| ログ | `$XDG_STATE_HOME/aws-ops-pane/log/aws-ops-pane.log` | — |
| 下書き | `$XDG_STATE_HOME/aws-ops-pane/drafts/` | — |
| 記録 | `$XDG_DATA_HOME/aws-ops-pane/audit/` (`~/.local/share/…`) | `--audit-dir`、設定の `audit.dir` |

### 3.2 設定ファイル

`tomllib` で読み、Pydantic モデル (`extra="forbid"`) で検証する。

```toml
[ui]
language = "en"              # en | ja
timezone = "Asia/Tokyo"      # IANA 名、または "local"
datetime_format = "%Y-%m-%d %a %H:%M"   # strftime 形式。%a は表示言語の曜日
theme = "textual-dark"       # Textual の組み込みテーマ名
clipboard = "auto"           # auto (コマンドがあれば使い、無ければ OSC 52) | command | osc52

[aws]
default_profile = ""         # 空なら選択画面
default_region = ""          # 空ならプロファイルの region
regions = ["ap-northeast-1", "us-east-1"]   # リージョン選択の先頭に出すもの
max_concurrency = 8

[audit]
enabled = true
dir = ""                     # 空なら既定の場所

[editor]
command = ""                 # 空なら $VISUAL -> $EDITOR -> vi

# プロファイル名のパターンごとの規則 (上から順に評価し、最初に一致したものを使う)
[[profile_rules]]
match = "prod-*"             # fnmatch 形式
protected = true             # 適用時にリソース ID の入力を求める
read_only = false

[[profile_rules]]
match = "audit-*"
read_only = true

# アカウント ID ごとの表示名 (AWS に登録されたアカウント名より優先して表示する)
[accounts."123456789012"]
name = "dev"

# SSO セッションごとのログイン時の設定
[sso_sessions.personal-main]
browser = "wsl-browse-chrome"       # ログインコマンドに BROWSER として渡す

[sso_sessions.company-main]
browser = "wsl-browse-msedge-work"
```

設定の例は `docs/examples/config.toml` に置き、テストで読み込めることを確かめる (Phase 01)。

### 3.3 状態ファイル

```json
{
  "schema": 1,
  "last_context": { "profile": "dev-admin", "region": "ap-northeast-1" },
  "ui": { "language": "ja", "timezone": "Asia/Tokyo", "sidebar_collapsed": false },
  "views": {
    "ec2.instance": { "columns": ["name", "id", "state", "type", "private_ip"], "sort": ["name", "asc"] }
  }
}
```

- 書き込みは一時ファイルに書いてから置き換える (途中で壊れないようにする)。
- `schema` が知らない値なら、読まずに既定値で起動する。
- 認証情報とアカウント ID は書かない。

### 3.4 コマンドライン

```text
aws-ops-pane [--profile NAME] [--region REGION] [--read-only]
             [--config PATH] [--audit-dir DIR] [--lang LANG] [--tz TZ]
aws-ops-pane doctor
aws-ops-pane --version
aws-ops-pane org {init,status,plan,apply,profiles}   (10-organization.md)
aws-ops-pane plan  -f FILE          (04-mutation.md §3.8)
aws-ops-pane apply -f FILE [--yes]  (04-mutation.md §3.8)
```

- `--read-only` は設定の規則より優先し、変更機能を無効にする。逆方向 (設定で読み取り専用のプロファイルを引数で変更可能にする) はできない。
- `--lang` と `--tz` はその回だけ有効で、状態ファイルには保存しない。

### 3.5 優先順位の適用

| 項目 | 引数 | 環境変数 | 状態 | 設定 |
| --- | --- | --- | --- | --- |
| プロファイル | `--profile` | `AWS_PROFILE` | `last_context.profile` | `aws.default_profile` |
| リージョン | `--region` | `AWS_REGION`、`AWS_DEFAULT_REGION` | `last_context.region` | `aws.default_region`、プロファイルの `region` |
| 言語 | `--lang` | — | `ui.language` | `ui.language` |
| タイムゾーン | `--tz` | — | `ui.timezone` | `ui.timezone` |

プロファイルがどこからも決まらなければ選択画面を開く。

### 3.6 `doctor`

次を確認し、結果を 1 行ずつ、`[ok]`・`[note]`・`[problem]` を付けて表示する。問題 (`problem`) があれば終了コードを 1 にする。設定ファイルが壊れていても、残りの確認を既定値で続ける。AWS の API は呼ばない。

- `aws` と `git` が実行できるか、そのバージョン。
- エディタのコマンドが解決できるか。どの設定 (`editor.command`、`$VISUAL`、`$EDITOR`) で決まったかも示す。
- クリップボードの手段 (検出結果)。
- 設定ファイルの場所と検証結果。
- 記録先の場所、Git リポジトリかどうか、書き込めるか。
- プロファイルの数。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| 既定値での起動、設定の検証エラーの内容 | 単体 |
| 優先順位 | 単体 (引数・環境変数・状態・設定の組み合わせ) |
| 状態ファイルの往復、破損時の扱い、置き換えによる書き込み | 単体 |
| `profile_rules` の一致判定 | 単体 |
| `docs/examples/config.toml` が検証を通ること | 単体 |

## 5. 決定事項と保留

- 決定: アカウント ID ごとの表示名を設定できる (`[accounts."<ID>"] name`。[CTX-11](01-context-auth.md))。
- 決定: テーマは当面 Textual の組み込みテーマから選ぶ。独自テーマの定義は、その後の課題とする。
