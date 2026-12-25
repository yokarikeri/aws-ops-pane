# aws-ops-pane 設計書

| 項目 | 内容 |
| --- | --- |
| 文書の状態 | 初版 (2026-11-16) |
| 関連文書 | [開発計画書](development-plan.md)、[仕様 (簡易 SDD)](specs/README.md) |

全体構造と、機能をまたぐ設計を定める。機能ごとの要件と詳細設計は `docs/specs/` にある。

---

## 1. 設計原則

1. **疎結合を速度より優先する。** リソース種別の追加は、アダプタ 1 モジュールとカタログ・文言の追記で完結させる。
2. **宣言で書けるものは宣言で書く。** 列とリレーションは JMESPath による宣言とし、手続きは例外的な場合に限る。
3. **境界を固定する。** Textual は `tui` に、boto3 は `aws`・`resources`・`mutation` に閉じ込める。中核 (`core`) はどちらにも依存しない。
4. **変更は宣言的に書き、計画に変換してから実行する。** 「あるべき状態」の YAML から API 呼び出し列を導く。再実行しても同じ結果に収束する。
5. **記録できない変更はしない。** 適用前スナップショットのコミットに失敗したら、AWS への変更を行わない。
6. **失敗は隔離して見せる。** ある種別の取得失敗が他の種別の表示を妨げない。失敗は隠さず状態として表示する。

---

## 2. 全体構成

```text
+----------------------------------------------------------------------------+
| tui        画面 / ウィジェット / ナビゲーションスタック / クリップボード   |
+----------------------------------------------------------------------------+
        | 参照・検索・関連ジャンプ                 | 編集・検証・適用
        v                                          v
+-------------------------------+   +----------------------------------------+
| core                          |   | mutation                               |
|  ResourceGraph (インメモリ)   |   |  変更ドキュメント (YAML) の生成と解析  |
|  AdapterRegistry / ViewDef    |<--|  検証ゲート 1-3 / 計画 / 実行          |
|  正規化 / i18n / 時刻整形     |   +----------------------------------------+
+-------------------------------+                  | 適用前後に記録
        ^                                          v
        | Resource を供給               +------------------------------------+
+-------------------------------+       | audit                              |
| resources                     |       |  正規化 JSON スナップショット      |
|  ResourceAdapter (読み取り)   |       |  変更記録 / ローカル Git           |
|  Mutator (変更、任意)         |       +------------------------------------+
+-------------------------------+
        |
        v
+-------------------------------+
| aws                           |
|  コンテキスト / 認証 / 取得   |
+-------------------------------+
        |
   boto3 / botocore  (AWS CLI と設定・SSO トークンキャッシュを共有)
```

ローカル DB は持たない。コンテキスト (プロファイル × リージョン) を選んだときと手動リフレッシュ時に、対象リソースを並列取得してメモリ上で相互参照を解決する。

### 2.1 パッケージ構成

```text
src/aws_ops_pane/
  __init__.py
  __main__.py
  cli.py                 # 引数解析、サブコマンド (既定: TUI、doctor、後に plan / apply)
  core/
    model.py             # ResourceKey, Resource, Ref
    graph.py             # ResourceGraph
    adapter.py           # ResourceAdapter, ColumnDef, RelationDef
    mutator.py           # Mutator, Plan, Operation, Issue (型と基底クラスのみ)
    view.py              # ViewDef
    registry.py          # AdapterRegistry, @register
    normalize.py         # 正規化 JSON
    i18n.py              # t()
    timefmt.py           # UTC -> 表示用タイムゾーン
    errors.py            # アプリ内の例外型
  config/
    paths.py             # XDG パス
    settings.py          # config.toml のモデル
    state.py             # state.json の読み書き
    startup.py           # 起動時の値の優先順位
  aws/
    context.py           # AwsContext、プロファイル列挙、ログインコマンド、身元確認、リージョン一覧
    clients.py           # ClientFactory
    errors.py            # botocore の例外をアプリの型へ写像
    fetcher.py           # 段階的な並列取得
  resources/
    __init__.py          # アダプタモジュールの読み込み一覧
    ec2/ elbv2/ ...      # サービスごとのディレクトリに、種別ごとに 1 モジュール
  views/                 # 複合ビュー
  mutation/
    document.py          # ChangeDocument、YAML の生成と解析
    gates.py             # ゲート 1-3 のパイプライン
    executor.py          # ローカル検証、DryRun、実行
    editor.py            # 外部エディタの起動
  audit/
    store.py             # ディレクトリ構成と書き出し
    gitrepo.py           # git コマンドの薄いラッパ
    recorder.py          # begin() / complete() の 2 段階記録
  tui/
    app.py               # コンテキスト切り替え、ログイン、取得の進行
    services.py          # 画面が使う外部依存の入口 (テストで差し替える)
    screens/             # main, detail, dialogs (絞り込み付き選択・確認・ヘルプ)。後に plan_review, history
    widgets/             # resource_table, sidebar, bars (コンテキスト表示とキー案内)
    nav.py               # ナビゲーションスタック
    rows.py              # 行の生成、絞り込み、並べ替え
    widths.py            # 列幅の割り当てと省略
    clipboard.py  markdown.py   # Phase 02
    styles/app.tcss
  locales/
    en.json  ja.json
tests/
  core/ config/ aws/ resources/ mutation/ audit/ tui/
  test_architecture.py   # 依存方向の検査
  test_locales.py        # カタログのキー過不足
```

