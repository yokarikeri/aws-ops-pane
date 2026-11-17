# 09. 開発環境と品質 (`DEV`)

## 1. 目的

誰が (人でもエージェントでも) 作業しても同じ手順で環境を作れ、同じ基準で品質を確認できるようにする。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| DEV-01 | ツールは mise で導入する | `mise install` だけで `aws`、`python`、`uv`、`ruff` がそろう。実バージョンは `mise.lock` で固定する | 01 |
| DEV-02 | Python の依存は uv で管理する | `mise run setup` (`uv sync`) で実行時と開発時の依存がそろう。`uv.lock` をコミットする | 01 |
| DEV-03 | 開発コマンドは mise のタスクに一本化する | 起動、整形、Lint、型検査、テスト、品質ゲートが `mise run <task>` で実行できる | 01 |
| DEV-04 | 品質ゲート | `mise run check` が、整形の検査、Lint、mypy (strict)、pytest をすべて実行し、1 つでも失敗すれば失敗する | 01 |
| DEV-05 | 自動テストは実 AWS に接続しない | 認証情報が無い環境でも全テストが通る。テストはダミーの認証情報を設定し、利用者の AWS 設定を読まない | 01 |
| DEV-06 | 依存方向を検査する | `tests/test_architecture.py` が、[AGENTS.md](../../AGENTS.md) の表に反する import を検出して失敗する | 01 |
| DEV-07 | Emulator による結合テストは任意 | 互換性が確認できた操作に限り、明示的に指定したときだけ実行される。既定のテスト実行には含めない | 01 (判断)、02 以降 (実装) |
| DEV-09 | コミット前の検査 | `mise run setup` を実行したリポジトリでは、コミットの前に `mise run check` が走り、失敗するとコミットされない | 01 |
| DEV-08 | 配布 | `uv tool install` で `aws-ops-pane` コマンドが導入できる | 04 |

## 3. 設計

### 3.1 ツール ([mise.toml](../../mise.toml))

| ツール | 管理 | 備考 |
| --- | --- | --- |
| AWS CLI | mise | `aws sso login` などの認証操作に使う。アプリは `PATH` から呼ぶ |
| Python 3.14.10 | mise | `UV_PYTHON_DOWNLOADS=never` を設定し、uv に別の Python を取得させない |
| uv | mise | 依存管理、仮想環境、実行 |
| ruff | mise | 整形と Lint。開発依存には入れない (バージョンを 1 か所で決める) |
| mypy、pytest など | uv (開発依存) | `uv run` で実行 |

`latest` 指定のツールは `mise lock` でロックし、`mise.lock` をコミットする。更新は `mise upgrade` の後に `mise lock` で行う。

### 3.2 `pyproject.toml`

次の内容で作る (P1-01)。この構成で、Python 3.14.10 上の `uv sync`、`ruff check`、`mypy`、`pytest` が通ることを 2026-11-16 に確認した。

```toml
[project]
name = "aws-ops-pane"
version = "0.1.0"
description = "TUI mini AWS management console for day-to-day operations"
readme = "README.md"
requires-python = ">=3.14"
dependencies = [
    "textual>=8.2,<9",
    "boto3>=1.44",
    "pydantic>=2.14,<3",
    "ruamel.yaml>=0.19",
    "jmespath>=1.0",
]

[project.scripts]
aws-ops-pane = "aws_ops_pane.cli:main"

[dependency-groups]
dev = [
    "mypy>=2.4",
    "boto3-stubs[ec2,elbv2,iam,sts]>=1.44",
    "types-jmespath>=1.0",
    "pytest>=9.2",
    "pytest-asyncio>=1.5",
    "moto[ec2,elbv2,iam,sts]>=5.2",
    "textual-dev>=1.8",
]

[build-system]
requires = ["uv_build>=0.13,<0.14"]
build-backend = "uv_build"

[tool.ruff]
line-length = 100
target-version = "py314"
src = ["src", "tests"]
extend-exclude = ["*.md"]  # do not reformat code blocks in the docs

[tool.ruff.lint]
select = ["E", "F", "W", "I", "N", "UP", "B", "C4", "SIM", "PTH", "RUF"]

[tool.mypy]
python_version = "3.14"
strict = true
plugins = ["pydantic.mypy"]
files = ["src", "tests"]

[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
addopts = "-ra --strict-markers -m 'not emulator'"
markers = ["emulator: requires a running AWS Emulator (opt-in)"]
```

補足:

- `jmespath` は botocore 経由でも入るが、直接 import するので明示する。型スタブが同梱されていないため、mypy strict には `types-jmespath` が要る (無いと `import-untyped` で失敗することを確認済み)。
- `pytest-textual-snapshot` は Phase 02 で採否を決めてから足す ([03-tui-ux.md](03-tui-ux.md) §5)。
- ビルドバックエンドは `uv init --package` の既定 (`uv_build`) に合わせる。
- Textual は `<9` で上限を切る。メジャー更新は、変更点を確認してから個別のタスクで行う。

### 3.3 タスク

