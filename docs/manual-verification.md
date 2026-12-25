# 手動確認用の環境

実アカウントでの手動確認 (各フェーズの `plan.md` にある「手動確認の手順」) に使う、検証用のメンバーアカウントとリソースを用意する手順。作成も片付けも `scripts/verify-env/` のスクリプトで行う。

| 項目 | 内容 |
| --- | --- |
| 作るもの | メンバーアカウント 1 つ、VPC 2、サブネット 7、ルートテーブル 2、インターネットゲートウェイ 1。任意で、権限を絞った IAM ロール 1 |
| 費用 | §4 と §5 で作るリソースにはかからない。§2.1 のランディングゾーンは AWS Config などの費用がかかり続ける |
| 所要時間 | アカウント作成に数分、リソース作成に 1 分ほど |
| 片付け | `down.sh` でリソースをすべて削除する。アカウントは残る |

EC2 やロードバランサーは費用がかかるため、この表には含めていない。別のスクリプト (`compute-up.sh` / `compute-down.sh`) で作り、確認が済んだらすぐ消す。

## 1. 前提

- AWS CLI v2 が使えること (`mise install` で入る)。
- AWS Organizations の**管理アカウント**に、管理者権限で入れるプロファイルがあること。以下では `<管理プロファイル>` と書く。
- そのプロファイルでログイン済みであること (`aws sso login --profile <管理プロファイル>`)。

すでに検証に使えるメンバーアカウントがあるなら、§2 を飛ばして §3 から始めてよい。

## 2. メンバーアカウントを作る

2 つの方法がある。通常は §2.1 を使う。§2.2 は、Control Tower を使わずにアカウントを 1 つだけ作りたい場合の簡易な方法。

### 2.1 `aws-ops-pane org` で組織ごと用意する

OU、ログ用・監査用・検証用のアカウント、Control Tower のランディングゾーン、SCP、Identity Center の割り当てを、1 つの定義から作る。仕様は [specs/10-organization.md](specs/10-organization.md)。

```sh
# 定義のひな形を ~/.config/aws-ops-pane/org.yaml に書き出し、内容を確かめて編集する
# (メールアドレス、リージョン、グループの members に自分の Identity Center ユーザー名)
mise run run -- org init --management-account-id <管理アカウント ID> --email <you@example.com>

mise run run -- org status --profile <管理プロファイル>   # 現状 (読み取りのみ)
mise run run -- org plan   --profile <管理プロファイル>   # 差分 (読み取りのみ)
mise run run -- org apply  --profile <管理プロファイル>   # 管理アカウント ID の入力で適用
mise run run -- org profiles --profile <管理プロファイル> --sso-session <SSO セッション名>
```

- 費用: AWS Config の記録と S3 の保管に費用がかかり続ける。アカウント数と統制リージョン数に応じて増える。
- 所要時間: ランディングゾーンの作成に 30 - 60 分ほど。途中で失敗しても、原因を直して `org apply` をもう一度実行すれば、残りから続く。
- 段階を分けたいときは `--stage` を使う (例: `--stage organization --stage ou --stage account`)。
- 作成中、監査用アカウントのアドレスに SNS の購読確認メールが届く。通知が要る場合だけ承認する。
- Identity Center の MFA は API で設定できない。コンソールの「設定」>「認証」で確かめる。

最後のコマンドが罫線の間に出力したプロファイルを `~/.aws/config` に足し (設定済みのものは出力されない)、検証用アカウントのもの (`aop-verify-aop-admin`) を、以降の `aop-verify` の代わりに使う。§3 は飛ばしてよい。

### 2.2 スクリプトでアカウントを 1 つだけ作る

未使用のメールアドレスが 1 つ要る。メールサービスが対応していれば、`you+aop-verify@example.com` のような別名でよい。

```sh
AWS_PROFILE=<管理プロファイル> \
ACCOUNT_EMAIL=<未使用のメールアドレス> \
scripts/verify-env/create-member-account.sh
```

スクリプトがすること:

1. 認証情報が管理アカウントのものであることを確かめる (違えば止まる)。
2. 同じ名前 (既定は `aop-verify`。`ACCOUNT_NAME` で変えられる) の有効なアカウントがあれば、作らずにその ID を表示する。
3. 確認を求めたうえで `organizations:CreateAccount` を呼び、完了を待つ。新しいアカウントには、管理アカウントから引き受けられるロール `OrganizationAccountAccessRole` ができる。
4. アカウント ID と、`~/.aws/config` に足すプロファイルの例を表示する。

注意:

- **AWS Control Tower を使っている場合**、この方法で作ったアカウントは Control Tower に登録されない。統制の対象にしたいなら、Account Factory から作ること。スクリプトはランディングゾーンを検出すると、その旨を表示する。
- アカウントは簡単には消せない。閉じる操作をしても、完了まで 90 日かかる (§10)。

## 3. プロファイルを足す

スクリプトが表示した内容を `~/.aws/config` に足す。

```ini
[profile aop-verify]
role_arn = arn:aws:iam::<メンバーアカウント ID>:role/OrganizationAccountAccessRole
source_profile = <管理プロファイル>
region = ap-northeast-1
```

確認する。`Account` がメンバーアカウントの ID になっていればよい。

```sh
aws sts get-caller-identity --profile aop-verify
```

以降のコマンドのために、次を設定しておく。`EXPECTED_ACCOUNT_ID` は安全装置で、認証情報のアカウントがこれと違うとスクリプトは何もせずに止まる。

```sh
export AWS_PROFILE=aop-verify
export EXPECTED_ACCOUNT_ID=<メンバーアカウント ID>
```

この形のプロファイルは、本ツールでは「`source_profile` をたどった先が SSO」として扱われる。セッションが切れていれば、`aws sso login --profile aop-verify` の実行を尋ねられる。

<details>
<summary>IAM Identity Center から直接入れるようにする場合 (任意)</summary>

ロールの引き受けではなく、Identity Center の割り当てで入りたい場合は、管理アカウントで次を行う。Identity Center のあるリージョンを指定すること。

```sh
export AWS_PROFILE=<管理プロファイル>
INSTANCE_ARN=$(aws sso-admin list-instances --query 'Instances[0].InstanceArn' --output text)
STORE_ID=$(aws sso-admin list-instances --query 'Instances[0].IdentityStoreId' --output text)

aws sso-admin list-permission-sets --instance-arn "$INSTANCE_ARN"      # 使う許可セットの ARN を選ぶ
aws identitystore list-users --identity-store-id "$STORE_ID" \
  --query 'Users[].[UserName,UserId]' --output text                   # 自分のユーザー ID を調べる

aws sso-admin create-account-assignment \
  --instance-arn "$INSTANCE_ARN" \
  --target-type AWS_ACCOUNT --target-id <メンバーアカウント ID> \
  --permission-set-arn <許可セットの ARN> \
  --principal-type USER --principal-id <ユーザー ID>
```

その後、`aws configure sso` でそのアカウントとロールのプロファイルを作る。

</details>

## 4. 検証用リソースを作る

```sh
scripts/verify-env/network-up.sh
```

作成するもの (すべてタグ `aws-ops-pane:verify=network` を持つ):

| 種別 | Name | 内容 | 確かめたいこと |
| --- | --- | --- | --- |
| VPC | `aop-verify-main` | `10.80.0.0/16`、追加の CIDR `10.81.0.0/16` | 詳細の「Additional CIDRs」 |
| VPC | `aop-verify-isolated` | `10.90.0.0/16`。インターネットゲートウェイなし | 複数 VPC での絞り込みと関連 |
| サブネット | `aop-verify-public-a`、`aop-verify-public-c` | main の 2 つの AZ | 明示的に関連付けたルートテーブルが出ること |
| サブネット | `aop-verify-private-a` | main | 同上 (別のルートテーブル) |
| サブネット | `aop-verify-private-c-with-a-deliberately-long-name-to-check-truncation` | main | 長い名前の省略表示 |
| サブネット | `aop-verify-検証用の日本語名サブネット` | main | 全角文字の幅、日本語での検索 |
| サブネット | (Name タグなし) | main | Name が `-` になり、他から参照されるときは ID で出ること |
| サブネット | `aop-verify-isolated-a` | isolated | — |
| インターネットゲートウェイ | `aop-verify-igw` | main にアタッチ | ルートのターゲットとして ID が出ること |
| ルートテーブル | `aop-verify-public-rt` | `0.0.0.0/0` → インターネットゲートウェイ。public の 2 サブネットに関連付け | ルートの一覧、サブネット数 2 |
| ルートテーブル | `aop-verify-private-rt` | private-a に関連付け | サブネット数 1 |
| ルートテーブル | (各 VPC のメイン。Name なし) | 関連付けの無いサブネットに効く | サブネット数が main で 3、isolated で 1 |

すでに検証用の VPC がある場合、スクリプトは作らずに止まる。作り直すときは先に `down.sh` を実行する。