### 2.2 依存方向

矢印は「import してよい」向き。逆向きは禁止し、`tests/test_architecture.py` (AST による import 検査) で守る。

```text
tui -> mutation -> audit -> core
tui -> resources -> aws -> config -> core
tui -> views -> core
org -> aws, config, core
mutation -> aws
```

| 外部ライブラリ | 使ってよいパッケージ |
| --- | --- |
| `textual`、`rich` | `tui` |
| `boto3` / `botocore` | `aws`、`resources`、`mutation` |
| `ruamel.yaml` | `mutation`、`org` |
| `pydantic`、`jmespath` | すべて |

`mutation` と `audit` は Textual に依存しない。このため変更パイプラインは画面なしでテストでき、Phase 04 の `plan` / `apply` サブコマンドからも同じ経路を使える。

---

## 3. 主要データモデル

詳細は各仕様に書く。ここでは関係だけを示す。

| モデル | 所在 | 概要 |
| --- | --- | --- |
| `AwsContext` | `aws.context` | プロファイル名、アカウント ID、呼び出し元 ARN、リージョン。画面に常時表示する |
| `ResourceKey` | `core.model` | `(type_id, id)`。コンテキスト内で一意。ELBv2 は ARN を `id` とする |
| `Resource` | `core.model` | `key`、`raw` (API 応答の 1 要素、未加工)、`name`、`arn`、`tags`、`fetched_at` (UTC)、`extra` (遅延取得した詳細) |
| `ResourceGraph` | `core.graph` | 種別ごとの索引と、順方向・逆方向のリレーション索引。未解決の参照も保持する |
| `ResourceAdapter` | `core.adapter` | 種別ごとの取得、列定義、リレーション定義、正規化規則 |
| `ViewDef` | `core.view` | 一覧表の定義。行の種別、列、既定のソート |
| `ChangeDocument` | `mutation.document` | `apiVersion` / `kind` / `action` / `target` / `spec` からなる YAML |
| `Mutator` | `core.mutator` | 種別ごとの変更定義の基底クラス。実体は `resources` に置く |
| `Plan` / `Operation` | `core.mutator` | API 呼び出しの順序付きリスト。操作ごとにサービス、API 名、パラメータ、破壊的かどうか |
| `ChangeRecord` | `audit.recorder` | 変更 ID、コンテキスト、対象、計画、結果、前後スナップショットの場所 |

```text
AdapterRegistry --1:n--> ResourceAdapter --0:1--> Mutator
ResourceAdapter --fetch--> Resource --n:1--> ResourceGraph
ViewDef --row_type--> ResourceAdapter
Mutator: Resource -> spec(Pydantic) -> ChangeDocument(YAML) -> Plan -> Operation*
ChangeRecord = ChangeDocument + Plan + before/after スナップショット + 結果
```

---

## 4. 主要フロー

### 4.1 起動からリソース表示まで

```text
cli  : 引数・環境変数・state・config からプロファイルとリージョンを決める (未決なら選択画面)
aws  : sts:GetCallerIdentity で認証とアカウント ID を確認
       └ トークン失効 -> TUI をサスペンドして `aws sso login --profile <p>` -> 再試行
aws  : fetcher がアダプタを depends_on で段階に分け、段階内は並列で fetch
core : 取得完了ごとに ResourceGraph へ登録。全段階の後にリレーションを解決
tui  : 種別ごとの状態 (取得中 / 完了 / 権限不足 / エラー) をサイドバーに表示し、表を描画
```

リフレッシュは新しいグラフを別に組み立て、完成してから差し替える。画面が中途半端な状態を見ることはない。差し替え後はキーでカーソル位置を復元する。

### 4.2 関連リソースへのジャンプ

