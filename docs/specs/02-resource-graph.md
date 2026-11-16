# 02. リソースモデルとグラフ (`RES`)

## 1. 目的

種別の違うリソースを同じ形で扱い、相互参照をメモリ上で解決して、一覧・詳細・関連ジャンプの土台にする。種別の追加を、他の層に手を入れずに行えるようにする。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| RES-01 | すべてのリソースを共通モデルで表す | どの種別も `ResourceKey` と `Resource` で表せ、API 応答は `raw` に未加工で残る | 01 |
| RES-02 | 種別はアダプタの登録だけで追加できる | アダプタを 1 モジュール足して登録すると、`core` と `tui` を変えずにサイドバー・一覧・詳細に現れる | 01 |
| RES-03 | 列とリレーションを宣言で定義できる | JMESPath の文字列だけで列とリレーションを書ける。必要なら関数も渡せる | 01 |
| RES-04 | リレーションを双方向に引ける | 順方向を宣言すると逆方向が自動で引ける (例: インスタンス → サブネットを宣言すると、サブネット → インスタンスが引ける) | 01 |
| RES-05 | 未解決の参照を失わない | 参照先がグラフに無い場合 (別アカウントの AMI、未対応の種別など) も ID を保持し、未解決として表示できる | 01 |
| RES-06 | 取得を並列かつ段階的に行う | 依存の無い種別は並列に取得し、依存 (`depends_on`) のある種別は依存先の後に取得する。同時実行数は設定に従う | 01 |
| RES-07 | 取得の失敗を種別単位で隔離する | ある種別が権限不足やエラーでも、他の種別は取得・表示される。種別ごとに状態 (取得中、完了、権限不足、エラー) と理由を持つ | 01 |
| RES-08 | リフレッシュで画面が壊れない | 新しいグラフは完成してから差し替わる。差し替え後、同じキーの行にカーソルが戻る | 01 |
| RES-09 | 重い詳細は必要になってから取得する | 詳細画面を開いたときだけ追加の API を呼び、結果をそのリソースに保持する | 02 |
| RES-10 | 変更後は影響範囲だけを更新する | 指定したキーを再取得してグラフに反映でき、リレーションが再計算される | 03 |
| RES-11 | 正規化 JSON を生成できる | 同じ状態のリソースからは常に同じバイト列が得られる (キー順、集合的なリストの順、時刻の形式が安定) | 03 |
| RES-12 | 複数種別をまたぐビューを定義できる | リレーションをたどって他種別の値を列に出せる | 02 |

## 3. 設計

### 3.1 モデル

```python
@dataclass(frozen=True, slots=True)
class ResourceKey:
    type_id: str  # "ec2.instance"
    id: str  # 種別内で一意。ELBv2 は ARN


@dataclass(slots=True)
class Resource:
    key: ResourceKey
    raw: dict[str, Any]  # describe 応答の 1 要素。加工しない
    name: str | None  # Name タグ、無ければ固有の名前
    arn: str | None
    tags: dict[str, str]
    fetched_at: datetime  # UTC
    extra: dict[str, Any]  # 遅延取得した詳細 (RES-09)


@dataclass(frozen=True, slots=True)
class Ref:
    relation: str  # "subnet"
    key: ResourceKey
    resolved: bool  # グラフ内に実体があるか
```

`type_id` は `<boto3 のサービス名>.<ケバブケースの種別名>`。キーはコンテキスト (アカウント × リージョン) の中で一意。

### 3.2 アダプタ

```python
class ResourceAdapter(ABC):
    type_id: ClassVar[str]
    service: ClassVar[str]  # boto3 のサービス名
    scope: ClassVar[Scope] = Scope.REGIONAL  # REGIONAL | GLOBAL
    category: ClassVar[str]  # サイドバーの分類 (i18n キー)
    depends_on: ClassVar[tuple[str, ...]] = ()  # 先に取得が必要な type_id
    columns: ClassVar[tuple[ColumnDef, ...]]
    relations: ClassVar[tuple[RelationDef, ...]] = ()
    volatile_paths: ClassVar[tuple[str, ...]] = ()  # 正規化で除く項目
    set_like_paths: ClassVar[tuple[str, ...]] = ()  # 正規化で並べ替えるリスト
    mutator: ClassVar[type[Mutator] | None] = None

    @abstractmethod
    def fetch(self, ctx: FetchContext) -> Iterable[Resource]: ...
    def fetch_ids(self, ctx: FetchContext, ids: Sequence[str]) -> Iterable[Resource]: ...
    def enrich(self, ctx: FetchContext, res: Resource) -> dict[str, Any]: ...  # 既定は空
    def detail_fields(self, res: Resource) -> Sequence[FieldDef]: ...  # 既定は列定義から生成
```

- `FetchContext` は `ClientFactory`、`AwsContext`、それまでに取得済みのリソース (`loaded(type_id)`) を持つ。
- `fetch_ids()` は変更の前後と部分更新 (RES-10) で使う。既定の実装は `fetch()` の結果を絞り込むだけなので、変更に対応する種別では API のフィルタを使う実装に置き換える。
- `Mutator` の基底クラスと `Plan` / `Operation` は `core.mutator` に置く ([04-mutation.md](04-mutation.md))。`resources` は `core` だけを見ればよい。