リージョンにデフォルト VPC があれば、その VPC・サブネット・ルートテーブルも一覧に出る (Name は `-`)。

## 5. 権限を絞ったロールを作る (任意)

「一部の種別を読む権限が無い」状況を確かめるためのロール。VPC とサブネットは読めるが、ルートテーブルは読めない。

```sh
scripts/verify-env/limited-role-up.sh
```

表示された内容を `~/.aws/config` に足す。

```ini
[profile aop-verify-limited]
role_arn = arn:aws:iam::<メンバーアカウント ID>:role/aop-verify-limited
source_profile = <管理プロファイル>
region = ap-northeast-1
```

このロールは管理アカウントを信頼するので、管理プロファイルから直接引き受けられる。作成直後は、引き受けられるようになるまで数秒かかることがある。

## 6. 手動確認をする

Phase 01 の手順 ([tasks/phase-01/plan.md](../tasks/phase-01/plan.md)) の 3 以降を、この環境で行う。期待する結果は次のとおり。

```sh
mise run run -- --profile aop-verify
```

| 手順 | 操作 | 期待する結果 |
| --- | --- | --- |
| 2 | 上部の表示を見る | リージョン、メンバーアカウントの名前と ID、身元 (許可セットかロール)、タイムゾーンが出ている |
| 3 | VPC、サブネット、ルートテーブルを順に開く | 件数と内容が §4 の表、および `aws ec2 describe-vpcs` などの結果と合う |
| 3 | `aop-verify-main` で `Enter` | 詳細の Additional CIDRs に `10.81.0.0/16` |
| 4 | サブネットで `/` の後に `private` | 2 行に絞られる。`aop public` なら 2 行、`日本語` なら 1 行 |
| 5 | 日本語名のサブネットで `r` → Route table | メインルートテーブル (Name `-`、Main `yes`、Subnets `3`) へ移る。`Esc` で元の行に戻る |
| 5 | `aop-verify-public-a` で `r` → Route table → `Enter` | `aop-verify-public-rt` の詳細に `0.0.0.0/0 -> igw-… (active)` |
| 5 | VPC `aop-verify-main` で `r` | Subnets (6) と Route tables (3) が選べる |
| 6 | `p` で別のリージョンに切り替える | 表示が入れ替わり、パンくずと絞り込みが初期化される |
| 7 | `mise run run -- --profile aop-verify-limited` (§5 を行った場合) | サイドバーの Route Tables に `⚠`。開くと `Access denied: ec2:DescribeRouteTables`。Phase 02 で足した種別 (Security Groups など) も、このロールでは同じく `⚠` になる。VPC とサブネットは表示され、サブネットの Route Table 列は `-` |
| 8 | 端末を 80 桁ほどに狭める | 表が崩れない。長い名前は `…` で省略され、CIDR は全文が出る。収まらない列は隠れ、件数の横に `hidden columns: 2` のように出る |

結果と気づきは [tasks/phase-01/lessons.md](../tasks/phase-01/lessons.md) に書く。

## 7. EC2 とロードバランサーを確認する (課金あり)

**作っている間は 1 時間あたり 0.07 ドルほどかかる。確認が済んだらすぐ消すこと。** §4 のネットワークが必要。

```sh
scripts/verify-env/compute-up.sh     # 作成 (数分)
scripts/verify-env/compute-down.sh   # 削除 (数分)
```

すべてタグ `aws-ops-pane:verify=compute` を持つ。途中で失敗した場合も `compute-down.sh` で消せる。

| 種別 | 内容 | 確かめたいこと |
| --- | --- | --- |
| インスタンス | `aop-verify-web-01`、`aop-verify-ウェブ-02` (t4g.nano) | サブネット、セキュリティグループ、ENI、ボリューム、AMI、インスタンスプロファイル、Elastic IP へたどれる |
| EBS、EIP、ENI | アタッチ済みと未アタッチのボリューム、Elastic IP、未使用の ENI | アタッチ先。未使用のものは `-` |
| AMI | `web-01` から作成したもの | 自己所有と、Amazon が所有する使用中の AMI だけが出る |
| セキュリティグループ | ALB 用と Web 用 | ポート範囲、ICMP、グループの参照、説明 |
| IAM | パス付きのロールとインスタンスプロファイル | 管理ポリシーとインラインポリシーが詳細に出る |
| ALB | HTTP:80 に既定ルールとルール 3 つ (重み付き転送、リダイレクト、固定応答) | ALB Routing で経路と健全性が 1 行で分かる |
| NLB | ALB をターゲットにする TCP:80 | ルールは出ない。ターゲットから ALB へたどれる |

