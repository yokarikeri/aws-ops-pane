# 04. 変更 (`MUT`)

## 1. 目的

リソースの変更を、人が読み書きしやすい YAML で宣言し、検証と確認を通ったものだけを適用する。適用した内容は後から調整して再実行できる。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| MUT-01 | 更新用テンプレートの生成 | 現在の状態を YAML にし、項目の説明をコメントで付け、変更できない項目に `[READ-ONLY]` を付ける | 03 |
| MUT-02 | 新規作成用テンプレートの生成 | 必須項目、既定値、制約をコメントで示した YAML を生成する | 04 |
| MUT-03 | 外部エディタでの編集 | TUI をサスペンドし、`$VISUAL`、`$EDITOR`、`vi` の順で決めたエディタを起動する。`code --wait` のような引数付きの指定も動く | 03 |
| MUT-04 | ゲート 1: 構文とスキーマ | YAML の構文、スキーマ (未知の項目は拒否)、読み取り専用項目と対象が書き換えられていないことを検証する。エラーは項目の位置と理由を示す | 03 |
| MUT-05 | エラー付きの再編集 | ゲート 1・2 の失敗時に、再編集か中止を選べる。再編集ではエラーをファイル冒頭のコメントとして埋め込み、利用者の編集内容は保つ | 03 |
| MUT-06 | ゲート 2: 同時変更の検知 | 適用直前に対象を再取得し、テンプレート生成時の状態ハッシュと違えば適用しない。最新の状態でテンプレートを作り直せる | 03 |
| MUT-07 | ゲート 2: 意味検証と計画 | 参照先の存在などを検証し、API 呼び出しの計画を作る。変更が無ければ「変更なし」として終了する | 03 |
| MUT-08 | ゲート 2: 事前検証 | すべての操作でパラメータをローカル検証する。DryRun に対応する操作は DryRun を実行する。操作ごとに検証レベルを表示する | 03 |
| MUT-09 | ゲート 2: プレビュー | 変更前後の差分、実行する API の一覧、検証結果を 1 画面で確認できる | 03 |
| MUT-10 | ゲート 3: 最終確認 | プロファイル、アカウント ID、リージョン、対象を再掲して確認を求める。破壊的な操作と保護プロファイルでは、対象の ID の入力を求める | 03 |
| MUT-11 | 実行と部分失敗 | 計画を順に実行し、失敗したらそこで止める。成功した操作、失敗した操作、未実行の操作を表示する | 03 |
| MUT-12 | 記録との連携 | 適用前の記録に失敗したら変更しない。成功・失敗にかかわらず適用後の実状態を記録する ([05-audit.md](05-audit.md)) | 03 |
| MUT-13 | 読み取り専用モード | 読み取り専用のコンテキストでは、変更の流れに入れない | 03 |
| MUT-14 | 下書きの退避 | 中止したとき、編集中の YAML を状態ディレクトリに保存し、場所を表示する | 03 |
| MUT-15 | アクション | 起動・停止のような、編集を要しない操作も同じゲート 2・3 と記録を通す | 04 |
| MUT-16 | 再現実行 | 変更記録から変更ドキュメントを呼び出し、対象を選び直して編集し、同じ流れで適用できる。その変更が触れていない部分は、選んだ対象の現在の値のまま残る | 04 |
| MUT-17 | 非対話の実行 | `aws-ops-pane plan -f <file>` と `apply -f <file>` で、画面なしに計画の表示と適用ができる | 04 |

## 3. 設計

### 3.1 変更ドキュメント

```yaml
# aws-ops-pane change document
# Edit the "spec" section, then save and quit. Lines marked [READ-ONLY] must not be changed.
apiVersion: aws-ops-pane/v1
kind: ec2.security-group
action: update                      # [READ-ONLY]
target:                             # [READ-ONLY]
  id: sg-0123456789abcdef0
  account_id: "123456789012"
  region: ap-northeast-1
  fingerprint: "sha256:9f2c…"       # state when this template was generated
spec:
  group_name: web-sg                # [READ-ONLY]
  description: Web servers          # [READ-ONLY] cannot be changed after creation
  vpc_id: vpc-0abc1234              # [READ-ONLY]
  ingress:
    - protocol: tcp                 # tcp | udp | icmp | icmpv6 | all
      ports: 443                    # 443 | 8000-8080 | all
      source: 0.0.0.0/0             # CIDR | sg-… | pl-… | <account>/sg-…
      description: HTTPS from anywhere
  egress:
    - protocol: all
      ports: all
      destination: 0.0.0.0/0
  tags:
    Name: web-sg
```