| タスク | 内容 |
| --- | --- |
| `mise run setup` | `uv sync` と、Git フックの有効化 (`git config core.hooksPath .githooks`) |
| `mise run run` | TUI を起動 (`mise run run -- --profile foo` のように引数を渡せる) |
| `mise run dev` | Textual の開発モードで起動。別の端末で `mise run console` |
| `mise run format` | `ruff format` と `ruff check --fix` |
| `mise run lint` | `ruff format --check` と `ruff check` |
| `mise run typecheck` | `uv run mypy` |
| `mise run test` | `uv run pytest` |
| `mise run check` | `lint`、`typecheck`、`test` をすべて実行 |

### 3.3.1 コミット前フック

`.githooks/pre-commit` が `mise run check` を実行する。`mise run setup` がこのディレクトリを `core.hooksPath` に設定する。

- 急ぐときは `git commit --no-verify` で飛ばせる。ただし、完了扱いにする前に `mise run check` を通すこと。
- テストが増えてコミットが遅くなったら、フックで実行する範囲を見直す。

### 3.4 テストの構成

```text
tests/
  conftest.py            # ダミーの認証情報、AWS 設定ファイルの隔離、言語とタイムゾーンの初期化
  core/ config/ aws/ resources/ mutation/ audit/ tui/
  test_architecture.py
  test_locales.py
```

`conftest.py` の自動適用フィクスチャで、すべてのテストに次を設定する (DEV-05)。

- `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` にダミーの値、`AWS_DEFAULT_REGION` に固定のリージョン。
- `AWS_CONFIG_FILE` と `AWS_SHARED_CREDENTIALS_FILE` を一時ディレクトリの空ファイルに向ける。
- `AWS_PROFILE` などの認証関連の環境変数を消す。
- `XDG_CONFIG_HOME`、`XDG_STATE_HOME`、`XDG_DATA_HOME` を一時ディレクトリに向ける。

層ごとの手段:

| 層 | 手段 | 用途 |
| --- | --- | --- |
| 単体 | pytest のみ | `core`、`config`、`mutation` と `audit` の純粋な部分 |
| Git | 一時ディレクトリで実際の `git` を実行 | `audit` |
| AWS (正常系) | moto の `mock_aws` | アダプタ、ミューテータ |
| AWS (異常系) | botocore `Stubber` | 権限不足、DryRun 応答、スロットリング、トークン失効 |
| 画面 | `App.run_test()` と Pilot (pytest-asyncio) | キー操作の流れ、端末サイズごとの挙動 |
| 結合 (任意) | AWS Emulator、`@pytest.mark.emulator` | moto と異なる実装での確認 |
| 実 AWS | 手動の確認手順 (`tasks/phase-NN/plan.md` に記載) | フェーズ完了時。利用者が実施 |

画面のテストでは、AWS へ接続せず、偽のグラフか moto を使った取得結果を注入する。そのため `tui` は、取得処理を差し替えられる形 (アプリの生成時に依存を渡す) にする。

### 3.5 依存方向の検査

`tests/test_architecture.py` は `src/aws_ops_pane/` の各ファイルを AST で解析し、import 先を調べる。

- パッケージ間の import が [AGENTS.md](../../AGENTS.md) の表にあるものだけであること。
- `textual` の import が `tui` に限られること。
- `boto3` / `botocore` の import が `aws`、`resources`、`mutation` に限られること。

### 3.6 AWS Emulator の位置づけ

moto とは別の実装で読み取り系の操作を確かめる、任意の結合テスト層として採用する (P1-15 の結論)。既定のテスト実行には含めず、`@pytest.mark.emulator` を付けて明示的に実行する。実装は P2-18。

**互換性チェックの結果 (2026-11-17)**

`aws-emulator` スキルの手順で、操作ごとに判定した。対象は確認時点の最新リリース v1.0.471 (レポートのコミット `91eb64ca`、採点 2026-11-16、sha256 `1d6efe5e…00cb2ec`)、トレース集のコミットは `4df2823b`。開発機の Emulator は同日に 1.0.487 へ更新済み。**この表は v1.0.471 に対する判定であり、1.0.487 では取り直していない。** P2-18 の着手時に、その時点の最新リリースで取り直す。

