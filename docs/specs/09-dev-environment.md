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
| DEV-10 | 公開前の点検 | push の前と CI で `mise run secrets` が走り、認証情報か実在の AWS の ID が履歴にあれば失敗する | — |
| DEV-11 | CI | `main` への push とプルリクエストで、`mise run secrets` と `mise run check` が実行される | — |
| DEV-08 | 配布 | `uv tool install` で `aws-ops-pane` コマンドが導入できる | 04 |

## 3. 設計

### 3.1 ツール ([mise.toml](../../mise.toml))

| ツール | 管理 | 備考 |
| --- | --- | --- |
| AWS CLI | mise | `aws sso login` などの認証操作に使う。アプリは `PATH` から呼ぶ |
| Python 3.14.10 | mise | `UV_PYTHON_DOWNLOADS=never` を設定し、uv に別の Python を取得させない |
| uv | mise | 依存管理、仮想環境、実行 |
| ruff | mise | 整形と Lint。開発依存には入れない (バージョンを 1 か所で決める) |
| gitleaks | mise | 機密情報の検査 (§3.3.2) |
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
markers = ["emulator: starts a private AWS Emulator (opt-in)"]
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
| `mise run test` | `uv run pytest` (最大 12 並列) |
| `mise run test:emulator` | AWS Emulator を使う結合テスト (§3.6)。`check` には含めない |
| `mise run check` | `lint`、`typecheck`、`test` をすべて実行 |
| `mise run secrets` | 認証情報と実在の AWS の ID を、全履歴とステージ済みの変更から探す (1 秒ほど) |

### 3.3.1 コミット前フック

`.githooks/pre-commit` が `mise run check` を実行する。`mise run setup` がこのディレクトリを `core.hooksPath` に設定する。

- 急ぐときは `git commit --no-verify` で飛ばせる。ただし、完了扱いにする前に `mise run check` を通すこと。
- テストが増えてコミットが遅くなったら、フックで実行する範囲を見直す。

### 3.3.2 push 前フック

`.githooks/pre-push` が `mise run secrets` を実行する。規則は `.gitleaks.toml` で、gitleaks の既定の規則に、AWS アカウント ID、リソース ID、SSO の開始 URL を足している。

- 例示に使う値 (`123456789012`、`i-0123456789abcdef0`、`example.awsapps.com` など) だけを許可する。新しい例示が要るときも、まずこれらを使う。
- プロファイル名、SSO セッション名、個人名は機械では見分けられない。コミットの前に差分を目で確かめる。
- 見つかったら、push する前に、その値を含むコミットを直す。push した後に見つかった認証情報は、履歴から消すより先に無効にする。

### 3.3.3 CI

`.github/workflows/check.yml` が、ローカルのフックと同じ検査を GitHub Actions で行う。AWS の認証情報は渡さない。アクションはコミットのハッシュで固定する。Emulator の結合テストは含めない。

### 3.4 テストの構成

