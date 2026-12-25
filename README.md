# aws-ops-pane

TUI 版の簡易 AWS マネジメントコンソール。ペイン表示で日々の運用 (Ops) を完結させることを狙う。

*An unofficial terminal UI for day-to-day AWS operations: browse related resources, edit them as YAML with checks and a preview, and keep every change in a local Git repository. The interface is available in English and Japanese; the documentation is in Japanese.*

> **状態: 閲覧、変更、記録、再実行がひととおりできる (0.1.0)。** 変更できる対象は [リソースカタログ §4](docs/specs/08-resource-catalog.md)。進み具合は [tasks/README.md](tasks/README.md)。

## 何をするツールか

| 柱 | 内容 |
| --- | --- |
| 閲覧 (Read) | 複数リソースを横断した一覧を表で表示。インクリメンタル検索、表示列の切り替え、関連リソースへのジャンプ、Markdown でのコピー |
| 変更 (Mutation) | コメント付き YAML を `$EDITOR` で編集し、構文・スキーマ・事前検証・最終確認を通過したものだけを適用 |
| 記録 (Audit) | 変更前後の状態を正規化 JSON で保存し、ローカル Git で履歴・差分を管理 |
| 再現 (Replay) | 適用した YAML を記録から呼び出し、調整して再実行 |

初期の対象は VPC / サブネット / ルートテーブル、ALB 周辺、EC2 周辺 (詳細は [リソースカタログ](docs/specs/08-resource-catalog.md))。

## 導入