- `spec` は種別ごとの Pydantic モデルで、人が読み書きしやすい形にする。AWS API のパラメータをそのまま並べない。
- `spec` は「あるべき状態」を書く。同じドキュメントを再適用すると、現在の状態との差だけが計画になる。
- `action` は `create` / `update` / `delete`、および種別固有のアクション (`start`、`stop` など)。
- `create` では `target.id` と `fingerprint` を持たない。
- コメントと項目の説明は i18n カタログから引く ([06-i18n-timezone.md](06-i18n-timezone.md))。
- 種別ごとの `spec` の確定形は[リソースカタログ §4.1](08-resource-catalog.md) に書く。
- **YAML のスカラーは、すべて文字列として読む。** 型の変換は Pydantic が行う。YAML の型推論に任せると、`443` が数値、`on` が真偽値、`012345678901` が 8 進数になり、タグの値が書いたとおりにならない。値が無い項目 (`description:`) は空文字列、一覧と対応表の項目 (`tags:`) では「1 つも無い」とする。項目そのものを消した場合はエラーにする (全件の削除と取り違えないため)。
- 状態ハッシュは、`fetch_ids()` で取り直した結果から計算する。一覧の取得結果は使わない (IAM ロールのタグのように、一覧に含まれない項目があるため)。

### 3.2 ミューテータ

基底クラスと計画の型は `core.mutator` に置く。ミューテータの実体は `resources` にあり、`resources` は `mutation` を import できないためである。`core.mutator` は AWS にも画面にも依存しない。

```python
class Mutator[SpecT: Spec](ABC):
    spec_model: ClassVar[type[Spec]]
    actions: ClassVar[frozenset[str]]  # {"update", "create", "delete", "start", ...}

    def to_spec(self, res: Resource, graph: ResourceGraph) -> SpecT: ...
    def notes(self, res: Resource) -> Mapping[str, Sequence[str]]: ...  # 項目のコメントに足す行
    def resolve(self, current: Resource | None, new: SpecT, graph: ResourceGraph) -> SpecT: ...  # 省略と表記の揺れを補う
    def validate(self, old: SpecT, new: SpecT, graph: ResourceGraph) -> Sequence[Issue]: ...
    def plan(self, action: str, current: Resource, old: SpecT, new: SpecT) -> Plan: ...
    def reached(self, desired: SpecT, actual: SpecT) -> bool: ...  # 変更が読み取りに現れたか
    # 編集を要しない操作 (delete、start など)
    def check(self, action: str, current: Resource, graph: ResourceGraph) -> Sequence[Issue]: ...
    def acted(self, action: str, res: Resource) -> bool: ...  # 操作が読み取りに現れたか
    # 作成
    def blank(self, near: Resource | None, graph: ResourceGraph) -> SpecT: ...  # テンプレートの初期値
    def new_name(self, new: SpecT) -> str: ...
    def plan_create(self, new: SpecT) -> Plan: ...

    def scope(self, current: Resource, plan: Plan) -> Sequence[ResourceKey]: ...


@dataclass(frozen=True)
class Operation:
    service: str  # "ec2"
    api: str  # "AuthorizeSecurityGroupIngress"
    params: Mapping[str, Any]
    summary: str  # i18n 済みの 1 行の説明
    destructive: bool = False
    creates: str = ""  # 作成する操作だけ。応答の中の ID の位置 (JMESPath)


@dataclass(frozen=True)
class Plan:
    operations: tuple[Operation, ...]
```

- 作成の計画では、最初の操作の `creates` が、応答のどこに新しい ID があるかを示す。後の操作は、ID の代わりに `CREATED` を書く。実行時に本物の ID へ置き換える。1 つの計画で作るリソースは 1 つに限る。
- `blank()` の `near` は、一覧で選んでいるリソース。同じ VPC に作る、といった初期値に使う。
- `plan()` は元の応答 (`current`) も受け取る。AWS の表記のまま送り返す必要がある変更があるため。
- spec モデルは `core.mutator.Spec` を継承する (`extra="forbid"`)。項目には `Annotated` で `SpecField` (説明の i18n キー、読み取り専用か) を付ける。
- 読み取り専用は「作成後は変えられない」という意味で、作成では入力を求める項目になる。
- 読み取り専用の項目はフィールドのメタデータで示し、共通基盤が元の値との一致を検証する。
- `plan()` は操作の順序に責任を持つ。接続を切らさない順にする (例: ルールは追加してから削除)。
- `scope()` は前後のスナップショットを取る対象を返す。対象そのものに加えて、影響を受ける別のリソースがあれば含める。
- タグの編集は共通部品 (`TagsMutatorMixin`) にし、タグを持つ全種別で使い回す。