```text
tests/
  conftest.py            # ダミーの認証情報、AWS 設定ファイルの隔離、言語とタイムゾーンの初期化
  core/ config/ aws/ resources/ mutation/ audit/ tui/
  emulator/              # AWS Emulator を使う結合テスト (任意、§3.6)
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

moto とは別の実装で API の操作を確かめる、任意の結合テスト層として使う (P1-15 で採用、P2-18 で読み取り、P3-19 で変更を実装)。既定のテスト実行には含めず、`mise run test:emulator` で明示的に実行する。

**互換性チェックの結果: 読み取り (2026-12-24)**

`aws-emulator` スキルの手順で、操作ごとに判定した。対象は確認時点の最新リリース v1.0.1371 (開発機の版と同じ。レポートのコミット `0749643a`、採点 2026-12-23、sha256 `3c86a1a2…5260c4`)、トレース集のコミットは `f50b34c6`。WILL WORK の根拠のトレースはすべて passed。

| 操作 | 判定 | 根拠のトレース |
| --- | --- | --- |
| `sts:GetCallerIdentity` | WILL WORK | `sts/get-caller-identity-is-stable-across-calls` |
| `ec2:DescribeRegions` | WILL WORK | `ec2/op-contract-describe-regions` |
| `ec2:DescribeVpcs` | WILL WORK | `ec2/op-contract-describe-vpcs` |
| `ec2:DescribeSubnets` | WILL WORK | `ec2/op-contract-describe-subnets-notfound-rejected`、`ec2/vpc-subnet-create-describe-delete-lifecycle` |
| `ec2:DescribeRouteTables` | WILL WORK | `ec2/op-contract-describe-route-tables` |
| `ec2:DescribeSecurityGroups` | WILL WORK | `ec2/security-group-authorize-revoke-ingress` |
| `ec2:DescribeInstances` | WILL WORK | `ec2/create-tags-and-filter-describe-instances` |
| `ec2:DescribeNetworkInterfaces` | WILL WORK | `ec2/describe-network-interfaces-contract` |
| `ec2:DescribeAddresses` | WILL WORK | `ec2/op-contract-describe-addresses` |
| `ec2:DescribeImages` (`Owners=self`、`IncludeDeprecated=True`) | **WILL NOT WORK** (UNVERIFIED) | 直接のトレースなし |
| `ec2:DescribeImages` (`image-id` フィルタ、`IncludeDeprecated=True`) | **WILL NOT WORK** (UNVERIFIED) | 直接のトレースなし |
| `ec2:DescribeVolumes` | WILL WORK | `ec2/op-contract-describe-volumes` |
| `elbv2:DescribeLoadBalancers` | WILL WORK | `elbv2/op-contract-describe-load-balancers` |
| `elbv2:DescribeListeners` | WILL WORK | `elbv2/op-contract-describe-listeners` |
| `elbv2:DescribeRules` | WILL WORK | `elbv2/describe-rules-returns-priority-ordered` |
| `elbv2:DescribeTargetGroups` | WILL WORK | `elbv2/op-contract-describe-target-groups` |
| `elbv2:DescribeTargetHealth` | WILL WORK | `elbv2/register-targets-and-describe-health` |
| `elbv2:DescribeTags` | WILL WORK | `elbv2/op-contract-describe-tags` |
| `iam:ListRoles` | WILL WORK | `iam/op-contract-list-roles`、`iam/list-roles-includes-created`、`iam/get-role-returns-tags-list-roles-omits-them` |
| `iam:GetRole` | WILL WORK | `iam/get-role-returns-tags-list-roles-omits-them` |
| `iam:ListAttachedRolePolicies` | WILL WORK | `iam/op-contract-list-attached-role-policies-multi-attach-detach` |
| `iam:ListRolePolicies` | WILL WORK | `iam/list-role-inline-policies` |
| `iam:ListInstanceProfiles` | WILL WORK | `iam/op-contract-list-instance-profiles` |
| `iam:ListAccountAliases` | WILL WORK | `iam/list-account-aliases-contract` |

`DescribeImages` の判定が変わる条件: 本ツールと同じ引数の組み合わせを確かめるトレースがトレース集に入り、それが passed になること。

**互換性チェックの結果: 変更 (2026-12-24)**

同じ手順で判定した。対象は確認時点の最新リリース v1.0.1376 (レポートのコミット `b0cac485`、採点 2026-12-24、sha256 `d12a2de2…740a2d`)、トレース集のコミットは `f50b34c6`。開発機も更新済み。

| 操作 | 判定 | 根拠のトレース |
| --- | --- | --- |
| `ec2:CreateTags` | WILL WORK | `ec2/create-tags-one-call-tags-three-resource-types-and-overwrites-one` |
| `ec2:DeleteTags` (値の指定なし) | WILL WORK | `ec2/delete-tags-key-without-value-strips-the-key-from-every-listed-resource-whatever-its-value` |
| `ec2:AuthorizeSecurityGroupIngress` | WILL WORK | `ec2/ingress-request-with-three-permissions-adds-three-independently-revocable-rules` |
| `ec2:AuthorizeSecurityGroupEgress` | WILL WORK | `ec2/egress-authorize-of-several-ranges-reports-one-rule-per-range` |
| `ec2:RevokeSecurityGroupIngress` | WILL WORK | `ec2/revoking-a-described-ingress-rule-by-its-properties-needs-no-description` |
| `ec2:RevokeSecurityGroupEgress` | **WILL NOT WORK** (FAILING_TRACE) | `ec2/op-contract-revoke-security-group-egress` が mismatch |
| `ec2:UpdateSecurityGroupRuleDescriptionsIngress` / `Egress` | WILL WORK | `ec2/op-contract-update-security-group-rule-descriptions-ingress`、同 `-egress` |
| 上の EC2 の操作に `DryRun=True` を付けたもの | **WILL NOT WORK** (UNVERIFIED) | 直接のトレースなし |
| `elbv2:AddTags`、`elbv2:RemoveTags` | WILL WORK | `elbv2/add-remove-tags-round-trip` |
| `elbv2:RegisterTargets` | WILL WORK | `elbv2/register-targets-and-describe-health` |
| `elbv2:DeregisterTargets` | WILL WORK | `elbv2/deregister-targets-transitions-state` |
| `iam:TagRole` | WILL WORK | `iam/tag-role` |
| `iam:UntagRole` | WILL WORK | `iam/untag-role` |
| `iam:SimulatePrincipalPolicy` | WILL WORK | `iam/op-contract-simulate-principal-policy` |

判定が変わる条件: `RevokeSecurityGroupEgress` は、上のトレースが passed になること。`DryRun` は、その成功と拒否を確かめるトレースがトレース集に入り、passed になること。

**互換性チェックの結果: Phase 04 で増えた変更 (2026-12-24)**

同じ手順で判定した。対象は確認時点の最新リリース v1.0.1378 (レポートのコミット `a182399a`、採点 2026-12-24、sha256 `773a5218…a07ef`)、トレース集のコミットは `f50b34c6`。開発機は 1.0.1377 で、1 つ古い。

| 操作 | 判定 | 根拠のトレース |
| --- | --- | --- |
| `ec2:CreateSecurityGroup`、`ec2:DeleteSecurityGroup` | WILL WORK | `ec2/op-contract-create-security-group` |
| `ec2:CreateRoute` (ゲートウェイ) | WILL WORK | `ec2/route-table-routes-read-back-with-origin-and-state-beside-the-local-routes` |
| `ec2:ReplaceRoute` (ENI) | WILL WORK | `ec2/op-contract-replace-route` |
| `ec2:DeleteRoute` | WILL WORK | `ec2/op-contract-delete-route` |
| `ec2:AssociateAddress` (`AllowReassociation=True`) | WILL WORK | `ec2/op-contract-associate-address-already-associated-rejected`、`ec2/eip-reassociation-blocked-without-allow-reassociation`、`ec2/eip-reassociation-without-allow-reassociation-rejected` |
| `ec2:DisassociateAddress` | WILL WORK | `ec2/op-contract-disassociate-address`、`ec2/eip-association-to-secondary-private-ip-lands-on-that-address` |
| `ec2:StartInstances` | WILL WORK | `ec2/op-contract-start-instances` |
| `ec2:StopInstances` | WILL WORK | `ec2/op-contract-stop-instances` |
| `ec2:RebootInstances` | **WILL NOT WORK** (FAILING_TRACE) | `ec2/reboot-keeps-addresses-dns-names-interface-and-root-volume` が fail (`ec2/reboot-request-keeps-instance-identity-and-is-ignored-once-terminated` は pass) |
| `elbv2:CreateRule` (パス → 転送) | WILL WORK | `elbv2/create-rule-basic`、`elbv2/alb-listener-target-group-lifecycle` |
| `elbv2:ModifyRule` (パス → 転送) | WILL WORK | `elbv2/modify-rule-updates-actions-and-conditions` |
| `elbv2:DeleteRule` | WILL WORK | `elbv2/op-contract-delete-rule`、`elbv2/delete-rule-then-not-found` |
| `elbv2:SetRulePriorities` | WILL WORK | `elbv2/set-rule-priorities-reorders-rules` |

2026-12-25 に開発機を 1.0.1386 へ更新し、結合テスト 12 件の合格を確かめた。この版での判定のやり直しはしていない。

判定が変わる条件: `RebootInstances` は、fail のトレースが pass になること。ほかの条件やアクションを持つルールは判定していない。インスタンスの起動・停止は、結合テストには含めず、moto と実機で確かめる。

**互換性チェックの結果: Phase 07 で増えた操作 (2026-12-25)**

同じ手順で判定した。対象は確認時点の最新リリース v1.0.1388 (レポートのコミット `928670c4`、採点 2026-12-25、sha256 `a1455b84…ada09d59`)、トレース集のコミットは `f50b34c6`。開発機は 1.0.1386 で、2 つ古い。

| 操作 | 判定 | 根拠のトレース |
| --- | --- | --- |
| `ec2:DescribeInternetGateways` | WILL WORK | `ec2/op-contract-describeInternetGateways` |
| `ec2:DescribeNatGateways` | WILL WORK | `ec2/describe-nat-gateways-contract`、`ec2/create-nat-gateway` |
| `ec2:DescribeVpcEndpoints` | WILL WORK | `ec2/op-contract-describe-vpc-endpoints` |
| `ec2:DescribeTransitGateways` | WILL WORK | `ec2/transit-gateway-cidr-add-remove-and-tag-filter-reflected` |
| `ec2:DescribeLaunchTemplates` | WILL WORK | `ec2/op-contract-describe-launch-templates` |
| `ec2:DescribeLaunchTemplateVersions` (`$Default`、`$Latest`) | WILL WORK | `ec2/op-contract-describe-launch-template-versions`、`ec2/asgssh-launch-template-latest-and-default-resolve-to-different-versions` |
| `autoscaling:DescribeAutoScalingGroups` | WILL WORK | `autoscaling/create-group-describes-each-member-as-it-was-set` |
| `autoscaling:CreateOrUpdateTags` | WILL WORK | `autoscaling/op-contract-createOrUpdateTags` |
| `autoscaling:DeleteTags` (値の指定なし) | WILL WORK | `autoscaling/delete-tags-by-key-alone-removes-tag-and-wrong-value-keeps-it` |
| `acm:ListCertificates` (`keyTypes`) | WILL WORK | `acm/list-certificates-key-type-filter-excludes-others` |
| `acm:DescribeCertificate` | WILL WORK | `acm/op-contract-describeCertificate`、`acm/request-certificate-dns-validation-resource-record` |
| `acm:ListTagsForCertificate`、`acm:AddTagsToCertificate` | WILL WORK | `acm/add-tags-and-list-tags` |
| `acm:RemoveTagsFromCertificate` (値の指定なし) | **WILL NOT WORK** (UNVERIFIED) | 値を指定しないトレースなし |
| `route53:ListHostedZones`、`route53:GetHostedZone` | **WILL NOT WORK** (FAILING_TRACE) | `route53/list-hosted-zones-entry-matches-get-hosted-zone-for-public-and-private-zones` が fail |
| `route53:ListTagsForResources` | WILL WORK | `route53/tags-add-list-change-remove` |
| `route53:ListResourceRecordSets` | WILL WORK | `route53/rrset-alias-excludes-ttl-and-resource-records` |
| `route53:ChangeTagsForResource` | WILL WORK | `route53/tags-add-list-change-remove`、`route53/tags-for-resource-hosted-zone` |

判定が変わる条件: ホストゾーンは、上のトレースが pass になること。`RemoveTagsFromCertificate` は、キーだけを渡すトレースがトレース集に入り、pass になること。ホストゾーンは結合テストから外し、moto で確かめる。

新しい操作は、使う時点で同じ手順を最新リリースで行って確認する。

**テストの構成 (`tests/emulator/`)**

- `mise run test:emulator` が、テスト専用の Emulator を空きポートと一時的な `HOME` で起動し、終わったら止める。利用者が起動している Emulator と `~/.aws` には触れない。利用統計の送信は切る (`-t off`)。`aws-emulator` が無ければ、スキップせずに失敗する。
- 接続はアプリと同じ経路 (`connect()`) で行う。アカウントが `000000000000` でないか、接続先が起動した Emulator でなければ、リソースを作る前に中止する。
- 1 組のリソースを作り、`load_graph()` と IAM ロールの詳細取得の結果を確かめる。準備に使う作成系の操作は判定していない。準備が失敗しても、本ツールの不具合とは限らない。
- 変更は、ミューテータの計画をそのまま実行し、取り直した状態に変更が現れることを確かめる (`test_changes.py`)。ゲート 2 は `DryRun` を使うので通さない。ゲートから記録までの流れは moto で、`DryRun` の応答は `Stubber` で確かめる。

**使うときの決まり**

- 確かめる対象は、上の表で WILL WORK の操作だけにする。AMI (`ec2.image`) とホストゾーン (`route53.hosted-zone`) の取得は外し、moto と `Stubber` で検証する。
- Emulator の制約: アカウントは `000000000000` の 1 つ、リージョンごとの分離なし、状態はメモリ上のみ、リクエストを拒否しない (権限不足の経路は試せない)。AWS との照合は `us-west-2` だけで行われているので、テストもこのリージョンを使う。
- 手動で使うときは、先に `aws sts get-caller-identity` が `000000000000` を返すことを確認する。それ以外なら実 AWS に向いているので中止する。
- 実行ごとに生成される設定・認証情報・証明書はコミットしない。TLS 検証は無効にしない。
- 更新は `mise run emulator:update` (`scripts/update-aws-emulator.sh`) で行う。パッケージ・署名・公開鍵を取得し、鍵のフィンガープリント (`98BC F336 A3BE 53B7 34E9 67C5 2E5B F49B D940 F624`) と署名を検証してから、`sudo apt-get install` する。`-- --check` を付けると検証だけを行う。起動中の Emulator があると止まる (更新で状態が消えるため)。

### 3.7 配布

- 利用者は `uv tool install git+https://github.com/yokarikeri/aws-ops-pane` で導入する (clone した場所を指定してもよい)。Python 3.14 が要る。AWS CLI と Git は別に入れてもらい、`aws-ops-pane doctor` で確かめる。
- バージョンは `pyproject.toml` の `version` を正とし、セマンティックバージョニングに従う。1.0.0 までは、変更ドキュメントと記録の形式を変えるときにマイナーを上げる。
- GitHub で公開する。ライセンスは Apache License 2.0 (`LICENSE` と、`pyproject.toml` の `license`)。PyPI には公開しない。
- 公開前に、コミット履歴も含めて、認証情報と実在の ID・名前が無いことを `gitleaks` と目視で確かめた (2026-12-25)。

### 3.8 手動確認

フェーズの完了時に、利用者が実アカウントで確認する。手順はそのフェーズの `plan.md` に書く。Phase 01 - 02 は読み取りだけ。Phase 03 以降の変更の確認は、検証用のアカウントか、消してよいリソースで行う。

## 4. テスト観点

この仕様そのものの確認:

| 対象 | 方法 |
| --- | --- |
| DEV-01 - 04 | 新しい作業ディレクトリで `mise install`、`mise run setup`、`mise run check` が通ること |
| DEV-05 | 認証関連の環境変数と `~/.aws` が無い状態で `mise run test` が通ること |
| DEV-06 | 禁止された import を一時的に加えると `test_architecture.py` が失敗すること |

## 5. 決定事項と保留

- 未決: カバレッジの計測と目標値。実装が進んだ時点で、必要そうなら `pytest-cov` などを入れる。
- 決定: コミット前フックで `mise run check` を実行する (DEV-09)。
- 決定: 公開に合わせて、push 前の機密情報の検査と CI を入れる (DEV-10、DEV-11。2026-12-25)。
