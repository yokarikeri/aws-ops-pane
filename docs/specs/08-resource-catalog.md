# 08. リソースカタログ (`CAT`)

## 1. 目的

対応するリソース種別ごとに、取得に使う API、ID、一覧の列、リレーション、変更の可否を一か所に定める。アダプタを書くときの仕様であり、対応範囲の一覧でもある。

EC2 の応答の多くには ARN が無いため、`arn:<パーティション>:ec2:<リージョン>:<所有者>:<種類>/<ID>` の形で組み立てる。パーティションは呼び出し元の ARN から、所有者は応答の `OwnerId` (無ければ現在のアカウント) から得る。AMI の ARN は所有者の欄が空になる。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| CAT-01 | ネットワーク 3 種別を閲覧できる | VPC、サブネット、ルートテーブルが §3 のとおり取得・表示され、リレーションをたどれる | 01 |
| CAT-02 | ロードバランサー周辺 5 種別を閲覧できる | ロードバランサー、リスナー、リスナールール、ターゲットグループ、セキュリティグループ | 02 |
| CAT-03 | コンピュート周辺 7 種別を閲覧できる | インスタンス、ENI、EIP、AMI、EBS ボリューム、インスタンスプロファイル、IAM ロール | 02 |
| CAT-04 | ALB のルーティングを 1 つの表で見られる | 複合ビューで、ロードバランサーからターゲットの健全性までが 1 行で分かる | 02 |
| CAT-05 | 変更の可否が §4 の表のとおりである | 表で「対応」とした操作が、その種別のミューテータで実行できる | 03, 04, 07 |
| CAT-06 | ルートの行き先 4 種別を閲覧できる | インターネットゲートウェイ、NAT ゲートウェイ、VPC エンドポイント、Transit Gateway。ルートテーブルから行き先へ、行き先からルートテーブルへたどれる | 07 |
| CAT-07 | Auto Scaling、証明書、DNS の 4 種別を閲覧できる | Auto Scaling グループ、起動テンプレート、ACM 証明書、Route 53 ホストゾーン。起動テンプレートのユーザーデータは、どこにも表示・記録しない | 07 |

## 3. 種別ごとの定義

列の **太字** は既定で表示する列。リレーションは順方向だけを書く (逆方向は自動で引ける)。

### 3.1 ネットワーク

#### `ec2.vpc` — VPC

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeVpcs` |
| ID / 名前 | `VpcId` / Name タグ |
| 列 | **Name**、**VPC ID**、**CIDR** (`CidrBlock`)、**State**、**Default** (`IsDefault`)、追加の CIDR、DHCP オプション、Owner、Tags |
| リレーション | なし (サブネットなどから参照される側) |

#### `ec2.subnet` — サブネット

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeSubnets` |
| ID / 名前 | `SubnetId` / Name タグ |
| 列 | **Name**、**Subnet ID**、**VPC**、**CIDR**、**AZ**、**空き IP 数** (`AvailableIpAddressCount`)、**ルートテーブル**、パブリック IP の自動割り当て (`MapPublicIpOnLaunch`)、AZ ID、State、Tags |
| リレーション | `vpc` → `ec2.vpc` (`VpcId`)。`route_table` → `ec2.route-table` (関数: 明示的な関連付けがあればそれ、無ければ VPC のメインルートテーブル。つまり「実際に効いているルートテーブル」) |

