# Phase 01 タスク

計画は [plan.md](plan.md)、書き方は [../README.md](../README.md)。状態: `[ ]` 未着手、`[~]` 進行中、`[x]` 完了。

## A. 土台

- [x] **P1-01 リポジトリと雛形**
  - `git init`。`uv init --package` 相当の `src/aws_ops_pane/` 構成を作る。
  - `pyproject.toml` を [09-dev-environment §3.2](../../docs/specs/09-dev-environment.md) の内容で作り、`uv sync` で `uv.lock` を生成する。
  - `mise lock` で `mise.lock` を生成する。
  - `aws-ops-pane --version` が動く最小の `cli.py` と、そのテストを 1 つ書く。
  - 要件: DEV-01、DEV-02、DEV-03、DEV-04。完了の目安: `mise run check` が通る。
- [x] **P1-02 テストの共通設定と依存方向の検査**
  - `tests/conftest.py` に、ダミーの認証情報、AWS 設定ファイルと XDG ディレクトリの隔離を入れる。
  - `tests/test_architecture.py` を書く。禁止された import を一時的に入れて、失敗することを確かめる。
  - 要件: DEV-05、DEV-06。前提: P1-01。
- [x] **P1-03 設定と状態**
  - `config/paths.py`、`config/settings.py` (Pydantic、`extra="forbid"`)、`config/state.py` (置き換えによる書き込み、破損時は既定値)。
  - `docs/examples/config.toml` を置き、検証を通ることをテストする。
  - 引数の解析 (`--profile`、`--region`、`--read-only`、`--config`、`--audit-dir`、`--lang`、`--tz`) と優先順位。
  - 要件: CFG-01 - 07。前提: P1-02。
- [x] **P1-04 i18n と時刻**
  - `core/i18n.py` (`t()`、フォールバック)、`locales/en.json`、`tests/test_locales.py`。
  - `core/timefmt.py` (UTC から表示用への変換、`local` の扱い)。
  - 要件: I18N-01、02、04、05、07、08。前提: P1-02。

## B. 中核

- [x] **P1-05 モデル、グラフ、レジストリ**
  - `core/model.py`、`core/adapter.py` (`ResourceAdapter`、`ColumnDef`、`RelationDef`、共通列の補助関数)、`core/registry.py`、`core/graph.py`、`core/view.py` (既定ビューの自動生成)、`core/errors.py`。
  - JMESPath と関数の両方の形式、双方向リレーション、未解決の参照をテストする。
  - 要件: RES-01 - 05。前提: P1-02。
- [x] **P1-06 コンテキストと認証**
  - `aws/context.py` (プロファイルの列挙と種別の判定、`AwsContext`)、`aws/clients.py` (`ClientFactory`)、`aws/auth.py` (例外の写像、ログインコマンドと `BROWSER` の決定)。
  - 身元の確認 (`sts:GetCallerIdentity`)、リージョンの一覧とフォールバック。
  - 要件: CTX-01 - 04、CTX-07、CTX-10。前提: P1-03。
- [x] **P1-07 取得**
  - `aws/fetcher.py`: `depends_on` による段階分け、段階内の並列実行、種別ごとの状態通知、失敗の隔離、依存先の失敗の伝播。
  - 偽のアダプタでテストする。権限不足は `Stubber` で確かめる。
  - 要件: RES-06、RES-07。前提: P1-05、P1-06。
- [x] **P1-08 ネットワークのアダプタ**
  - `resources/ec2/vpc.py`、`subnet.py`、`route_table.py`。サブネットのルートテーブルは関数形式のリレーションで書く。
  - moto でテストする (取得、リレーション、0 件)。3 つ目を足すときに `core` を変えずに済むことを確かめる。
  - 要件: CAT-01、RES-02、RES-03。前提: P1-07。

## C. 画面

- [x] **P1-09 アプリの骨組みと一覧**
  - `tui/app.py` (依存を外から渡せる形)、コンテキスト表示、サイドバー (種別、件数、状態)、キー案内。
  - `tui/widths.py` (幅の割り当て、全角を考慮した省略) と一覧表。列見出しでの並べ替え。
  - 取得はスレッドワーカーで行い、完了ごとにサイドバーを更新する。
  - 要件: TUI-01 - 03、TUI-13、CTX-05。前提: P1-08。