前提: Linux (WSL2 上の Ubuntu で確認)、Python 3.14、[uv](https://docs.astral.sh/uv/)、AWS CLI v2、Git。

```sh
uv tool install git+https://github.com/yokarikeri/aws-ops-pane
aws-ops-pane doctor             # 足りないものと設定の誤りを調べる
aws-ops-pane --profile <name>
```

更新は `uv tool upgrade aws-ops-pane`。削除は `uv tool uninstall aws-ops-pane`。

設定は無くても動く。変えたいときは [設定例](docs/examples/config.toml) を `~/.config/aws-ops-pane/config.toml` に置く。本番のプロファイルは、`profile_rules` で `protected` か `read_only` にしておくとよい。

## 使い方

| キー | 動作 |
| --- | --- |
| `↑` `↓` / `k` `j`、`g` / `G`、`PgUp` / `PgDn` | 移動とスクロール、先頭 / 末尾、1 画面分 (どの画面でも同じ) |
| `←` `→` / `h` `l` | サイドバーと一覧の行き来 (`Tab` も可)。詳細ではタブの切り替え |
| `/` | 絞り込み (空白区切りは AND)。`Enter` で一覧へ戻り、`Esc` で解除。サイドバーでは種別を絞り込み、`Enter` で開く |
| `Enter` | 詳細 (概要 / 関連 / JSON。`1` `2` `3` か `h` `l` で切り替え) |
| `r` | 関連リソースへジャンプ。`Esc` で元の位置へ戻る |
| `y` | コピー (表、行、ID、ARN、JSON) |
| `s` / `c` / `b` | 並べ替え / 列の選択 / サイドバーの開閉 |
| `e` / `n` / `d` / `a` | 編集 / 新規作成 / 削除 / アクション (起動・停止・再起動) |
| `H` | 変更履歴 |
| `Ctrl+P` | コマンドパレット |
| `Ctrl+R` | 再取得 |
| `p` | プロファイルとリージョンの切り替え |
| `?` / `q` | ヘルプ / 終了 |

### 変更する

1. 一覧か詳細で `e` を押すと、現在の状態が YAML でエディタ (`$VISUAL`、`$EDITOR`、`vi` の順) に開く。VS Code は `VISUAL="code --wait"` か、設定の `editor.command` で指定する (`$VISUAL` があると `$EDITOR` は使われない)。どれが使われるかは `aws-ops-pane doctor` で分かる。
2. 保存して閉じると、内容を検証し、差分と実行する API を表示する。誤りがあれば、その位置を示して再編集できる。
3. `a` で最終確認に進む。`profile_rules` で `protected = true` にしたプロファイルでは、対象の ID の入力が要る。
4. 適用の前後の状態が、記録用の Git リポジトリ (既定は `~/.local/share/aws-ops-pane/audit`、`--audit-dir` で変更) に 1 回ずつコミットされる。push はしない。

作成 (`n`) では、必須の項目を埋めた YAML を書く。削除 (`d`) では、必ず対象の ID を入力する。閲覧だけにするときは `--read-only` を付ける。

### 履歴を見る、もう一度適用する

`H` で変更履歴を開く。`Enter` で操作の結果と前後の差分を見て、`u` で再利用する。同じリソースか別のリソースを選ぶと、その変更で変わった部分だけが重ねられた YAML が開き、通常の変更と同じ流れで進む。

記録の `request.yaml` は、画面なしでも適用できる。こちらは差分ではなく、書かれている状態そのものに合わせる (ファイルに無いルールやタグは消える)。

```sh
aws-ops-pane plan  -f request.yaml --profile <name>   # 計画を表示するだけ
aws-ops-pane apply -f request.yaml --profile <name>   # 確認のうえ適用し、記録する (--yes で確認を省略)
```

記録先の Git リポジトリは、そのまま調べられる。`git log -p -- state/` で、リソースごとの状態の変化を追える。

### 認証とログ

SSO のセッションが切れていると、`aws sso login` を実行するかを尋ねる。設定ファイルの例は [docs/examples/config.toml](docs/examples/config.toml)、ログは `~/.local/state/aws-ops-pane/log/` に出る。

## 安全に関する方針

- 自動テストは実 AWS に接続しない (moto とスタブを使う)。
- 変更系の操作は必ず検証ゲートと最終確認を通り、適用前の状態が記録できない場合は実行しない。
- 認証情報は保持しない。AWS CLI / botocore の認証チェーンとトークンキャッシュをそのまま使う。

## 開発

前提: Linux (WSL2 上の Ubuntu で確認)、[mise](https://mise.jdx.dev/)、Git。

```sh
git clone https://github.com/yokarikeri/aws-ops-pane.git && cd aws-ops-pane
mise trust          # このリポジトリの mise.toml を信頼する
mise install        # aws-cli / python / uv / ruff / gitleaks を導入
mise run setup      # Python 依存を導入し、Git フックを有効にする
mise run check      # lint + typecheck + test
mise run run        # TUI を起動 (プロファイルの選択画面が開く)
mise run run -- --profile <name> --region ap-northeast-1
```

タスク一覧は `mise tasks`、定義は [mise.toml](mise.toml)。

作業の進め方と規約は [AGENTS.md](AGENTS.md)。

## ドキュメント

| 文書 | 内容 |
| --- | --- |
| [docs/development-plan.md](docs/development-plan.md) | 開発計画書: 目的、スコープ、技術スタック、フェーズ計画、リスク、未決事項 |
| [docs/design.md](docs/design.md) | 設計書: アーキテクチャ、データモデル、主要フロー、設計判断 |
| [docs/specs/](docs/specs/README.md) | 機能別の仕様 (簡易 SDD) |
| [tasks/](tasks/README.md) | フェーズごとの計画・タスク・バックログ・教訓 |
| [docs/manual-verification.md](docs/manual-verification.md) | 実アカウントでの手動確認に使う、検証用アカウントとリソースの作り方 |
| [AGENTS.md](AGENTS.md) | コーディングエージェント (と人間) 向けの作業ルール |

## ライセンス

Copyright 2026 yokarikeri

[Apache License 2.0](LICENSE) で公開している。無保証で、AWS への変更とその結果 (料金を含む) は利用者の責任になる。まず検証用のアカウントか `--read-only` で試すこと。

個人が開発する非公式のツールで、Amazon Web Services とは関係がない。