#### `ec2.route-table` — ルートテーブル

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeRouteTables` |
| ID / 名前 | `RouteTableId` / Name タグ |
| 列 | **Name**、**Route Table ID**、**VPC**、**Main** (メインかどうか)、**サブネット数** (このテーブルが効いているサブネットの数)、**ルート数**、ルート (`宛先 -> ターゲット (状態)` の一覧。詳細で 1 行ずつ表示)、Owner、Tags |
| リレーション | `vpc` → `ec2.vpc`。`route_instances` → `ec2.instance` (`Routes[].InstanceId`)。`route_enis` → `ec2.network-interface` (`Routes[].NetworkInterfaceId`)。`route_internet_gateways`、`route_nat_gateways`、`vpc_endpoints`、`route_transit_gateways` → それぞれの種別 (`GatewayId` は ID の接頭辞で見分ける)。サブネットとの関係は、サブネット側の `route_table` の逆方向 (`subnets`) として引く。明示的な関連付けだけでなく、メインルートテーブルが効いているサブネットも含む |
| 備考 | 列のルートは ID で表示する。VPC ピアリングなど未対応の種別を指すターゲットは、リレーションに出さない |

#### `ec2.internet-gateway` — インターネットゲートウェイ

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeInternetGateways` |
| ID / 名前 | `InternetGatewayId` / Name タグ |
| 列 | **Name**、**Internet Gateway ID**、**VPC**、**State** (アタッチの状態。無ければ `-`)、Owner、Tags |
| リレーション | `vpc` (`Attachments[].VpcId`) |

#### `ec2.nat-gateway` — NAT ゲートウェイ

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeNatGateways` (フィルタの引数名は `Filter`) |
| ID / 名前 | `NatGatewayId` / Name タグ |
| 列 | **Name**、**NAT Gateway ID**、**State**、**接続タイプ** (`ConnectivityType`)、**Public IP**、**VPC**、**サブネット**、Private IP、可用性モード (`AvailabilityMode`)、失敗の理由 (`FailureMessage`)、作成日時、Tags |
| リレーション | `vpc`、`subnet` (リージョナル NAT ゲートウェイには無い)、`elastic_ips` (`NatGatewayAddresses[].AllocationId`)、`network_interfaces` (`NatGatewayAddresses[].NetworkInterfaceId`) |
| 備考 | 削除済みのものも API が返す間 (約 1 時間) は表示する。ARN の種類は `natgateway` |

#### `ec2.vpc-endpoint` — VPC エンドポイント

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeVpcEndpoints` |
| ID / 名前 | `VpcEndpointId` / Name タグ |
| 列 | **Name**、**Endpoint ID**、**サービス** (`ServiceName`)、**種類** (`VpcEndpointType`)、**State**、**VPC**、サブネット、セキュリティグループ、プライベート DNS が有効か、DNS 名、作成日時、Owner、Tags |
| 詳細 | エンドポイントポリシー (JSON) |
| リレーション | `vpc`、`subnets` (`SubnetIds[]`)、`security_groups` (`Groups[].GroupId`)、`network_interfaces` (`NetworkInterfaceIds[]`)、`route_tables` (`RouteTableIds[]`。ゲートウェイ型) |

