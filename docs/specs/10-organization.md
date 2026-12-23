# 10. マルチアカウント基盤 (`ORG`)

## 1. 目的

AWS Organizations、AWS Control Tower、IAM Identity Center (IdC) からなるマルチアカウント基盤を、1 つの定義ファイルから構築し、同じ手順で保守できるようにする。最初の用途は本ツールの検証環境の整備で、メンバーアカウントの追加のような日常の運用も同じ経路で行う。

リソースグラフ (1 アカウント × 1 リージョン) の外にある「手順型」の機能なので、画面ではなく `aws-ops-pane org` サブコマンドとして提供する。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| ORG-01 | 宣言的な組織定義 | OU、アカウント、ランディングゾーン、SCP、許可セット、グループ、割り当てを 1 つの YAML に書ける。未知のキー、存在しない参照、重複は、AWS を呼ぶ前にエラーになる | 05 |
| ORG-02 | 現状の表示 | `org status` が、OU とアカウントの木、ランディングゾーン、SCP、IdC の要約を表示する。変更系 API を呼ばない | 05 |
| ORG-03 | 差分の計画 | `org plan` が、定義と現状の差だけを順序付きの手順として示す。差が無ければ「変更なし」。変更系 API を呼ばない | 05 |
| ORG-04 | 危険の明示 | 取り消しにくい手順、課金が始まる手順、時間がかかる手順に印を付ける | 05 |
| ORG-05 | 確認 | `org apply` は計画を表示し、管理アカウントの ID の入力が一致したときだけ進む。非対話では `--confirm <ID>` で渡す。`--read-only` と読み取り専用プロファイルでは適用できない | 05 |
| ORG-06 | 対象の取り違え防止 | 定義の `management_account_id`、認証情報のアカウント、組織の管理アカウントの 3 つが一致しなければ、計画も適用もしない | 05 |
| ORG-07 | 実行と中断 | 手順を順に実行し、失敗したらそこで止める。再実行すると、残りだけが計画になる。長い処理は完了まで待ち、待ち時間の上限を超えたら続きの確認方法を示して止まる。同じ長時間処理が進行中なら、新しく始めない | 05 |
| ORG-08 | 段階的な適用 | `--stage` で対象の段階を絞れる | 05 |
| ORG-09 | 消さない | 定義に無いものを削除・解除しない。計画の末尾に「管理外」として示す | 05 |
| ORG-10 | 記録 | 適用前に定義と計画を記録先へ保存し、保存できなければ適用しない。手順ごとの結果を追記する | 05 |
| ORG-11 | ランディングゾーンの事前検査 | 作成を妨げる既知の要因 (残存するロググループなど) を計画の時点で示す | 05 |
| ORG-12 | プロファイルの生成 | `org profiles` が、`~/.aws/config` に足す内容だけを標準出力に出す。そのまま追記しても設定が壊れない。ファイルは書き換えない (§3.7) | 05 |
| ORG-13 | ひな形 | `org init` が、コメント付きの定義のひな形を書き出す。既存のファイルは上書きしない | 05 |

## 3. 設計

### 3.1 コマンド

```text
aws-ops-pane org init     [-f FILE] --management-account-id ID --email ADDRESS
aws-ops-pane org status   --profile NAME
aws-ops-pane org plan     --profile NAME [-f FILE] [--stage STAGE ...]
aws-ops-pane org apply    --profile NAME [-f FILE] [--stage STAGE ...] [--confirm ID]
aws-ops-pane org profiles --profile NAME [-f FILE] --sso-session NAME
```

- `-f` の既定は `$XDG_CONFIG_HOME/aws-ops-pane/org.yaml`。実在のアカウント ID とメールアドレスを含むため、リポジトリには置かない。
- プロファイルは `--profile` か `AWS_PROFILE` で明示する。前回の選択や設定の既定値は使わない (組織全体に影響するため)。
- リージョンは定義の `home_region` を使う (`status` だけは `--region` / 環境変数 / プロファイル)。
- 終了コード: 0 = 成功、1 = 計画に阻害要因がある・適用の失敗・中止、2 = 設定や引数の誤り。

### 3.2 定義ファイル

例は `org init` の出力 (`src/aws_ops_pane/org/template.yaml`)。

| 節 | 内容 |
| --- | --- |
| `management_account_id`、`home_region` | 取り違え防止と、Control Tower / IdC のホームリージョン |
| `organizational_units` | `path` (`Workloads/Prod` のように `/` で階層を表す)、`governed` (Control Tower に登録するか) |
| `accounts` | `name`、`email`、`ou`、`tags`。**既存アカウントとの対応は `email` で行う** |
| `landing_zone` | 省略可。バージョン、統制するリージョン、ログ用と監査用のアカウント名、保管日数、`manage_identity_center`、`auto_enroll` |
| `service_control_policies` | `name`、`description`、`targets` (`Root`、OU のパス、`account:<名前>`)、`statements` |
| `identity_center` | 省略可。`permission_sets`、`groups` (`members` は既存ユーザー名)、`assignments` |

### 3.3 段階と順序

計画は次の順で並ぶ。