- [x] **P1-10 コンテキストの選択と SSO ログイン**
  - プロファイルとリージョンの選択画面 (絞り込み付き)。`p` での切り替え、進行中の取得の取り消し。
  - 失効の検知 → 確認 → サスペンドしてログイン → 再試行。実機 (WSL) で早めに確かめる。
  - 要件: CTX-01、CTX-02、CTX-06、CTX-08。前提: P1-09。
- [x] **P1-11 検索**
  - `/` での入力、空白区切りの AND、件数表示、`Esc` での解除。対象は表示列、ID、Name、タグの値。
  - 要件: TUI-04。前提: P1-09。
- [x] **P1-12 詳細**
  - 概要、関連、JSON の 3 タブ。時刻は表示用のタイムゾーンに変換する。
  - 要件: TUI-05。前提: P1-09。
- [x] **P1-13 関連ジャンプとナビゲーションスタック**
  - `tui/nav.py` (`ViewState` の積み下ろしと復元)、`r` のメニュー、詳細の関連タブからのジャンプ、パンくず。
  - 要件: TUI-06、TUI-07、RES-04。前提: P1-11、P1-12。
- [x] **P1-14 リフレッシュ、エラー表示、ヘルプ**
  - `Ctrl+R`、最終取得時刻、差し替え後のカーソルの復元。種別ごとのエラー理由の表示。`?` のヘルプ (キー定義から生成)。
  - ログ出力 (ローテーション、認証情報を出さない)。
  - 要件: TUI-08、TUI-13、TUI-14、RES-08、CTX-10。前提: P1-13。

## D. 確認と締め

- [x] **P1-15 AWS Emulator の互換性確認**
  - `aws-emulator` スキルの互換性チェックに従い、Phase 01 - 02 で使う操作を確認する: `ec2:DescribeVpcs`、`DescribeSubnets`、`DescribeRouteTables`、`DescribeSecurityGroups`、`DescribeInstances`、`DescribeNetworkInterfaces`、`DescribeAddresses`、`DescribeImages`、`DescribeVolumes`、`elasticloadbalancing:DescribeLoadBalancers`、`DescribeListeners`、`DescribeRules`、`DescribeTargetGroups`、`DescribeTargetHealth`、`iam:ListRoles`、`ListInstanceProfiles`、`sts:GetCallerIdentity`。
  - 結果に応じて、結合テスト層を採用するか見送るかを決め、[09-dev-environment §3.6](../../docs/specs/09-dev-environment.md) と `lessons.md` を更新する。採用する場合のタスクは Phase 02 の `todo.md` に足す。
  - 要件: DEV-07。前提: なし (他のタスクと並行できる)。
  - 結果: 任意の結合テスト層として採用。18 項目が WILL WORK、ENI の取得と自己所有 AMI の取得は WILL NOT WORK。実装は P2-18。
- [x] **P1-16 フェーズの締め**
  - [plan.md](plan.md) の完了条件を確認する。手動確認を利用者に依頼し、結果を `lessons.md` に書く。
  - `lessons.md` と `backlog.md` を見直し、Phase 02 の `todo.md` を詳細化する。
  - [../README.md](../README.md) の状態を更新する。
  - 前提: P1-01 - 15。
  - 状況 (2026-11-17): 手動確認の手順 1 は済み。手順 3 以降は、検証用の環境 ([docs/manual-verification.md](../../docs/manual-verification.md)) を作ってから行う。
  - 状況 (2026-12-23): 検証用アカウントができた。デフォルト VPC だけの状態で、実 AWS の読み取りと画面の表示を Pilot で確認済み。見つかった表示の問題 (80 桁で読み取り専用の印が切れる) は修正済み。
  - 結果 (2026-12-23): 検証用リソースを作り、手順 3 - 8 を実 AWS に対して Pilot で操作して確認した。3 種別の ID の集合は AWS CLI の結果と一致し、検索、関連ジャンプ、リージョン切り替え、権限不足の表示も期待どおり。80 桁ではサブネットの右側の列が横スクロールになる (仕様どおり。P2-11 で見直す)。バックログは Phase 02 へ振り分け済み。実際の端末での見た目は利用者が確認し、問題なし。