#### `ec2.transit-gateway` — Transit Gateway

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeTransitGateways` (共有されたものを含む) |
| ID / 名前 | `TransitGatewayId` / Name タグ |
| 列 | **Name**、**Transit Gateway ID**、**State**、**Description**、**Owner**、ASN (`Options.AmazonSideAsn`)、CIDR、作成日時、Tags |
| リレーション | なし (ルートテーブルから参照される側) |

### 3.2 ロードバランサー

ロードバランサーなどの単位で API を繰り返し呼ぶ種別では、一覧を得てから呼ぶまでの間に対象が消えていれば、その対象だけを飛ばす。

条件の要約は `path-pattern: /api/*, /v2/* AND host-header: example.com`、アクションの要約は `forward: web (90), canary (10)`、`redirect: HTTPS://#{host}:443/#{path}?#{query} (HTTP_301)`、`fixed-response: 404` の形にする。複数のアクションは実行順に ` > ` でつなぐ。

#### `elbv2.load-balancer` — ロードバランサー

| 項目 | 内容 |
| --- | --- |
| 取得 | `elasticloadbalancing:DescribeLoadBalancers`、タグは `DescribeTags` (1 回に 20 ARN まで) |
| ID / 名前 | `LoadBalancerArn` / `LoadBalancerName` |
| 列 | **Name**、**Type** (application / network / gateway)、**Scheme**、**State**、**DNS 名**、**VPC**、AZ、セキュリティグループ、IP アドレスタイプ、作成日時、ARN、Tags |
| リレーション | `vpc`。`subnets` (`AvailabilityZones[].SubnetId`)。`security_groups` (`SecurityGroups[]`) |

#### `elbv2.listener` — リスナー

| 項目 | 内容 |
| --- | --- |
| 取得 | ロードバランサーごとに `DescribeListeners`。タグは `DescribeTags` |
| 依存 | `elbv2.load-balancer` |
| ID / 名前 | `ListenerArn` / `<プロトコル>:<ポート>` |
| 列 | **ロードバランサー**、**Protocol**、**Port**、**既定アクション** (要約)、SSL ポリシー、証明書 (ドメイン名。IAM のサーバー証明書など、一覧に無いものは ARN)、ARN、Tags |
| リレーション | `load_balancer` (`LoadBalancerArn`)。`target_groups` (既定アクションの転送先)。`certificates` → `acm.certificate` (`Certificates[].CertificateArn`。`DescribeListeners` が返す既定の証明書だけ) |

#### `elbv2.listener-rule` — リスナールール

| 項目 | 内容 |
| --- | --- |
| 取得 | ALB のリスナーごとに `DescribeRules` (NLB と GWLB にルールの概念は無い)。リスナーの ARN を `ListenerArn` として `raw` に付与する。タグは `DescribeTags` |
| 依存 | `elbv2.listener` |
| ID / 名前 | `RuleArn` / `<優先度>` |
| 列 | **ロードバランサー**、**リスナー**、**優先度**、**条件** (要約)、**アクション** (要約)、既定ルールかどうか、ARN、Tags |
| リレーション | `listener` (取得時に付与したリスナー ARN)。`target_groups` (アクションの転送先) |

#### `elbv2.target-group` — ターゲットグループ

| 項目 | 内容 |
| --- | --- |
| 取得 | `DescribeTargetGroups`。ターゲットの健全性はグループごとに `DescribeTargetHealth` |
| ID / 名前 | `TargetGroupArn` / `TargetGroupName` |
| 列 | **Name**、**Protocol**、**Port**、**ターゲットタイプ**、**健全 / 全体**、**VPC**、ヘルスチェック (要約)、ロードバランサー、ARN、Tags |
| 詳細 | ターゲットの表 (ID、ポート、AZ、健全性、理由) |
| リレーション | `vpc`。`load_balancers` (`LoadBalancerArns[]`)。`target_instances` → `ec2.instance` (ターゲットタイプが instance のとき)。`target_enis` → `ec2.network-interface` (関数: ターゲットタイプが ip のとき、同じ VPC でプライベート IP が一致する ENI)。`target_load_balancers` → `elbv2.load-balancer` (ターゲットタイプが alb のとき) |
| 備考 | 健全性の応答は `TargetHealthDescriptions` として `raw` に付与する。健全性は変化しやすいため、正規化 JSON から除く。登録ターゲットの一覧は含め、解除中のものは除く (§4.1) |

#### `ec2.security-group` — セキュリティグループ

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeSecurityGroups` |
| ID / 名前 | `GroupId` / Name タグ、無ければ `GroupName` |
| 列 | **Name**、**Group ID**、**Group Name**、**VPC**、**インバウンド数**、**アウトバウンド数**、**Description**、利用している ENI の数、Owner、Tags |
| 詳細 | インバウンドとアウトバウンドのルールの表 (プロトコル、ポート、送信元 / 送信先、説明)。送信元 1 つを 1 行とし、一覧の件数もこの行数。グループの参照は `名前 (ID)`。別アカウントのグループは `アカウント ID/グループ ID` |
| リレーション | `vpc`。`referenced_groups` → `ec2.security-group` (ルールが参照するグループ。自分自身への参照は除く。ルールの表には出る) |
| 備考 | サイドバーでは Network に置く。「利用している ENI の数」は、ENI を取得できていなければ `-` |

#### `acm.certificate` — ACM 証明書

| 項目 | 内容 |
| --- | --- |
| 取得 | `acm:ListCertificates`。既定では RSA 1024 / 2048 の証明書しか返らないため、`Includes.keyTypes` にすべての鍵の種類を渡す |
| ID / 名前 | `CertificateArn` / `DomainName` |
| 列 | **ドメイン名** (Name)、**Status**、**種類** (`Type`)、**使用中** (`InUse`)、**有効期限** (`NotAfter`)、**鍵アルゴリズム**、別名 (SAN)、更新の対象か、作成日時、ARN |
| 遅延取得 | 詳細を開いたとき: `acm:DescribeCertificate`、`acm:ListTagsForCertificate` |
| 詳細 | すべての別名 (一覧の応答は 100 件まで)、発行者、使用しているリソースの ARN、失敗の理由、タグ、検証の表 (ドメイン、方法、状態、DNS レコード) |
| リレーション | なし (リスナーから参照される側) |
| 備考 | サイドバーでは Load Balancing に置く。タグは 1 件ごとの API 呼び出しが要るため、一覧には出さない (IAM ロールと同じ) |

### 3.3 コンピュート

サイドバーでは、ENI と Elastic IP を Network に、残りと Auto Scaling を Compute に、インスタンスプロファイルと IAM ロールを IAM に置く。

#### `ec2.instance` — EC2 インスタンス

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeInstances` |
| ID / 名前 | `InstanceId` / Name タグ |
| 列 | **Name**、**Instance ID**、**State**、**Type**、**AZ**、**Private IP**、**Public IP**、VPC、サブネット、セキュリティグループ、インスタンスプロファイル、AMI、キーペア、起動日時、プラットフォーム、アーキテクチャ、Tags |
| リレーション | `vpc`、`subnet`、`security_groups` (`SecurityGroups[].GroupId`)、`network_interfaces` (`NetworkInterfaces[].NetworkInterfaceId`)、`volumes` (`BlockDeviceMappings[].Ebs.VolumeId`)、`image` (`ImageId`)、`instance_profile` → `iam.instance-profile` (ARN の末尾の名前で対応づけ) |
| 備考 | 終了済み (terminated) のインスタンスも API が返す間は表示する |

#### `ec2.network-interface` — ENI

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeNetworkInterfaces` |
| ID / 名前 | `NetworkInterfaceId` / Name タグ、無ければ `Description` |
| 列 | **Name**、**ENI ID**、**Status**、**種類** (`InterfaceType`)、**Private IP**、**Public IP**、**アタッチ先**、サブネット、セキュリティグループ、Description、リクエスタ管理かどうか、Tags |
| 備考 | アタッチ先は、インスタンスならその名前、AWS のサービスが使う ENI なら所有者 (`amazon-elb` など) |
| リレーション | `vpc`、`subnet`、`security_groups` (`Groups[].GroupId`)、`instance` (`Attachment.InstanceId`) |

#### `ec2.elastic-ip` — Elastic IP

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeAddresses` (ページングの無い API) |
| ID / 名前 | `AllocationId` / Name タグ、無ければ `PublicIp` |
| 列 | **Name**、**Public IP**、**Allocation ID**、**インスタンス**、**ENI**、**Private IP**、Association ID、ネットワークボーダーグループ、Tags |
| リレーション | `instance` (`InstanceId`)、`network_interface` (`NetworkInterfaceId`) |

#### `ec2.image` — AMI

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeImages` を 2 回。(1) `Owners=["self"]`。(2) インスタンスが参照していて (1) に無いものを、`image-id` フィルタで 200 件ずつ。どちらも非推奨の AMI を含め、(1) は無効化した AMI も含める |
| 依存 | `ec2.instance` |
| ID / 名前 | `ImageId` / `Name` |
| 列 | **Name**、**Image ID**、**State**、**アーキテクチャ**、**作成日時**、**Owner**、公開かどうか、ルートデバイスタイプ、非推奨日時、Description、Tags |
| リレーション | なし (インスタンスから参照される側) |
| 備考 | 所有者も ID も絞らずに呼ぶと公開 AMI がすべて返るため、必ず絞る。`ImageIds` で指定すると、1 つでも存在しなければ応答全体がエラーになるので使わない。登録解除済みで取得できない AMI は未解決の参照として残す |

#### `ec2.volume` — EBS ボリューム

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeVolumes` |
| ID / 名前 | `VolumeId` / Name タグ |
| 列 | **Name**、**Volume ID**、**State**、**Size (GiB)**、**Type**、**アタッチ先**、**AZ**、IOPS、スループット、暗号化、作成日時、Tags |
| リレーション | `instance` (`Attachments[].InstanceId`) |

#### `autoscaling.group` — Auto Scaling グループ

| 項目 | 内容 |
| --- | --- |
| 取得 | `autoscaling:DescribeAutoScalingGroups` |
| ID / 名前 | `AutoScalingGroupName` |
| 列 | **Name**、**台数** (`Instances` の数)、**希望**、**最小**、**最大**、**起動テンプレート** (無ければ起動設定の名前)、**ヘルスチェックタイプ**、サブネット、ターゲットグループ、停止中のプロセス、状態 (`Status`。削除中だけ値がある)、作成日時、ARN、Tags |
| 詳細 | インスタンスの表 (ID、AZ、ライフサイクルの状態、ヘルス、起動テンプレートのバージョン) |
| リレーション | `instances` (`Instances[].InstanceId`)、`subnets` (`VPCZoneIdentifier` をカンマで分ける)、`target_groups` (`TargetGroupARNs[]`)、`launch_templates` (`LaunchTemplate` と、`MixedInstancesPolicy` の基本と上書き) |
| 備考 | インスタンスの一覧は自動で変わるため、正規化 JSON から除く。インスタンスに伝播するタグのキーは `PropagatedTagKeys` として含める |

#### `ec2.launch-template` — 起動テンプレート

| 項目 | 内容 |
| --- | --- |
| 取得 | `ec2:DescribeLaunchTemplates`。ID のフィルタが無いので、ID での取得は 1 件ずつ `LaunchTemplateIds` で行う。存在しない ID に AWS は `InvalidLaunchTemplateId.Malformed` を返すことがあり、`NotFound` と同じく「無い」とみなす |
| ID / 名前 | `LaunchTemplateId` / `LaunchTemplateName` |
| 列 | **Name**、**Launch Template ID**、**既定のバージョン**、**最新のバージョン**、**作成日時**、作成者、Tags |
| 遅延取得 | 詳細を開いたとき: `ec2:DescribeLaunchTemplateVersions` (`$Default` と `$Latest`) |
| 詳細 | 既定と最新のバージョンの表 (バージョン、AMI、インスタンスタイプ、キーペア、セキュリティグループ、インスタンスプロファイル、ユーザーデータの有無、説明) |
| リレーション | なし (Auto Scaling グループから参照される側) |
| 備考 | ユーザーデータは秘匿値を含みうるので、応答を受け取った直後に捨て、有無だけを残す。スナップショットではバージョンの内容を取得しない (AUD-12) |

#### `iam.instance-profile` — インスタンスプロファイル

| 項目 | 内容 |
| --- | --- |
| 取得 | `iam:ListInstanceProfiles` (グローバル) |
| ID / 名前 | `InstanceProfileName` |
| 列 | **Name**、**ロール**、**Path**、**作成日時**、ARN |
| リレーション | `roles` → `iam.role` (`Roles[].RoleName`) |

#### `iam.role` — IAM ロール

| 項目 | 内容 |
| --- | --- |
| 取得 | `iam:ListRoles` (グローバル) |
| ID / 名前 | `RoleName` |
| 列 | **Name**、**Path**、**Description**、**作成日時**、最大セッション時間、ARN |
| 遅延取得 | 詳細を開いたとき: `iam:GetRole` (最終使用日時、タグ)、`ListAttachedRolePolicies`、`ListRolePolicies` |
| 詳細 | 信頼ポリシー (JSON)、アクセス許可の境界、最終使用日時とリージョン、タグ、ポリシーの表 (管理ポリシーは名前と ARN、インラインポリシーは名前)。信頼ポリシー以外は遅延取得 |
| リレーション | なし (インスタンスプロファイルから参照される側) |

### 3.4 DNS

#### `route53.hosted-zone` — ホストゾーン

| 項目 | 内容 |
| --- | --- |
| 取得 | `route53:ListHostedZones` (グローバル)、タグは `ListTagsForResources` (1 回に 10 件まで)。API の上限がアカウント全体で毎秒 5 回なので、並列にしない |
| ID / 名前 | `Id` から `/hostedzone/` を除いたもの / `Name` (末尾の `.` を除く) |
| 列 | **Name**、**Hosted Zone ID**、**プライベートか**、**レコード数**、**コメント**、管理しているサービス (`LinkedService`)、Tags |
| 遅延取得 | 詳細を開いたとき: `route53:GetHostedZone`、`ListResourceRecordSets` (先頭の 1000 件まで) |
| 詳細 | ネームサーバー、関連付けた VPC、レコードの表 (名前、タイプ、ルーティング、TTL、値)。1000 件を超えるときは、表示した件数と全体の件数を示す |
| リレーション | なし |
| 備考 | サイドバーでは Network に置く。レコード数は正規化 JSON から除く (レコードの追加で、タグの編集が「状態が変わった」とならないように) |

### 3.5 複合ビュー

#### `view.alb-routing` — ALB ルーティング一覧 (Phase 02)

行はリスナールール。列は、ロードバランサー、リスナー (プロトコルとポート)、優先度、条件、アクション、ターゲットグループ、健全 / 全体。ロードバランサーからターゲットまでの経路を 1 つの表で確認する。

## 4. 変更の可否

「03」「04」は対応するフェーズ。「—」は当面対応しない。更新の列は、編集できる主な内容を示す。

| 種別 | タグ | 更新 | 作成 | 削除 | アクション |
| --- | --- | --- | --- | --- | --- |
| `ec2.vpc` | 03 | — | — | — | — |
| `ec2.subnet` | 03 | — | — | — | — |
| `ec2.route-table` | 03 | 04 (ルートの追加・置換・削除) | — | — | — |
| `ec2.security-group` | 03 | 03 (ルール) | 04 | 04 | — |
| `elbv2.load-balancer` | 03 | — | — | — | — |
| `elbv2.listener` | 03 | — | — | — | — |
| `elbv2.listener-rule` | 03 | 04 (条件、アクション、優先度) | 04 | 04 | — |
| `elbv2.target-group` | 03 | 03 (ターゲットの登録・解除) | — | — | — |
| `ec2.instance` | 03 | — | — | — | 04 (起動、停止、再起動) |
| `ec2.network-interface` | 03 | — | — | — | — |
| `ec2.elastic-ip` | 03 | 04 (関連付け、解除) | — | — | — |
| `ec2.image` | 03 | — | — | — | — |
| `ec2.volume` | 03 | — | — | — | — |
| `ec2.internet-gateway`、`ec2.nat-gateway`、`ec2.vpc-endpoint`、`ec2.transit-gateway` | 07 | — | — | — | — |
| `autoscaling.group`、`ec2.launch-template` | 07 | — | — | — | — |
| `acm.certificate`、`route53.hosted-zone` | 07 | — | — | — | — |
| `iam.instance-profile` | — | — | — | — | — |
| `iam.role` | 03 | — | — | — | — |

対応しない操作 (VPC やインスタンスの作成・削除など) は、IaC で管理すべき範囲と考える。要望が出たらバックログで検討する。

### 4.1 `spec` の確定形

どの種別でも、書いてある一覧が「あるべき状態のすべて」になる。一覧から消したものは削除される。並び順に意味は無い。

#### タグ (`tags`)

```yaml
tags:
  Name: web-sg
  Port: 443        # 引用符は不要。値はすべて文字列として読む
```

- キーは 1 - 128 文字、値は 0 - 256 文字、`aws:` で始まるものを除いて 50 個まで。
- `aws:` で始まるタグは AWS が管理し、利用者は変更できない。`tags` には出さず、コメントで見せる。利用者が `aws:` で始まるキーを足したらエラーにする。
- 値の変更は上書き (`CreateTags` など) で行い、先に削除しない。追加と削除が両方あるときは追加を先にするが、一時的に 50 個を超えるときだけ削除を先にする。
- Auto Scaling グループのタグには、インスタンスに伝播するか (`PropagateAtLaunch`) の設定がある。値の変更では今の設定を保ち、新しいタグは伝播させない。伝播するタグのキーはコメントで見せる。伝播の設定そのものは変えられない。
- IAM はタグのキーの大文字と小文字を区別しない。大文字と小文字だけが違うキーが 2 つあればエラーにし、大文字と小文字だけを変えるときは削除を先にする。

#### セキュリティグループのルール (`ingress` / `egress`)

```yaml
ingress:
  - protocol: tcp            # tcp | udp | icmp | icmpv6 | all | プロトコル番号
    ports: 443               # 443 | 8000-8080 | all
    source: 0.0.0.0/0        # CIDR | sg-… | pl-… | <アカウント ID>/sg-…
    description: HTTPS
  - protocol: icmp
    ports: type 3 code 4     # type <n> | type <n> code <n> | all
    source: sg-0123456789abcdef0
egress:
  - protocol: all
    ports: all
    destination: 0.0.0.0/0
```

- 1 ルール 1 送信元 (アウトバウンドは `destination`)。AWS の応答で 1 つの許可に複数の送信元があれば、行を分ける。値の書き方は詳細画面のルールの表と同じにする。
- `protocol`、`ports`、送信元の 3 つが同じなら同じルールとみなす。これらを変えると、新しいルールの追加と古いルールの削除になる。`description` だけの違いは、説明の更新になる。
- 比べる前に正規形にする。TCP と UDP の `0-65535` は `all`、`443-443` は `443`、IPv6 の CIDR は短縮形。
- 次はエラーにする: 同じ向きに同じルールが 2 つある、CIDR のホスト部が 0 でない (`10.0.0.5/16`。正しい形を示す)、`all` とプロトコル番号のルールで `ports` が `all` 以外、範囲の始まりが終わりより大きい。
- 説明に使える文字は、英数字、空白、`._-:/()#,@[]+=&;{}!$*` だけで、255 文字まで (AWS の制約)。空の説明は「説明なし」とする。
- 自分のアカウントの `<アカウント ID>/sg-…` は `sg-…` と同じとみなす。読み込んだグループの中に無い `sg-…` は、プレビューで警告する。存在しないグループを参照しても DryRun は成功するため。
- 接続を切らさないため、追加してから削除する。
- 削除には、応答にあった元の許可をそのまま使う。正規形から組み立て直すと、AWS 側の表記と一致しないことがあるため。

#### セキュリティグループの作成と削除

- 作成では `group_name`、`description`、`vpc_id` も書く。いずれも必須で、作成後は変えられない。同じ VPC に同じ名前があればエラーにする。
- 初期値は、選んでいるグループの VPC (無ければ、1 つしか無いときのその VPC) と、すべてのアウトバウンドを許可するルール。AWS が新しいグループに必ず付けるルールなので、消すと取り消しの操作が計画に入る。
- 自分自身を参照するルールは、ID が決まっていないので作成と同時には書けない。作成後に編集で足す。
- 削除では、VPC のデフォルトのグループをエラーにし、参照している ENI、インスタンス、ロードバランサー、他のグループがあれば警告する (使用中なら AWS が拒否する)。

#### インスタンスの起動・停止・再起動

- 起動は `stopped`、停止と再起動は `running` のときだけ行える。
- 停止では、Auto Scaling グループに属する場合と、起動のたびに変わるパブリック IP アドレスを持つ場合に警告する。
- 状態が移り始めた時点 (`stopping`、`pending`) で適用済みとみなす。

#### ルート (`routes`)

```yaml
routes:
  - destination: 0.0.0.0/0      # CIDR | pl-…
    target: nat-0123456789abcdef0
```

- 宛先が同じなら同じルートとみなす。ターゲットだけの変更は `ReplaceRoute` で行い、途切れさせない。順序は、追加、置換、削除。
- 編集できるのは、利用者が作ったルートだけ。`local`、伝播されたルート、ゲートウェイ型 VPC エンドポイントのルートはコメントで見せる。ターゲットが無くなったルート (blackhole) もコメントで知らせる。
- ターゲットの種類は ID の接頭辞で決める。インスタンス ID は、プライマリの ENI に置き換える (AWS の応答に合わせるため)。
- CIDR のホスト部が 0 でなければエラーにする。読み込んだ中に無い ENI は警告する。

#### Elastic IP の関連付け

```yaml
associated_with: eni-0123456789abcdef0   # eni-… | i-… | "" (解除)
private_ip: 10.0.0.5                     # 空なら ENI のプライマリアドレス
```

- アクションではなく更新として扱う。「どこに付いているべきか」を書く形なら、記録から再実行できるため (2026-12-24)。
- 付け替えは `AllowReassociation` を付けた 1 回の `AssociateAddress` で行う。付け替え先に別の Elastic IP が付いていれば警告する。
- 前後のスナップショットに、関係する ENI とインスタンスを含める。

#### リスナールール

```yaml
priority: 10
conditions:
  - field: path-pattern   # host-header | path-pattern | http-request-method | source-ip | query-string | http-header
    values:
      - /api/*
action:
  type: forward           # forward | redirect | fixed-response
  target_groups:
    - arn: web-tg         # ARN か名前
      weight: 1
  stickiness: 3600        # 省略可
```

- 認証のアクション、正規表現の条件、変換 (Transforms) など、この形で書けないものを含むルールは、条件とアクションを編集の対象にしない。優先度とタグだけを編集でき、その旨をコメントで示す。書き戻した結果が元の応答と一致するかで判定する。
- デフォルトルールは、タグだけを編集できる。削除もできない。
- ELB には DryRun が無いので、値の数や形式などの制約はできるだけローカルで検証する。同じリスナーで優先度が重なればエラーにする。
- リダイレクトで省略した項目は、元の値を引き継ぐ (`#{host}` など)。何も変えないリダイレクトはエラーにする。
- 作成では、選んでいるルールのリスナー、最後の優先度 + 10、選んでいるルールのアクションを初期値にする。条件は必ず書いてもらう。

#### ターゲット (`targets`)

```yaml
targets:
  - id: i-0123456789abcdef0  # インスタンス ID | IP アドレス | ARN (alb、lambda)
    port: 80                 # 省略するとターゲットグループのポート
    availability_zone: all   # VPC の外の IP アドレスのときだけ
```

- `id` と `port` が同じなら同じターゲットとみなす。同じターゲットの `availability_zone` だけの変更はエラーにする (解除と登録に分けて行う)。
- 解除中 (`draining`) のターゲットは、登録されていないものとして扱う。一覧に出さず、正規化 JSON にも含めない。
- VPC の中の IP アドレスは、登録すると AWS が AZ を補う。`availability_zone` を省略したターゲットは、今の AZ のままとみなす。
- `id` がターゲットタイプに合わなければエラーにする。読み込んだインスタンスの中に無い ID は警告する。
- 登録してから解除する。

## 5. テスト観点

種別ごとに、moto で次を確認する。

- リソースを作成して取得し、ID、名前、タグ、主要な列の値が得られること。
- 宣言したリレーションが解決されること。関数形式のリレーション (サブネットのルートテーブル、IP ターゲットの ENI) は、分岐ごとに確認する。
- 正規化 JSON が安定していること。
- 0 件のとき空の一覧になること。

moto が対応していない挙動は `Stubber` で応答を与えて確認し、差異を `lessons.md` に記録する。

## 6. 決定事項と保留

- 決定: IAM ロールは全ロールを `ListRoles` で取得し、詳細 (ポリシー) は開いたときに取得する。実測してあまりに遅ければ再検討する (P2-17)。
- 決定: セキュリティグループのルール ID を利用者に意識させない ([04-mutation.md](04-mutation.md))。
- 決定 (2026-12-25、Phase 07): 下の P2-19 の決定を改め、ルートの行き先のうち 4 種別を足す。関連をたどる途中で行き止まりになるのを減らすため。
- 決定 (2026-12-24、P2-19。Phase 07 で変更): インターネットゲートウェイ、NAT ゲートウェイ、VPC エンドポイントなど、ルートのターゲットになる種別は、当面足さない。ID の接頭辞 (`igw-`、`nat-` など) で種類が分かり、ENI 宛てのルートはリレーションでたどれる。手動確認でも要望は出なかった。ルートの編集 (Phase 04) で、ターゲットを名前で選びたくなったら再検討する ([バックログ](../../tasks/backlog.md))。