## 8. 変更を確認する (課金なし)

Phase 03 の手順 ([tasks/phase-03/plan.md](../tasks/phase-03/plan.md)) を、課金のかからないリソースで行う。§4 のネットワークが必要。インスタンスのタグの代わりに VPC のタグを使う (同じ処理を通る)。

```sh
export AWS_PROFILE=aop-verify AWS_REGION=ap-northeast-1
aws sts get-caller-identity --query Account   # メンバーアカウントであること
vpc=$(aws ec2 describe-vpcs --filters Name=tag:Name,Values=aop-verify-main --query 'Vpcs[0].VpcId' --output text)
aws ec2 create-security-group --group-name aop-verify-edit --description 'For editing' --vpc-id "$vpc"
aws elbv2 create-target-group --name aop-verify-edit --protocol HTTP --port 80 --target-type ip --vpc-id "$vpc"
```

記録先は `--audit-dir /tmp/aop-audit` のように、普段と分けるとよい。

| 手順 | 操作 | 期待する結果 |
| --- | --- | --- |
| 1 | VPC `aop-verify-isolated` で `e`。`tags` に 1 つ足し、`a` → `y` | `DRY-RUN OK` が出て、適用後に一覧へ反映される |
| 2 | 記録先で `git log --stat`、`git show` | `pre` と `apply` の 2 コミット。`apply` の `state/` の差分はタグだけ |
| 3 | セキュリティグループ `aop-verify-edit` の `ingress` に、`{protocol: tcp, ports: 443, source: 10.80.0.0/16}` にあたるルールを足す。もう一度開いて消す | プレビューの差分と結果が一致する |
| 4 | 3 の編集中に、マネジメントコンソールで同じグループにルールを足してから保存する | 適用されず、状態が変わったと出る |
| 5 | `ports: abc` と書いて保存する | 行と理由が出る。再編集すると、冒頭にエラーのコメントがあり、編集内容は残っている |
| 6 | ターゲットグループ `aop-verify-edit` の `targets` に `id: 10.80.0.10` を足し、次に消す | `POLICY OK` か `PARAMS OK` と出て、登録・解除される |
| 7 | 設定の `profile_rules` で `protected = true` にして 1 を行う | ID を入力するまで適用できない |
| 8 | `--read-only` で起動して `e` | 編集できず、理由が出る |
| 9 | `VISUAL="code --wait"` で 1 を行う (`$VISUAL` は `$EDITOR` より優先される) | VS Code でタブを閉じるまで待ち、閉じると検証へ進む |

終わったら、足したタグを消し、次を実行する。

```sh
aws elbv2 delete-target-group --target-group-arn "$(aws elbv2 describe-target-groups --names aop-verify-edit --query 'TargetGroups[0].TargetGroupArn' --output text)"
aws ec2 delete-security-group --group-id "$(aws ec2 describe-security-groups --filters Name=group-name,Values=aop-verify-edit --query 'SecurityGroups[0].GroupId' --output text)"
```

## 9. 作成・削除・再利用を確認する (手順 4 から 6 は課金あり)

Phase 04 の手順 ([tasks/phase-04/plan.md](../tasks/phase-04/plan.md))。手順 1 から 3 と 7 から 9 は §4 のネットワークだけでよい。手順 4 から 6 では、先に §7 の `compute-up.sh` を実行し、終わったらすぐ `compute-down.sh` で消す。

```sh
export AWS_PROFILE=aop-verify AWS_REGION=ap-northeast-1
mise run run -- --profile aop-verify --audit-dir /tmp/aop-audit4
```

| 手順 | 操作 | 期待する結果 |
| --- | --- | --- |
| 1 | セキュリティグループの一覧で `n`。`group_name: aop-verify-new`、`description`、`vpc_id` (`aop-verify-main`)、`ingress` に 1 ルール、`tags` に 1 つを書いて適用する | 後の操作は `SKIPPED` と出る。適用後、一覧に現れる |
| 2 | 1 のグループで `e`。ルールをもう 1 つ足して適用する | 差分どおりに変わる |
| 3 | ルートテーブル `aop-verify-private-rt` で `e`。`192.0.2.0/24` をインターネットゲートウェイへ向けるルートを足し、次に消す | `local` のルートはコメントで出て、編集の対象にならない |
| 4 | リスナールールの一覧で、`aop-verify` の ALB のルールを選んで `n`。条件を書いて作成し、`e` で条件と優先度を変え、`d` で消す | 削除では、最後に入力を求められる |
| 5 | インスタンス `aop-verify-web-01` で `a`。停止し、`Ctrl+R` で停止を待ってから起動する | 停止の前に、必要なら警告が出る。エディタは開かない |
| 6 | 使っている Elastic IP で `e`。`associated_with` を `""` にして解除し、元の ENI に戻す | 解除と関連付けが 1 操作ずつで済む |
| 7 | `H` で履歴を開き、`Enter` で 1 件ずつ見る | 新しい順に並び、前後の差分が見える |
| 8 | 履歴で 2 の記録を選び `u`。まず同じグループ、次に別のグループを選ぶ | 同じグループでは「変更なし」。別のグループでは、2 で足したルールだけが計画になり、既存のルールの説明やタグは変わらない |
| 9 | 下のコマンドを実行する | `plan` は表示だけ。`apply` は確認の後に適用する。2 度目は「変更なし」になる |
| 10 | 1 のグループで `d` | ID を入力するまで消えない。履歴に削除が残る |

