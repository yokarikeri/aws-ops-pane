# 01. コンテキストと認証 (`CTX`)

## 1. 目的

どのアカウントのどのリージョンを見ているかを常に明確にし、AWS CLI と同じ設定・認証でそのまま使えるようにする。認証が切れたら、ツールを離れずにログインし直せるようにする。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| CTX-01 | `~/.aws/config` と `~/.aws/credentials` のプロファイルを列挙し、選択できる | 選択画面にプロファイル名、SSO セッション名、アカウント ID、ロール名、既定リージョンが出る (設定にある範囲で)。インクリメンタルに絞り込める | 01 |
| CTX-02 | リージョンを選択できる | 設定のお気に入りリージョンを先頭に、アカウントで有効なリージョンを続けて、名前を添えて表示する。コードでも名前でも絞り込める。有効リージョンの取得に失敗したら SDK の静的な一覧を使う | 01 |
| CTX-03 | 起動時のコンテキストを決める | 優先順位は、コマンドライン引数、環境変数 (`AWS_PROFILE`、`AWS_REGION`)、前回の選択、設定の既定値、選択画面の順 | 01 |
| CTX-04 | コンテキスト確定時に身元を確認する | `sts:GetCallerIdentity` の結果からアカウント ID と呼び出し元 ARN を得る。失敗したらコンテキストを確定しない | 01 |
| CTX-05 | 現在のコンテキストを常時表示する | リージョン、アカウント (名前と ID)、身元、タイムゾーンが、メイン画面の上部に出る (§3.7) | 01 |
| CTX-06 | トークン失効を検知し、ログインを提案する | 失効時に確認を出し、同意したら TUI をサスペンドしてログインコマンドを実行し、成功したら元の操作を再試行する。拒否したら未認証の状態で留まる | 01 |
| CTX-07 | SSO セッションごとに使うブラウザを指定できる | 設定にブラウザの指定があれば、ログインコマンドの環境変数 `BROWSER` に渡す | 01 |
| CTX-08 | 実行中にコンテキストを切り替えられる | 切り替えると進行中の取得を取り消し、グラフを破棄して取得し直す。ナビゲーションスタックは空にする | 01 |
| CTX-09 | 保護プロファイルと読み取り専用を判定する | プロファイル名が設定のパターンに一致したら、該当の属性 (`protected`、`read_only`) をコンテキストに持たせ、上部に印を出す | 03 |
| CTX-11 | アカウント ID に表示名を付けられる | 設定でアカウント ID に表示名を付けると、上部の表示とプロファイルの選択画面にその名前が出る。優先順位は、設定の表示名、AWS に登録されたアカウント名、アカウントエイリアスの順 | 01 |
| CTX-10 | 認証情報を保持しない | アプリが書くファイルとログに、アクセスキー・シークレット・トークンが含まれない | 01 |

## 3. 設計

### 3.1 プロファイルの列挙

`botocore.session.Session().full_config["profiles"]` から読む。プロファイルの種別は設定キーで判定する。

| 種別 | 判定 | ログインコマンド |
| --- | --- | --- |
| SSO | `sso_session` または `sso_start_url` がある | `aws sso login --profile <name>` |
| `aws login` | `login_session` がある | `aws login --profile <name>` |
| その他 (静的キー、`role_arn`、`credential_process` など) | 上記以外 | なし。失効時は原因と対処を案内するだけ |

`source_profile` を持つプロファイルは、たどった先の種別でログインコマンドを決める。

### 3.2 `AwsContext`

```python
@dataclass(frozen=True)
class AwsContext:
    profile: str
    region: str
    account_id: str
    caller_arn: str
    account_name: str | None  # 表示に使う名前 (CTX-11)。どこからも得られなければ None
    protected: bool
    read_only: bool
```

### 3.3 クライアント

`ClientFactory` が `boto3.Session(profile_name=..., region_name=...)` を 1 つ持ち、サービスごとのクライアントを生成して保持する。IAM のようなグローバルサービスも同じ入口から取る。

```python
Config(
    retries={"mode": "standard", "total_max_attempts": 5},
    connect_timeout=5,
    read_timeout=30,
    max_pool_connections=<同時実行数>,
    user_agent_extra="aws-ops-pane/<version>",
)
```

### 3.4 失効の検知とログイン

`aws` 層で次の例外を `AuthExpiredError` に写像する: `UnauthorizedSSOTokenError`、`SSOTokenLoadError`、`TokenRetrievalError`、`LoginRefreshRequired`、およびエラーコード `ExpiredToken` / `ExpiredTokenException` の `ClientError`。