| 操作 | 判定 | 根拠のトレース |
| --- | --- | --- |
| `sts:GetCallerIdentity` | WILL WORK | `sts/get-caller-identity-is-stable-across-calls`、`sts/get-caller-identity-reflects-iam-user` (ともに passed) |
| `ec2:DescribeRegions` | WILL WORK | `ec2/op-contract-describe-regions` (passed) |
| `ec2:DescribeVpcs` | WILL WORK | `ec2/op-contract-describe-vpcs` (passed) |
| `ec2:DescribeSubnets` | WILL WORK | `ec2/vpc-subnet-create-describe-delete-lifecycle` (passed) |
| `ec2:DescribeRouteTables` | WILL WORK | `ec2/op-contract-describe-route-tables` (passed) |
| `ec2:DescribeSecurityGroups` | WILL WORK | `ec2/security-group-authorize-revoke-ingress` (passed) |
| `ec2:DescribeInstances` | WILL WORK | `ec2/create-tags-and-filter-describe-instances` (passed) |
| `ec2:DescribeNetworkInterfaces` | **WILL NOT WORK** (FAILING_TRACE) | `ec2/describe-network-interfaces-contract` (mismatch) |
| `ec2:DescribeAddresses` | WILL WORK | `ec2/op-contract-describe-addresses` (passed) |
| `ec2:DescribeImages` (`ImageIds` 指定) | WILL WORK | `ec2/op-contract-describe-images` (passed) |
| `ec2:DescribeImages` (`Owners=self`) | **WILL NOT WORK** (UNVERIFIED) | 直接のトレースなし (自己所有の一覧を主題にしたものが無い) |
| `ec2:DescribeVolumes` | WILL WORK | `ec2/op-contract-describe-volumes` (passed) |
| `elbv2:DescribeLoadBalancers` | WILL WORK | `elbv2/op-contract-describe-load-balancers` (passed) |
| `elbv2:DescribeListeners` | WILL WORK | `elbv2/op-contract-describe-listeners` (passed) |
| `elbv2:DescribeRules` | WILL WORK | `elbv2/describe-rules-returns-priority-ordered` (passed) |
| `elbv2:DescribeTargetGroups` | WILL WORK | `elbv2/op-contract-describe-target-groups` (passed) |
| `elbv2:DescribeTargetHealth` | WILL WORK | `elbv2/register-targets-and-describe-health` (passed) |
| `iam:ListRoles` | WILL WORK | `iam/op-contract-list-roles`、`iam/list-roles-includes-created` (ともに passed) |
| `iam:ListInstanceProfiles` | WILL WORK | `iam/op-contract-list-instance-profiles` (passed) |
| `iam:ListAccountAliases` | WILL WORK | `iam/list-account-aliases-contract` (passed) |

判定を変えるもの: ENI は上記トレースが passed になること。自己所有 AMI は、`Owners=self` の一覧を主題にしたトレースがトレース集に入り、それが passed になること。

未確認の操作 (使う時点で同じ手順で確認する): `elbv2:DescribeTags`、`iam:GetRole`、`iam:ListAttachedRolePolicies`、`iam:ListRolePolicies`、および Phase 03 以降の変更系の操作すべて。

**使うときの決まり**

- 結合テストの対象は、上の表で WILL WORK の操作だけにする。ENI (`ec2.network-interface`) と自己所有 AMI の取得は対象から外し、moto と `Stubber` で検証する。
- Emulator の制約: アカウントは `000000000000` の 1 つ、リージョンごとの分離なし、状態はメモリ上のみ、リクエストを拒否しない (権限不足の経路は試せない)。
- テストの前に `aws sts get-caller-identity` が `000000000000` を返すことを確認する。それ以外なら実 AWS に向いているので中止する。
- 実行ごとに生成される設定・認証情報・証明書はコミットしない。TLS 検証は無効にしない。
- 更新は `mise run emulator:update` (`scripts/update-aws-emulator.sh`) で行う。パッケージ・署名・公開鍵を取得し、鍵のフィンガープリント (`98BC F336 A3BE 53B7 34E9 67C5 2E5B F49B D940 F624`) と署名を検証してから、`sudo apt-get install` する。`-- --check` を付けると検証だけを行う。起動中の Emulator があると止まる (更新で状態が消えるため)。
- 更新は確認なしで行ってよい (2026-11-17 にユーザーが許可)。

**実際に動かした結果 (2026-11-17、Emulator 1.0.487)**

- 本ツールの取得経路 (`sts:GetCallerIdentity`、`ec2:DescribeVpcs` / `DescribeSubnets` / `DescribeRouteTables`) で、Emulator 上のリソースを一覧・関連ジャンプ・詳細まで表示できた。
- [手動確認用のスクリプト](../manual-verification.md) の作成と削除が通った。使った操作は、VPC・サブネット・ルートテーブル・インターネットゲートウェイの作成と削除、追加 CIDR の関連付け、IAM ロールの作成と削除。

### 3.7 手動確認

フェーズの完了時に、利用者が実アカウントで確認する。手順はそのフェーズの `plan.md` に書く。Phase 01 - 02 は読み取りだけ。Phase 03 以降の変更の確認は、検証用のアカウントか、消してよいリソースで行う。

## 4. テスト観点

この仕様そのものの確認:

| 対象 | 方法 |
| --- | --- |
| DEV-01 - 04 | 新しい作業ディレクトリで `mise install`、`mise run setup`、`mise run check` が通ること |
| DEV-05 | 認証関連の環境変数と `~/.aws` が無い状態で `mise run test` が通ること |
| DEV-06 | 禁止された import を一時的に加えると `test_architecture.py` が失敗すること |

## 5. 決定事項と保留

- 未定: CI の導入。必要になった時点で検討する。
- 未決: カバレッジの計測と目標値。実装が進んだ時点で、必要そうなら `pytest-cov` などを入れる。
- 決定: コミット前フックで `mise run check` を実行する (DEV-09)。