### 3.3 ゲートの流れ

```text
[テンプレート生成] -> [エディタ] -> ゲート 1 -> ゲート 2 -> ゲート 3 -> [記録開始] -> [実行] -> [記録完了]
                          ^            |           |
                          +-- 再編集 --+-----------+     (中止ならいつでも下書きを退避して終了)
```

**ゲート 1 (構文とスキーマ)**

1. ruamel.yaml で解析する (構文エラーは行と列を示す)。
2. `apiVersion`、`kind`、`action`、`target` がテンプレートと同じであること。
3. spec を Pydantic で検証する。
4. 読み取り専用項目が元の値と同じであること。

**ゲート 2 (計画と事前検証)**

1. 対象を `fetch_ids()` で再取得し、状態ハッシュを `target.fingerprint` と比べる。違えば止める (MUT-06)。
2. `resolve()` で省略された値を補い、`validate()` を呼ぶ。`Issue` に `error` があれば止める。`warning` はプレビューに表示する。
3. `plan()` を呼ぶ。操作が 0 件なら「変更なし」で終了する。
4. 各操作のパラメータを botocore のサービスモデルでローカル検証する (`botocore.validate.validate_parameters`)。
5. DryRun に対応する操作は `DryRun=True` で呼ぶ。エラーコード `DryRunOperation` は成功、それ以外は失敗として扱う。
6. DryRun に対応しない操作は、`iam:SimulatePrincipalPolicy` で許可されているかを調べる。対象の ARN と、操作と同名の IAM アクションを渡す。権限が無いなどで呼べないとき、条件キーの値が足りず判断できないときは、何も言わずに `PARAMS OK` のままにする。
7. プレビューを表示する。

`create` では 1 を行わない (対象がまだ無い)。`delete` と種別固有のアクションはエディタとゲート 1 を通さず、2 で `check()` を呼ぶ。差分は、`create` では全項目の追加、`delete` では全項目の削除として示し、アクションでは出さない。

適用の直前にも、状態ハッシュをもう一度比べる。プレビューを開いたまま時間が経つことがあるため。

操作ごとの検証レベル:

| 表示 | 意味 |
| --- | --- |
| `DRY-RUN OK` | AWS が DryRun を受理した (主に権限の確認。成功の保証ではない) |
| `PARAMS OK` | ローカルのパラメータ検証のみ。この API に DryRun は無い |
| `POLICY OK` | DryRun の無い API で、パラメータ検証に加えて、IAM のポリシーシミュレーションでも許可された |
| `POLICY DENIED` | シミュレーションで拒否された。シミュレーションは誤ることがあるので、警告に留めて適用は止めない |
| `FAILED` | パラメータ検証か DryRun が失敗した。適用できない |
| `SKIPPED` | 前の操作の結果に依存するため DryRun できない (作成したリソースの ID を使う操作)。パラメータはローカルで検証する |

DryRun に対応するかは、サービスモデルの入力に `DryRun` があるかで自動判定する。botocore 1.44.3 では EC2 の 823 操作中 779 が対応し、ELBv2 と IAM は対応しない。

**ゲート 3 (最終確認)**

- プロファイル、アカウント ID、リージョン、対象、操作数を表示する。
- `destructive` は、記録から元に戻せない操作 (リソースの削除など) に付ける。タグ、ルール、ターゲットの取り外しは、やり直せるので付けない。
- 通常は確認の選択のみ。`destructive` な操作を含む場合と保護プロファイルでは、対象の ID (作成では名前) の入力が一致したときだけ進める。ID が ARN の種別では、代わりに名前を、名前が無ければ ARN の最後の部分を入力する。

### 3.4 差分の表示

変更前後の spec を同じ規則で YAML にし、統一形式の差分 (`difflib.unified_diff`) を色付きで表示する。その下に計画を番号付きで並べる。