ログインの流れ:

1. 確認ダイアログを出す (実行するコマンドを表示)。
2. `App.suspend()` の中で `subprocess.run([...], env=...)` を実行する。`aws` は `PATH` から解決する。
3. `env` には現在の環境に加えて、SSO セッションに対応する `BROWSER` を設定する (設定がある場合のみ)。
4. 終了コードが 0 なら、セッションとクライアントを作り直して元の操作を再試行する。0 以外ならエラーを表示して未認証の状態に戻る。

ブラウザを開けない環境では、AWS CLI が表示する URL とコードで利用者が認証できる (サスペンド中は端末がそのまま使える)。

### 3.5 リージョン

- 有効リージョン: `ec2:DescribeRegions` (既定では有効なリージョンだけが返る)。
- フォールバック: `session.get_available_regions("ec2")`。
- IAM と Route 53 はグローバルなので、リージョンを切り替えてもこれらの種別は再取得しない (グラフ間で引き継ぐ)。引き継ぐのは、プロファイル、アカウント、呼び出し元の ARN がすべて同じで、前回の取得に成功した種別だけ。`Ctrl+R` では必ず取得し直す。

### 3.6 必要な権限 (読み取り)

`sts:GetCallerIdentity`、`ec2:Describe*`、`elasticloadbalancing:Describe*`、`iam:ListInstanceProfiles`、`iam:ListRoles`、`iam:GetRole`、`iam:ListAttachedRolePolicies`、`iam:ListRolePolicies`、`autoscaling:DescribeAutoScalingGroups`、`acm:ListCertificates`、`acm:DescribeCertificate`、`acm:ListTagsForCertificate`、`route53:ListHostedZones`、`route53:GetHostedZone`、`route53:ListTagsForResources`、`route53:ListResourceRecordSets`。任意で `account:GetAccountInformation` (アカウント名) と `iam:ListAccountAliases`。

AWS 管理ポリシーなら `ReadOnlyAccess` か `ViewOnlyAccess` で足りる想定 (Phase 01 の手動確認で確かめる)。不足分は種別単位の「権限不足」として表示する ([RES-07](02-resource-graph.md))。

### 3.7 上部の表記

マネジメントコンソールの表記に倣う。

```text
アジアパシフィック (東京) │ dev (123456789012) │ admin/alice │ JST
```

| 項目 | 表記 |
| --- | --- |
| リージョン | 表示言語での名前。カタログ (`region.<コード>`) に無いリージョンはコード |
| アカウント | `名前 (ID)`。名前が無ければ ID だけ。名前は CTX-11 の順に決め、AWS への問い合わせは失敗しても無視する |
| 身元 | 呼び出し元の ARN から作る。ロールなら `ロール/セッション`。Identity Center のロール (`AWSReservedSSO_<許可セット>_<16 進>`) は許可セット名にする。SDK が自動で付けたセッション名 (`botocore-session-…`) は省く。IAM ユーザーはユーザー名。どれでもなければプロファイル名 |
| タイムゾーン | 短い名前 (`JST`) |

読み取り専用と保護の印は、身元の後ろに警告の色で出す。それ以外は目立つ配色にしない。プロファイル名は、選択画面と、適用前の確認に出す。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| プロファイル種別の判定、ログインコマンドの決定、`BROWSER` の受け渡し | 単体 (一時ディレクトリの設定ファイル + `AWS_CONFIG_FILE`) |
| 起動時コンテキストの優先順位 | 単体 |
| 例外の写像 | `Stubber` と例外の直接生成 |
| 失効 → 確認 → ログイン → 再試行の流れ | Pilot (ログインコマンドは差し替え) |
| 認証情報がログ・状態ファイルに出ないこと | 単体 (既知のダミー値で検索) |

## 5. 決定事項と保留

- 決定: アカウント ID に表示名を付けられるようにする (CTX-11。設定は [07-config.md](07-config.md))。
- 決定 (2026-12-25): SSO の認証の有効期限は表示しない。`sso_session` を使うプロファイルでは、手元のキャッシュにあるのは、約 1 時間で自動更新されるアクセストークンの期限だけで、再ログインが必要になる時刻は分からない。表示すると、まだ使えるのに切れそうに見える。失効したときは CTX-06 で扱う。
- 保留: 複数コンテキストを同時に開く機能。[tasks/backlog.md](../../tasks/backlog.md) に置く。