```sh
f=$(ls -d /tmp/aop-audit4/changes/*/*/* | tail -1)/request.yaml   # 直前の変更
mise run run -- --audit-dir /tmp/aop-audit4 plan  -f "$f" --profile aop-verify
mise run run -- --audit-dir /tmp/aop-audit4 apply -f "$f" --profile aop-verify
```

最後に、別のディレクトリで導入できることを確かめる。

```sh
cd /tmp && uv tool install ~/projects/aws-ops-pane && aws-ops-pane --version && uv tool uninstall aws-ops-pane
```

## 10. 片付ける

§7 から §9 のリソースがあれば、先に消す (残っていると VPC を削除できない)。

```sh
scripts/verify-env/down.sh
```

タグ `aws-ops-pane:verify=network` の付いた VPC と、その中のサブネット・ルートテーブル・インターネットゲートウェイを削除する。§5 のロールがあれば、それも削除する。タグの無い VPC (デフォルト VPC など) には触れない。

メンバーアカウントは残る。費用はかからないので、以降のフェーズの確認にも使い回すとよい。閉じる場合は管理アカウントで次を実行する。

```sh
aws organizations close-account --account-id <メンバーアカウント ID> --profile <管理プロファイル>
```

- 閉じたアカウントは 90 日間「停止」の状態で残り、その後に完全に削除される。
- 一定期間に閉じられるアカウント数には上限がある。作っては閉じる使い方はしないこと。
- 使ったメールアドレスは、完全に削除されるまで別のアカウントに使えない。

`~/.aws/config` に足したプロファイルも、不要なら消す。

## 11. スクリプトについて

| スクリプト | 実行するアカウント | 内容 |
| --- | --- | --- |
| `create-member-account.sh` | 管理アカウント | メンバーアカウントの作成 |
| `network-up.sh` | メンバーアカウント | 検証用のネットワークの作成 |
| `limited-role-up.sh` | メンバーアカウント | 権限を絞ったロールの作成 |
| `down.sh` | メンバーアカウント | 上の 2 つで作ったものの削除 |
| `compute-up.sh` | メンバーアカウント | EC2 とロードバランサーの作成 (**課金あり**) |
| `compute-down.sh` | メンバーアカウント | `compute-up.sh` で作ったものの削除 |

安全のための仕組み:

- メンバーアカウント向けのスクリプトは、`EXPECTED_ACCOUNT_ID` と認証情報のアカウントが一致しないと動かない。
- 変更の前に内容を表示して確認を求める (`ASSUME_YES=1` で省略できる)。
- `down.sh` の削除の対象は、検証用のタグが付いた VPC の中だけ。`compute-down.sh` の対象は、`compute` のタグが付いたリソースと、名前の決まった IAM ロールだけ。

確認の状況 (2026-12-23 更新):

- `network-up.sh`、`limited-role-up.sh`、`down.sh` は AWS Emulator 1.0.487 に対して実行し、作成・二重実行の拒否・アカウント不一致での停止・削除後に何も残らないことを確かめた。作成したリソースを本ツールで表示できることも確かめた。
- `create-member-account.sh` は構文の確認だけで、どこに対しても実行していない。
- `network-up.sh` と `limited-role-up.sh` は、利用者が実 AWS で実行して成功した。`down.sh` は実 AWS では未実行。最初の実行では、表示される内容を確かめながら進めること。
- `compute-up.sh` と `compute-down.sh` は、検証用のメンバーアカウントで実行して成功した (2026-12-24)。作成に失敗した途中の状態からの削除と、削除後に何も残らないことも確かめた。AWS Emulator では実行していない。