```text
--- current
+++ desired
@@ ingress @@
+  - protocol: tcp
+    ports: 8443
+    source: 10.0.0.0/16

Plan (2 operations)
 1. ec2:AuthorizeSecurityGroupIngress   add tcp/8443 from 10.0.0.0/16      DRY-RUN OK
 2. ec2:CreateTags                      set tag Owner=platform             DRY-RUN OK
```

### 3.5 再編集時のエラー表示

```yaml
# ==== aws-ops-pane: VALIDATION ERRORS (removed automatically) ====
# [1] line 14: spec.ingress[0].ports: must be all, a port, or a range like 8000-8080
# [2] spec.tags.Name: [READ-ONLY] value must not be changed
# ==== aws-ops-pane: end ====
```

- ブロックはファイルの先頭に置く。次の解析では単なるコメントとして無視され、再生成時に置き換える。
- 行番号は、ブロックを含めたファイルの行を指す。ruamel.yaml が持つ位置情報から、Pydantic のエラー位置に対応する行を引く。引けない場合は省く。

### 3.6 エディタの起動

- コマンドは、設定の `editor.command`、`$VISUAL`、`$EDITOR`、`vi` の順で決め、`shlex.split` で分割する。
- 編集用ファイルは、下書きのディレクトリ (0700) に 0600 で作り、その場で編集する。異常終了しても内容が失われない。名前は `<日時>-<kind>-<id>.yaml` とし、エディタの構文強調が効くようにする。適用するか、内容を変えずに終えたら消し、中止したら残して場所を表示する (MUT-14)。
- `code` のように、待たせる引数 (`--wait`) が無いとすぐ終わるエディタは、`doctor` で指摘する。
- `App.suspend()` の中で起動し、終了を待つ。終了コードが 0 以外なら中止として扱う。
- 保存せずに終了した場合 (内容がテンプレートと同じ) は「変更なし」で終了する。

### 3.7 実行

- `ClientFactory` からクライアントを得て、`botocore.xform_name(api)` で得たメソッドを `params` で呼ぶ。
- 1 操作ごとに結果 (成功、エラーコード、メッセージ、リクエスト ID) を記録する。
- 応答が無いまま切れた操作 (読み取りタイムアウトなど) は、効いたかどうか分からないので `unknown` と記録し、失敗と同じく止める。
- AWS の読み取りは結果整合なので、全成功のときは、対象に変更が現れる (`reached()`) まで最大約 5 秒待ってから適用後の状態を記録する。
- 作成したばかりのリソースは、AWS の別の部分にまだ知られていないことがある。その ID を使う操作が「見つからない」で失敗したときだけ、1 秒おきに 4 回までやり直す。
- 失敗したら残りを実行しない。結果は、全成功なら `success`、1 つも成功していなければ `failed`、途中まで成功していれば `partial`。
- 自動のロールバックはしない。途中で止まった状態を記録と画面で明示し、利用者が現状から再編集できるようにする。
- 完了後、`scope()` のキーを再取得してグラフに反映する ([RES-10](02-resource-graph.md))。

### 3.8 再現実行

- 変更記録には、適用した変更ドキュメント (`request.yaml`) を保存する。
- 履歴画面で記録を選び「再利用」すると、その変更を元に新しい変更ドキュメントを作る。対象は、元と同じリソースか、同じ種別の別のリソースを選ぶ。`target` と `fingerprint` は現在の状態で付け直す。
- 更新の記録では、`spec` 全体ではなく、**その変更で変わった部分だけ**を、選んだ対象の現在の状態に重ねる。変わった部分は、記録の `before/` から作った spec と `request.yaml` の spec の差で決める。同じリソースに再利用するときも同じで、その後に加えられた別の変更を巻き戻さない。
  - タグはキーごと、ルール・ルート・ターゲットは 1 件ごとに重ねる。同じものとみなす項目は `SpecField.item_key` で宣言する (セキュリティグループのルールなら、プロトコル、ポート、送信元)。説明だけが違うルールは同じルールとみなす。
  - 追加した項目が対象に既にあれば、そのまま残す。記録の側に書かれていた値だけを上書きする。
  - 編集した項目 (説明の変更など) が対象に無ければ、足さずに省き、その旨をコメントで示す。説明を変えただけの記録から、ポートを開けることがないようにするため。
  - 優先度、リスナールールの条件とアクション、Elastic IP の関連付け先は、変わっていれば全体を置き換える。
  - `before/` が読めない記録は再利用できない。