登録:

```python
@register
class InstanceAdapter(ResourceAdapter):
    type_id = "ec2.instance"
    ...
```

`resources/__init__.py` がアダプタのモジュールを明示的に import する。実行時の自動探索はしない (何が載るかをコードで追えるようにする)。

### 3.3 列の定義

```python
ColumnDef(
    key="state",
    label="col.state",  # i18n キー
    value="State.Name",  # raw に対する JMESPath、または (Resource, ResourceGraph) -> 値 の関数
    kind="state",  # text | number | bool | datetime | state | ref
    default=True,  # 既定で表示するか
    priority=80,  # 幅が足りないとき、小さいものから縮める
    min_width=6,
    max_width=14,
    truncate="end",  # end | middle | start
)
```

他のリソースの名前を出す列は `ref_column("subnet")` のような補助関数で作る。リレーションをたどり、`名前 (ID)` か ID を返す。未解決なら ID を返す。

共通の列 (`Name`、ID、タグ) は補助関数で生成し、各アダプタで繰り返し書かない。

### 3.4 リレーションの定義

```python
RelationDef(
    name="security_groups",  # 順方向の名前
    target="ec2.security-group",
    extract="SecurityGroups[].GroupId",  # JMESPath、または (Resource, LinkContext) -> Iterable[str]
    reverse="instances",  # 逆方向の名前
)
```

- 抽出結果が `None` や空なら、そのリレーションは無いものとする。
- 関数形式は、複数のリソースを見ないと決まらない関係に使う (例: サブネットに効くルートテーブルは、明示的な関連付けが無ければ VPC のメインルートテーブル)。
- リレーション名と逆方向名は i18n キー `rel.<name>` で表示名を引く。

### 3.5 グラフ

```python
class ResourceGraph:
    def get(self, key: ResourceKey) -> Resource | None
    def list(self, type_id: str) -> Sequence[Resource]
    def refs(self, key: ResourceKey) -> Mapping[str, Sequence[Ref]]   # 順方向と逆方向をまとめて返す
    def status(self, type_id: str) -> LoadStatus
    def upsert(self, resources: Iterable[Resource]) -> None           # RES-10
    def remove(self, keys: Iterable[ResourceKey]) -> None
```

内部は 3 つの索引を持つ: 種別 → キー → リソース、キー → 順方向の `Ref`、キー → 逆方向の `Ref`。リンクは全段階の取得後に 1 回行う。`upsert` / `remove` は対象のリンクだけを組み直す。

`LoadStatus` は `state` (`pending` / `loading` / `ok` / `denied` / `error`)、`message`、`count`、`fetched_at` を持つ。

### 3.6 取得

1. レジストリのアダプタを `depends_on` で位相整列し、段階に分ける。
2. 段階ごとに `ThreadPoolExecutor` で `fetch()` を並列実行する。1 種別の中で多数の API 呼び出しが要る場合 (リスナーごとのルール取得など) も、同じ実行器で並列化する。
3. 1 種別が終わるたびに、状態と件数を UI に通知する。
4. 依存先が失敗した種別は取得せず、状態を `error` (理由: 依存先の失敗) にする。
5. 全段階の後にリンクし、完成したグラフを UI スレッドに渡す。

ページングは必ず paginator を使う。

### 3.7 正規化 JSON

監査とハッシュ計算に使う。

- `ResponseMetadata` と `volatile_paths` の項目を除く。
- キーを辞書順に並べる。
- `set_like_paths` のリストを、要素の正規化 JSON 文字列の順に並べる。タグは `Key` 順。
- `datetime` は UTC の ISO 8601 (`2026-11-16T02:15:00Z`)。
- 出力は UTF-8、インデント 2、`ensure_ascii=False`、末尾に改行。

状態ハッシュは、この出力の SHA-256 を `sha256:<hex>` と表記したもの。

### 3.8 ビュー

```python
ViewDef(
    id="ec2.instance",
    title="view.ec2.instance",
    category="nav.compute",
    row_type="ec2.instance",
    columns=(...),
    default_sort=("name", "asc"),
)
```

アダプタごとに既定のビューを 1 つ自動生成する。複合ビュー (例: ALB のルーティング一覧。行はリスナールールで、ロードバランサー・リスナー・ターゲットグループ・ターゲットの健全性を列に持つ) は `views/` に書く。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| グラフの索引、双方向リレーション、未解決参照、`upsert` / `remove` | 単体 |
| JMESPath と関数形式の列・リレーション | 単体 |
| 位相整列、段階実行、失敗の隔離、依存先失敗の伝播 | 単体 (偽のアダプタ) |
| 正規化の安定性 (入力の順序を変えても同じ出力) | 単体 |
| 各アダプタの取得とリレーション | moto |
| 権限不足の種別が `denied` になること | `Stubber` |

## 5. 決定事項と保留

- 保留: サードパーティ製アダプタの読み込み (エントリポイント)。
- 未決: 一定のリソース数を超えたときの挙動。警告を出すかどうかを Phase 02 の実測 (P2-17) で決める。