```text
一覧で行を選択 -> `r` -> 関連の一覧 (例: subnet 1件, security_groups 2件, volumes 3件)
-> 項目を選択 -> 現在の画面状態をスタックへ積み、対象種別のビューを「関連で絞り込んだ状態」で開く
-> Esc -> スタックから取り出し、元のビュー・フィルタ・ソート・カーソル位置を復元
```

### 4.3 変更の適用

```text
1. テンプレート生成  Mutator.to_spec() -> ChangeDocument -> コメント付き YAML (状態ハッシュを埋める)
2. 外部エディタ      App.suspend() -> $VISUAL / $EDITOR -> 復帰
3. ゲート 1          YAML 構文、スキーマ、読み取り専用項目の不変、対象の一致
                     失敗 -> エラーをコメントとして埋め込み再編集、または中止
4. ゲート 2          対象を再取得して状態ハッシュを比較 (不一致なら中止)
                     意味検証 -> 計画生成 -> 変更なしなら終了
                     全操作をパラメータのローカル検証、DryRun 対応の操作は DryRun
                     差分・計画・検証結果をプレビュー
5. ゲート 3          コンテキストを明示して最終確認 (破壊的操作と保護プロファイルは ID 入力)
6. 記録の開始        before スナップショットと計画を書き出し、コミット (失敗したら適用しない)
7. 実行              計画を順に実行。失敗したらそこで止める
8. 記録の完了        対象を再取得し after スナップショットと結果を書き出し、コミット
9. 画面の更新        影響したリソースだけをグラフに反映し、結果を表示
```

詳細は [specs/04-mutation.md](specs/04-mutation.md) と [specs/05-audit.md](specs/05-audit.md)。

---

## 5. 並行処理

- boto3 は同期 API。AWS の呼び出しはすべて Textual のスレッドワーカー (`@work(thread=True)`) の中で行う。
- 取得は `ThreadPoolExecutor` で並列化する。既定の同時実行数は 8 (設定可)。botocore のクライアントはスレッド間で共有でき、`ClientFactory` がサービスごとに 1 つを保持する。
- ワーカーから UI への反映は、メッセージの投稿か `call_from_thread` で行う。ワーカーがウィジェットを直接触ることはしない。
- グラフはワーカー側で組み立て、完成したものを UI スレッドで差し替える。UI スレッドが読むグラフは差し替えまで不変として扱う。
- コンテキストを切り替えたら、進行中の取得ワーカーを取り消す (`exclusive=True` のグループ)。
- 変更の実行は 1 件ずつ直列。監査ディレクトリはファイルロックで多重起動から守る。

---

## 6. エラー処理

`aws` 層で botocore の例外をアプリの型 (`core.errors`) に写像し、上位はその型だけを扱う。

| 分類 | 例 | 扱い |
| --- | --- | --- |
| 認証切れ | SSO トークンの失効・未取得 | ログインを提案し、同意があればサスペンドして実行。完了後に再試行 |
| 権限不足 | `AccessDenied`、`UnauthorizedOperation` | 種別単位で「権限不足」と表示し、他の種別は続行。必要な IAM アクション名を示す |
| 一時的な失敗 | スロットリング、接続エラー | botocore の再試行 (standard モード) に任せ、尽きたら種別単位のエラーとして表示。リフレッシュで再取得できる |
| 入力の誤り | YAML 構文、スキーマ違反 | 位置と理由を示し、再編集か中止を選ばせる |
| 適用の失敗 | API エラー | 実行を止め、適用後の実状態を記録して結果を `failed` か `partial` にする |
| 記録の失敗 | Git コミット失敗 | 適用前なら変更を中止。適用後ならファイルは残し、警告して次回起動時に再コミットを試みる |
| 内部エラー | 想定外の例外 | ログに記録し、画面は落とさずエラーを通知する |

ログは `~/.local/state/aws-ops-pane/log/` にローテーションして書く。標準出力は TUI が使うため使わない。INFO では API 名とリクエスト ID までを記録し、パラメータ全体は DEBUG に限る。

---

## 7. 安全設計

| 観点 | 設計 |
| --- | --- |
| 認証情報 | 保持しない。botocore の認証チェーンとキャッシュに委ねる |
| 誤操作 | アカウント・身元 (許可セットとユーザー)・リージョンを常時表示。ゲート 3 ではプロファイルも含めて示す |
| 保護プロファイル | 設定でプロファイル名のパターンを `protected` にでき、適用時にリソース ID の入力を求める |
| 読み取り専用 | `--read-only` またはプロファイル規則で変更機能を無効化できる |
| 破壊的操作 | 削除や置換を伴う操作は計画上で明示し、常に入力式の確認を求める |
| 一時ファイル | 編集用 YAML は利用者専用の権限 (0600) で作り、完了後に削除する。中止時の下書きは状態ディレクトリに退避する |
| 記録の内容 | 構成情報のみ。秘匿値を返す API (例: ユーザーデータの取得) はスナップショットで呼ばない |
| 外部送信 | AWS API 以外への通信をしない。監査リポジトリを push しない |

