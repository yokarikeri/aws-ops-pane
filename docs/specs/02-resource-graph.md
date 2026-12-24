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
    service: ClassVar[str]                       # boto3 のサービス名
    title: ClassVar[str]                         # 種別の表示名 (i18n キー)
    category: ClassVar[str]                      # サイドバーの分類 (i18n キー)
    scope: ClassVar[Scope] = Scope.REGIONAL      # REGIONAL | GLOBAL
    depends_on: ClassVar[tuple[str, ...]] = ()   # 先に取得が必要な type_id
    columns: ClassVar[tuple[ColumnDef, ...]]
    relations: ClassVar[tuple[RelationDef, ...]] = ()

    @abstractmethod
    def fetch(self, ctx: FetchContext) -> Iterable[Resource]: ...
    def detail_fields(self, res: Resource) -> Sequence[ColumnDef]: ...   # 既定は全列
    def detail_tables(self, res: Resource, graph: ResourceGraph) -> Sequence[DetailTable]: ...  # 既定は空
```

重い詳細を持つ種別 (RES-09) は `lazy = True` とし、`enrich(ctx, res) -> dict` を実装する。戻り値は `Resource.extra` に入り、`detail_fields()` と `detail_tables()` から参照する。`extra` が空の間は、遅延取得する項目と表を返さない (未取得を「なし」と見せないため)。リフレッシュするとリソースごと置き換わるので、次に詳細を開いたときに取得し直す。

`DetailTable` は、1 つのリソースの中の繰り返し (セキュリティグループのルールなど) を詳細に表で出すための型で、見出しの i18n キー、列名の i18n キー、整形済みの行を持つ。

後のフェーズで次を足す。

| 追加するもの | 用途 | フェーズ |
| --- | --- | --- |
| `fetch_ids(ctx, ids)` | 変更の前後と部分更新 (RES-10) | 03 |
| `volatile_paths` / `set_like_paths` / `snapshot()` | 正規化 JSON の規則 (RES-11) | 03 |
| `mutator` | 変更定義 ([04-mutation.md](04-mutation.md)) | 03 |

- `FetchContext` は `core` に置くプロトコルで、`client(service)`、`region`、`account_id`、それまでに取得済みのリソース (`loaded(type_id)`) を持つ。実体は `aws` 層にある。
- `fetch_ids()` の既定の実装は `fetch()` の結果を絞り込むだけにし、変更に対応する種別では API のフィルタを使う実装に置き換える。
- `Mutator` の基底クラスと `Plan` / `Operation` は `core.mutator` に置く ([04-mutation.md](04-mutation.md))。`resources` は `core` だけを見ればよい。

登録:

```python
@register
class InstanceAdapter(ResourceAdapter):
    type_id = "ec2.instance"
    ...
```

`resources/__init__.py` の `ADAPTER_MODULES` にモジュール名を並べ、その順に読み込む。実行時の自動探索はしない (何が載るかをコードで追えるようにする)。並び順がサイドバーの順になる。import 文を並べる方式は、整形ツールが順序を並べ替えるため使わない。

### 3.3 列の定義

```python
ColumnDef(
    key="state",
    label="col.state",  # i18n キー
    value="State.Name",  # raw に対する JMESPath、または (Resource, ResourceGraph) -> 値 の関数
    kind="state",  # text | number | bool | datetime | state | ref
    default=True,  # 既定で表示するか
    priority=80,  # 幅が足りないとき、小さいものから縮め、それでも足りなければ隠す
    min_width=6,
    max_width=14,
    truncate="end",  # end | middle | start
)
```

他のリソースの名前を出す列は `ref_column("subnet")` のような補助関数で作る。リレーションをたどり、`名前 (ID)` か ID を返す。未解決なら ID を返す。

関連の数を出す列は `count_column()` で作る。数える相手の種別を取得できていないとき (権限不足など) は、`0` ではなく値なし (`-`) にする。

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
    def resources(self, type_id: str) -> Sequence[Resource]
    def refs(self, key: ResourceKey) -> Mapping[str, Sequence[Ref]]   # 順方向と逆方向をまとめて返す
    def status(self, type_id: str) -> LoadStatus
    def display_name(self, key: ResourceKey) -> str                   # 名前、無ければ ID
    # 組み立て用 (取得ワーカーが使う)
    def add(self, type_id: str, resources: Iterable[Resource]) -> None
    def set_status(self, type_id: str, status: LoadStatus) -> None
    def link(self, relations_for: Callable[[str], Sequence[RelationDef]]) -> None
```

