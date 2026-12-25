# AGENTS.md

`aws-ops-pane` (TUI 版の簡易 AWS マネジメントコンソール) で作業するエージェントと人間のための規約。
背景と全体像は [docs/development-plan.md](docs/development-plan.md) と [docs/design.md](docs/design.md) にある。

## 作業の進め方 (簡易 SDD)

1. **現在地を確認する。** [tasks/README.md](tasks/README.md) で進行中フェーズを確認し、そのフェーズの `plan.md` と `todo.md` を読む。進行中のフェーズが無ければ、同じ文書の「フェーズの外の変更」に従う。
2. **仕様を先に読む。** タスクが参照する `docs/specs/*.md` の要件 ID (例: `RES-03`) と受け入れ基準を確認する。
3. **仕様が先、実装が後。** 振る舞いを変える・足すときは、同じ変更の中で仕様を先に更新する。仕様に無い振る舞いを実装だけに入れない。
4. **実装とテストを一緒に書く。** 受け入れ基準はテストで担保する。
5. **`mise run check` を通す。** 通らない状態で完了扱いにしない。
6. **記録する。** `todo.md` のチェックを更新する。スコープ外で見つけた作業は `backlog.md` へ、次回以降に効く気づきは `lessons.md` へ書く。
7. **コミットして push する。** 下の「コミットと push」に従う。

### コミットと push

- 1 タスク = 1 コミットを目安にする。メッセージは Conventional Commits 形式 (`feat(core): ...`) で、フェーズのタスクなら末尾にタスク ID を入れる (例: `(P1-05)`)。
- **このリポジトリは公開している。** push した内容は、後で消しても取り戻せない。コミットの前に差分を見て、下の「安全ルール」の実在の値が無いことを確かめる。プロファイル名や個人名は、自動の検査では見つからない。
- メンテナーは `main` に直接 push する。時期は、利用者が使える状態になった区切り (タスクや修正の完了時) と、作業を終えるとき。作りかけの状態は push しない。それ以外の人は、フォークからプルリクエストを出す。
- push の後に CI の結果を見る (`gh run watch`)。失敗したら、次の作業より先に直す。
- push 済みの履歴は書き換えない (`--force` を使わない)。フックを `--no-verify` で飛ばした状態で push しない。

## コマンド

| 目的                | コマンド                                                        |
| ------------------- | --------------------------------------------------------------- |
| ツール導入          | `mise install`                                                  |
| 依存導入            | `mise run setup`                                                |
| 品質ゲート (必須)   | `mise run check`                                                |
| 機密情報の検査      | `mise run secrets`                                              |
| 整形 + 自動修正     | `mise run format`                                               |
| テストのみ          | `mise run test` (絞り込み: `uv run pytest tests/core -k graph`) |
| 起動                | `mise run run -- --profile <name>`                              |
| Textual 開発モード  | `mise run dev` と `mise run console`                            |
| Emulator の結合テスト | `mise run test:emulator` (任意。専用の Emulator を起動して止める) |
| AWS Emulator の更新 | `mise run emulator:update` (検証のみなら `-- --check`)          |

コミット前フックが `mise run check` を、push 前フックが `mise run secrets` を実行する (`.githooks/`)。`mise run setup` で有効になる。CI も同じ 2 つを実行する。

依存の追加は `uv add <pkg>` / `uv add --dev <pkg>`。`pyproject.toml` を手で編集した場合は `uv lock` を実行する。

検証環境の再認証が必要な場合は `aws sso login --sso-session <name>` を実行する。実際のセッション名やブラウザの指定など、環境に固有の手順は `CLAUDE.local.md` (コミットしない) に書く。

## アーキテクチャ上の必須ルール

パッケージは `src/aws_ops_pane/` 配下。依存方向は下表のとおりで、逆向きの import は禁止 (`tests/test_architecture.py` が検査する)。

| パッケージ  | 役割                                                        | import してよいもの                                                    |
| ----------- | ----------------------------------------------------------- | ---------------------------------------------------------------------- |
| `core`      | モデル、グラフ、レジストリ、正規化、i18n、時刻整形          | 標準ライブラリ、`pydantic`、`jmespath`、`locales` (カタログの読み込み) |
| `config`    | 設定ファイル・状態ファイル・パス                            | `core`                                                                 |
| `aws`       | セッション、クライアント、認証、並列取得                    | `core`、`config`、`boto3` / `botocore`                                 |
| `resources` | リソース種別ごとのアダプタとミューテータ                    | `core`、`aws`                                                          |
| `views`     | 複合ビュー定義                                              | `core`                                                                 |
| `audit`     | スナップショット保存、Git 操作                              | `core`、`config`、`ruamel.yaml`                                        |
| `mutation`  | 変更ドキュメント、検証ゲート、計画、実行                    | `core`、`config`、`aws`、`audit`、`ruamel.yaml`                        |
| `org`       | マルチアカウント基盤の定義、計画、適用 (`aws-ops-pane org`) | `core`、`config`、`aws`、`ruamel.yaml`                                 |
| `tui`       | 画面、ウィジェット、ナビゲーション                          | 上記すべて、`textual`                                                  |