| 段階 | 手順 | 順序の理由 |
| --- | --- | --- |
| `organization` | SCP の有効化、ランディングゾーン作成前の AWS Config の信頼されたアクセスの解除 | Control Tower の事前検査が、AWS Config の信頼されたアクセスが有効だと失敗する |
| `ou` | OU の作成 (親から) | アカウントの移動先になる |
| `account` | アカウントの作成、OU への移動、タグ | ログ用と監査用のアカウントは、ランディングゾーンの作成前にルート直下の同じ OU に要る |
| `landing-zone` | サービスロールの作成、ランディングゾーンの作成・更新 | — |
| `baseline` | OU の登録 (`AWSControlTowerBaseline`)。親から | OU 内のアカウントも一緒に登録される |
| `policy` | SCP の作成、更新、アタッチ | 構築の途中で SCP に妨げられないよう後に置く |
| `identity-center` | 許可セット、グループ、所属、割り当て | アカウントが要る |

- 計画は名前で書き、ID は実行の直前に最新の状態から引く。承認した計画と実行する手順が同じになる。
- アカウントの追加後は、`auto_enroll` (`remediationTypes: INHERITANCE_DRIFT`) により、登録済みの OU へ移動した時点で Control Tower に登録される。
- ログ用・監査用のアカウントを置く OU には `governed` を付けない。ランディングゾーン 4.0 では、この OU に `AWSControlTowerBaseline` は適用されず、必要なリソースとコントロールは Control Tower が直接置く。そのため `org status` にもベースラインは表示されない ([Key changes](https://docs.aws.amazon.com/controltower/latest/userguide/key-changes-lz-v4.html))。

### 3.4 適用の結果と待機

| 処理 | 完了の確認 | 上限の目安 |
| --- | --- | --- |
| アカウントの作成 | `organizations:DescribeCreateAccountStatus` | 15 分 |
| ランディングゾーン | `controltower:GetLandingZoneOperation` | 120 分 |
| OU の登録 | `controltower:GetBaselineOperation` | 60 分 |
| 割り当て、許可セットの反映 | `sso-admin:Describe…Status` | 10 分 |

### 3.5 記録

`<audit_dir>/org/<run_id>/` に `definition.yaml`、`plan.json`、`result.json` を書く (`run_id` は [05-audit §3.1](05-audit.md) の `change_id` と同じ形式)。`result.json` は手順が 1 つ終わるたびに書き直す。Git へのコミットは、Phase 03 で監査リポジトリを実装するときに加える。

### 3.6 依存

`org` パッケージは `core`、`config`、`aws` に依存し、クライアントは `ClientFactory` から得る。画面には依存しない。

### 3.7 `org profiles` の出力

- 標準出力には設定の内容だけを出す。経過、コピー範囲を示す罫線、注意は標準エラーに出す。`>> ~/.aws/config` でも、範囲を選んだコピーでも、余分な行が入らない。
- **設定済みのものは出さない。** 同じ名前のセクションが 2 つあると botocore は設定ファイル全体を読めなくなる。SSO セッション、アカウント ID、ロール名が同じプロファイルがあれば (名前が違っても) 設定済みとし、名前を標準エラーに示す。
- 同じ名前で内容が違うプロファイルがあれば、出力に含めず、手で直すよう標準エラーに示す。
- 並びはプロファイル名の順。アカウントごとにまとまり、プロファイルの選択画面 (CTX-01) とも一致する。
- 端末に出すときだけ、セクション名に色を付ける (`NO_COLOR` で無効)。`bat` などの外部コマンドは使わない。使いたい場合は `| bat -l ini` とつなげられる。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| 定義の検証、ひな形が検証を通ること | 単体 |
| 計画 (差分、順序、管理外、阻害要因、変更なし) | 単体 (状態を直接組み立てる) |
| 現状の取得と適用 (Organizations、IdC、IAM) | moto。適用後に計画が空になること |
| Control Tower | 偽のクライアント (moto は未対応)。渡すパラメータは botocore のモデルで検証する |
| 確認、読み取り専用、取り違え防止、記録の失敗で止まること | 単体 |

## 5. 決定事項と保留

- 決定: Terraform ではなく本ツールで直接 API を呼ぶ。名前とメールアドレスで現状と照合でき、state の置き場所 (リモートバックエンド) を先に用意しなくてよい。メンバーアカウント**内**のリソースは対象外で、そこでは Terraform を使える。
- 決定: アカウントの追加は Account Factory (Service Catalog) ではなく、`organizations:CreateAccount` と Control Tower の自動登録で行う。API が単純で、IdC ユーザーの指定が要らない。
- 決定: 許可セットと割り当ては本ツールで管理し、Control Tower には任せない (`manage_identity_center: false` が既定)。使わないグループと許可セットを増やさないため。
- 決定: 削除系 (アカウントの閉鎖、OU・SCP の削除、割り当ての解除) は実装しない。マネジメントコンソールか AWS CLI で行う。
- 保留: リージョン拒否コントロール、委任管理者、セキュリティサービス (Security Hub、GuardDuty、Inspector)、予算、RCP と宣言型ポリシー。[tasks/phase-05/backlog.md](../../tasks/phase-05/backlog.md)。
- 制限: IdC の MFA の設定には公開 API が無いため、手動で行う。