---

## 8. 拡張のしかた

### 8.1 リソース種別の追加 (読み取り)

1. [リソースカタログ](specs/08-resource-catalog.md) に種別を追記する。
2. `resources/<service>/<type>.py` に `ResourceAdapter` を書く。必要なのは `type_id`、`service`、`fetch()`、`columns`、`relations`。
3. `resources/__init__.py` の一覧に足す。
4. 文言キーを `locales/` に足す。
5. moto を使ったテストを足す。

`core` と `tui` の変更は不要。

### 8.2 変更機能の追加

同じモジュールに `Mutator` を書き、アダプタの `mutator` に指定する。必要なのは spec モデル (Pydantic)、`to_spec()`、`validate()`、`plan()`、`scope()`。YAML の入出力、ゲート、記録は共通基盤が受け持つ。

### 8.3 複合ビューの追加

`views/` に `ViewDef` を書く。行の種別と列を宣言する。列はリレーションをたどって他種別の値を引ける。

### 8.4 言語の追加

`locales/<lang>.json` を足す。キーの過不足はテストが検出する。

---

## 9. 設計判断の記録

| # | 判断 | 採らなかった案 | 理由 |
| --- | --- | --- | --- |
| D1 | インメモリのグラフ。ローカル DB なし | SQLite などへのキャッシュ | 規模の前提から不要。鮮度の管理が単純になる |
| D2 | コンテキスト選択時に全種別を取得する | 画面を開いた種別だけ遅延取得 | 関連ジャンプと逆方向リレーションには全体が要る。規模の前提で許容できる。IAM のポリシーなど重い詳細だけ遅延取得する |
| D3 | 列とリレーションを JMESPath で宣言する | 種別ごとに手続きで実装 | 追加が速く、テストしやすい。手続きも関数として渡せる |
| D4 | 読み取りと変更を別クラスにする | 1 つのアダプタに集約 | 肥大化の回避。読み取りだけの種別を軽くする |
| D5 | 変更ドキュメントは人向けの独自スキーマ | AWS API のパラメータをそのまま編集 | 人が読み書きしやすい。宣言的なので差分と再実行に向く。API への対応づけはミューテータが担う |
| D6 | 記録は「変更記録」と「最新状態ツリー」の併用、1 変更 2 コミット | 変更記録のみ、または 1 コミット | 記録単体で読める。`git log -p` でリソース単位の履歴が追える。適用前コミットによりクラッシュ時も痕跡が残り、ツール外の変更が別コミットに分かれる |
| D7 | 設定は `config.toml` (人が書く) と `state.json` (アプリが書く) に分ける | 1 つの設定ファイルをアプリが書き換える | コメントを壊さない。TOML の書き出し用の依存が要らない |
| D8 | Git は `subprocess` で `git` を呼ぶ | GitPython などのライブラリ | 依存が減り、挙動が `git` そのものになる |
| D9 | 依存方向の検査は自前のテストで行う | import-linter の導入 | 依存を増やさない。規則が単純なので AST で足りる |
| D10 | ruff は mise だけで管理する | 開発依存にも入れる | エディタ・タスク・CI でバージョンをそろえる |
| D11 | 認証は botocore に任せ、ログインだけ外部コマンドを呼ぶ | 自前で OIDC デバイスフローを実装 | AWS CLI と完全に同じ挙動とキャッシュを使える |
| D12 | 画面が使う外部依存を `tui.services.Services` にまとめ、アプリ生成時に渡す | 画面から `aws` 層を直接呼ぶ | 画面のテストを AWS なしで書ける。偽の実装に差し替えるだけで全フローを検証できる |
| D13 | キー案内は自前のウィジェットで描く | Textual 標準の `Footer` | `Footer` は説明文をそのまま出すため、実行中の言語切り替えに追従できない |
| D15 | 組織の構築は、定義 (YAML) と現状の差分を手順にする `org` パッケージで行う | Terraform、変更ドキュメント (`mutation`) への統合 | state の置き場所が要らず、名前で照合できる。対象が組織全体で、1 リソース単位の変更ドキュメントとは形が違う。詳細は [specs/10-organization.md](specs/10-organization.md) |
| D14 | アダプタの読み込み順は `ADAPTER_MODULES` の明示リストで決める | import 文の並び | 整形ツールが import を並べ替えると、サイドバーの順序が変わってしまう |