- 作成の記録では、対象を選ばず `spec` 全体を初期値にする。
- 削除や停止などの記録は `spec` を使わず、選んだ対象への同じ操作として、確認から始める。
- 以後は通常の流れ (エディタ → ゲート 1 - 3) を通る。現在の状態と同じ部分は計画に現れない。
- 履歴の「再利用」が差分を重ねるのに対し、下の `plan -f` / `apply -f` は、ファイルの `spec` を「あるべき状態」の全体として扱う。ファイルに無い項目は現在の値のままにするが、書かれている項目は、ルールやタグの一覧も含めてその内容に置き換える。
- `plan -f` / `apply -f` は同じパイプラインを画面なしで実行する。`apply` は既定で確認を求め、`--yes` で省略できる。ただし保護プロファイルでは `--yes` を受け付けない。
  - ファイルは変更ドキュメントの形であればよく、手で書いてもよい。`fingerprint` は無視し、現在の状態から計画を作り直す。同じファイルを 2 度適用すると「変更なし」になる。
  - アカウントが一致しなければ止める。リージョンはファイルの値を使い、`--region` が違えばエラーにする。
  - プロファイルは `--profile` か `AWS_PROFILE` で明示する。TUI が覚えているプロファイルは使わない (`org` と同じ)。
  - 破壊的な操作と保護プロファイルでは、確認で対象の ID の入力を求める。入力できない環境では、確認されなかったものとして扱う。
  - 終了コードは、成功か変更なしなら 0、失敗・拒否・未確認なら 1、引数や設定、ファイルの誤りなら 2。
  - 計画と結果は標準出力へ、進行状況とエラーは標準エラーへ出す。

### 3.9 最初に対応する変更 (Phase 03)

| 対象 | 内容 | 主な API |
| --- | --- | --- |
| タグ (タグを持つ全種別) | 追加、変更、削除 | `ec2:CreateTags` / `DeleteTags`、`elasticloadbalancing:AddTags` / `RemoveTags`、`iam:TagRole` / `UntagRole` など |
| セキュリティグループ | インバウンド・アウトバウンドのルールの追加、削除、説明の変更 | `ec2:AuthorizeSecurityGroupIngress` / `Egress`、`RevokeSecurityGroupIngress` / `Egress`、`UpdateSecurityGroupRuleDescriptionsIngress` / `Egress` |
| ターゲットグループ | ターゲットの登録、解除 | `elasticloadbalancing:RegisterTargets` / `DeregisterTargets` |

Phase 04 以降の対象は [リソースカタログ](08-resource-catalog.md) の変更可否の表に従う。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| テンプレートの生成と解析の往復、コメントの付与、読み取り専用の検証 | 単体 |
| ゲート 1 のエラー位置、エラーブロックの埋め込みと除去 | 単体 |
| 状態ハッシュの不一致で止まること | 単体 + moto |
| 計画の順序、変更なしの検知 | 単体 (ミューテータごと) |
| DryRun 応答の解釈 (`DryRunOperation`、`UnauthorizedOperation`) | `Stubber` |
| 実行と部分失敗 (2 番目の操作で失敗させる) | `Stubber` |
| 編集 → 検証 → 確認 → 適用の一連 | Pilot (エディタは差し替え) + moto |
| 入力式の確認が ID の不一致で進まないこと | Pilot |

## 5. 決定事項と保留

- 保留: 状態が変わっていたときに、利用者の編集を最新の状態へ自動で引き継ぐ機能 (3 方向マージ)。当面はテンプレートの作り直しのみ。
- 決定: DryRun の無い API では `iam:SimulatePrincipalPolicy` で権限を事前確認する (2026-12-24)。SCP による拒否も分かり、追加の呼び出しは 2 回で済む。呼び出し元が引き受けたロールなら、ロールの ARN を `GetRole` で引く必要がある (STS の ARN は受け付けない)。
- 決定 (2026-12-24、P4-01): 作成系の計画では、`Operation.creates` で新しい ID を取り出し、後の操作の `CREATED` を置き換える (§3.2)。作るリソースを 1 つに限れば、これで足りる。
- 決定: セキュリティグループのルール ID を利用者に意識させない。変更ドキュメントにルール ID を出さず、ルールは内容 (プロトコル、ポート、送信元) で識別する。ルール ID を直接扱う用途は AWS CLI の領分とする。内部の実装でルール ID を使うことは妨げない。