内部は 3 つの索引を持つ: 種別 → ID → リソース、キー → 順方向の `Ref`、キー → 逆方向の `Ref`。リンクは全段階の取得後に 1 回行う。双方の種別が互いを参照する関係 (インスタンスと ENI など) では、順方向と逆方向で同じ相手が得られるので、`refs()` は同じ名前・同じ相手の参照を 1 つにまとめる。参照先の種別が未登録、または実体が無い場合、`Ref.resolved` を偽にして保持する (RES-05)。

変更後の部分更新 (RES-10) は `patched(keys, resources, relations_for)` で行う。`keys` を `resources` で置き換えた新しいグラフを返し (`resources` に無いキーは削除)、元のグラフは変えない。UI は読み取り中のグラフを書き換えられることなく、できあがったものに差し替えられる。リンクは全体を組み直す。関数形式のリレーションは他のリソースにも依存するので部分的な組み直しは誤りやすく、全体でも 500 件で約 0.1 秒で済む。

`LoadStatus` は `state` (`pending` / `loading` / `ok` / `denied` / `error`)、`message`、`count`、`fetched_at` を持つ。

### 3.6 取得

1. レジストリのアダプタを `depends_on` で位相整列し、段階に分ける。
2. 段階ごとに `ThreadPoolExecutor` で `fetch()` を並列実行する。1 種別の中で多数の API 呼び出しが要る場合 (リスナーごとのルール取得など) は、その種別の中に小さな実行器を別に作って並列化する (同じ実行器で待つと、枠を使い切ったときに止まるため)。

取得中に終了したときは、進行中の API 呼び出しを待たない。端末を元に戻してからプロセスを終える。待たずに捨ててよいのは読み取りの呼び出しだけで、変更の実行中 (Phase 03 以降) は終了の操作を受け付けない。
3. 1 種別が終わるたびに、状態と件数を UI に通知する。
4. 依存先が失敗した種別は取得せず、状態を `error` (理由: 依存先の失敗) にする。
5. 全段階の後にリンクし、完成したグラフを UI スレッドに渡す。

ページングは必ず paginator を使う。

### 3.7 正規化 JSON

監査とハッシュ計算に使う。

- 形は `{"id", "properties", "tags", "type"}`。`properties` はアダプタの `snapshot(res)` (既定は `raw`)、`tags` は `Resource.tags`。ELBv2 のようにタグを別の API で得る種別があるので、`raw` ではなく `Resource.tags` を使い、`properties` の最上位の `Tags` と `TagSet` は除く。
- `volatile_paths` の項目を除く。リストの各要素は `[]` で表す (例: `IpPermissions[].IpRanges`)。
- キーを辞書順に並べる。
- `set_like_paths` のリストを、要素の正規化 JSON 文字列の順に並べる。内側のリストから先に並べる。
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

- 複合ビューは、レジストリからビューを作る関数として `views/__init__.py` の `COMPOSITE_VIEWS` に並べる。行の種別が登録されていなければ作らない。
- サイドバーでは、同じ分類の既定のビューの後ろに置く。件数と状態は行の種別のものを出す。
- 関連ジャンプの移動先は、常に既定のビュー。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| グラフの索引、双方向リレーション、未解決参照、`patched()` | 単体 |
| JMESPath と関数形式の列・リレーション | 単体 |
| 位相整列、段階実行、失敗の隔離、依存先失敗の伝播 | 単体 (偽のアダプタ) |
| 正規化の安定性 (入力の順序を変えても同じ出力) | 単体 |
| 各アダプタの取得とリレーション | moto |
| 権限不足の種別が `denied` になること | `Stubber` |

## 5. 決定事項と保留

- 保留: サードパーティ製アダプタの読み込み (エントリポイント)。
- 決定 (2026-12-24、P2-17): リソース数が多いときの警告は出さない。500 件で操作に支障が無いことを実測した ([教訓](../../tasks/phase-02/lessons.md))。