- `textual` と `rich` を import してよいのは `tui` だけ。`boto3` / `botocore` は `aws`・`resources`・`mutation` だけ。
- AWS API の呼び出しは同期 (boto3)。UI スレッドから直接呼ばず、Textual のスレッドワーカー経由にする。
- 画面に出す文言はすべて `t("key")` で引く。文字列リテラルを UI に直書きしない。キーを足したら `locales/` の全言語に足す。
- 時刻は内部では常に UTC の aware `datetime`。表示直前に `core.timefmt` で変換する。

## リソース種別を追加するとき

1. [docs/specs/08-resource-catalog.md](docs/specs/08-resource-catalog.md) に行を足す (API、ID、列、リレーション、変更可否)。
2. `resources/<service>/<type>.py` に `ResourceAdapter` を実装し `@register` を付ける。列とリレーションは宣言で書く。
3. `resources/__init__.py` の `ADAPTER_MODULES` に追加する (並び順がサイドバーの順になる)。
4. `locales/*.json` に列名などのキーを足す。
5. moto を使ったアダプタテストを `tests/resources/` に足す (取得、リレーション、正規化)。

仕様は [docs/specs/02-resource-graph.md](docs/specs/02-resource-graph.md)。

## 安全ルール (必ず守る)

- **実 AWS に対して変更系 API を実行しない。** 開発・テストでの AWS 呼び出しは moto、botocore `Stubber`、AWS Emulator に限る。例外は、アカウントの持ち主が明示的に許可した検証用メンバーアカウントで、検証に必要なリソースを作成・変更・削除する場合だけ。エージェントへの継続的な許可は `CLAUDE.local.md` に書く。実行前に `aws sts get-caller-identity` でアカウントを確かめ、課金のあるリソースは確認が済んだらすぐ消す。管理アカウント、組織、IAM Identity Center の変更は含まない。
- AWS Emulator を使う前に `aws sts get-caller-identity` がアカウント `000000000000` を返すことを確認する。それ以外なら実 AWS に向いているので中止する。
- TLS 検証を無効化しない (`verify=False`、`--no-verify-ssl` は禁止)。
- 実在のアカウント ID、ARN、プロファイル名、SSO セッション名、認証情報をコード・テスト・ドキュメント・コミットに含めない。例示には `123456789012` と架空の名前を使う。
- `.aws-emulator/` と監査ディレクトリの中身をコミットしない。
- `scripts/verify-env/` は、ユーザーが実アカウントに手動確認用のリソースを作るためのもの ([docs/manual-verification.md](docs/manual-verification.md))。エージェントが実行してよい相手は、AWS Emulator と、上の許可がある検証用メンバーアカウントだけ (`create-member-account.sh` は管理アカウントを変更するので除く)。
- AWS Emulator の更新は、`scripts/update-aws-emulator.sh` で行う。`sudo` を使うので、エージェントは、継続的な許可が無ければ先に尋ねる。`sudo` がパスワードを求める環境では実行できないので、その場合はユーザーに依頼する。

## コーディング規約

- Python 3.14。型注釈は必須 (mypy strict)。`Any` は AWS 応答の `raw` など境界に限定する。
- 整形と Lint は Ruff (行長 100)。設定は `pyproject.toml`。
- 識別子・コード内コメント・docstring・ログ・コミットの件名は英語。`docs/` と `tasks/` は日本語。
- 例外は握りつぶさない。捕捉するのは代替動作がある場合だけ。AWS のエラーは `aws` 層で `core.errors` の型に写像する。
- ページングは必ず paginator を使う。クライアントは `ClientFactory` から取得し、ループ内で生成しない。
- 新しい依存を足す前に、標準ライブラリや既存依存で足りないかを確認する。足す場合は理由を `lessons.md` か PR に残す。

## テスト方針

- 純粋ロジック (`core`、`mutation`、`audit`) は単体テストで広く覆う。
- アダプタは moto、エラー経路 (権限不足、DryRun 応答、スロットリング) は `Stubber` で検証する。
- 画面は Textual の `App.run_test()` (Pilot) で操作を検証する。AWS には接続せず、`tests/tui/fakes.py` の `FakeServices` を渡す。
- テスト名か docstring に対応する要件 ID を書く (例: `test_filter_and_tokens  # TUI-04`)。

詳細は [docs/specs/09-dev-environment.md](docs/specs/09-dev-environment.md)。
