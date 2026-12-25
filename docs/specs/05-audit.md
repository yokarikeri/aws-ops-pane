# 05. 記録 (`AUD`)

## 1. 目的

本ツールによる変更について、いつ、誰が、どのコンテキストで、何を、どう変えたかを、変更前後の状態とともに残す。履歴と差分はローカルの Git で見られるようにする。

ドリフト検知や継続的な構成監視は対象外。記録するのは本ツールが行った変更だけである。

## 2. 要件

| ID | 内容 | 受け入れ基準 | フェーズ |
| --- | --- | --- | --- |
| AUD-01 | 記録先を指定できる | 設定かコマンドライン引数でディレクトリを指定できる。無ければ既定の場所を使う | 03 |
| AUD-02 | リポジトリの用意 | 記録先が Git リポジトリの中になければ `git init` する。既存リポジトリの中なら、そのリポジトリにコミットする | 03 |
| AUD-03 | 変更前後のスナップショット | 変更の対象と影響範囲のリソースについて、適用前と適用後の正規化 JSON を保存する | 03 |
| AUD-04 | 変更記録 | 変更 ID、日時、コンテキスト、呼び出し元、対象、適用した変更ドキュメント、計画、操作ごとの結果を保存する | 03 |
| AUD-05 | 1 変更 2 コミット | 適用前に 1 回、適用後に 1 回コミットする。適用前のコミットに失敗したら変更を行わない | 03 |
| AUD-06 | 失敗も記録する | 適用が失敗または途中で止まった場合も、実際の適用後状態と結果を記録する | 03 |
| AUD-07 | 他のファイルを巻き込まない | コミットに含めるのは本ツールが書いたパスだけ。同じリポジトリで他のファイルがステージされていても含めない | 03 |
| AUD-08 | 中断からの回復 | 適用中に異常終了した記録を次回起動時に検出し、利用者に知らせて、現状を取得して記録を完結できる | 03 |
| AUD-09 | 多重起動への対処 | 同じ記録先に対する同時の書き込みを防ぐ | 03 |
| AUD-10 | タイムゾーン | ファイル内の時刻は UTC。コミットの日時とメッセージの時刻表示は設定のタイムゾーンに従う | 03 |
| AUD-11 | 外部へ送らない | リモートへの push を行わない | 03 |
| AUD-12 | 秘匿値を含めない | スナップショットの取得で秘匿値を返す API を呼ばない | 03 |
| AUD-13 | 記録を無効にできない既定 | 記録は既定で有効。無効にするには設定で明示する必要があり、無効の間は画面に表示する | 03 |
| AUD-14 | 履歴の参照 | 変更記録を新しい順 (`started_at` の順。同じ秒の変更も正しく並ぶ) に一覧し、内容と差分を確認できる | 04 |

## 3. 設計

### 3.1 ディレクトリ構成

```text
<audit_dir>/
  README.md                                        # このディレクトリの説明 (初回に生成)
  state/
    <account_id>/<region>/<type_id>/<id>.json      # リソースごとの最新の既知状態
    <account_id>/global/<type_id>/<id>.json        # IAM などグローバルなもの
  changes/
    <YYYY>/<MM>/<change_id>/
      change.yaml                                  # 変更記録 (メタデータと結果)
      request.yaml                                 # 適用した変更ドキュメント (再現実行に使う)
      before/<type_id>/<id>.json                   # 適用前のスナップショット
      after/<type_id>/<id>.json                    # 適用後のスナップショット
```

- `change_id` は `YYYYMMDDTHHMMSSZ-<4 桁の 16 進数>` (例: `20261116T021500Z-7f3a`)。時刻は UTC。
- ファイル名に使えない文字を含む ID (ARN の `/` や `:`) は `_` に置き換え、末尾に元の ID のハッシュ 8 桁を付ける (`a+b` と `a=b` のような別の ID が同じ名前になるのを防ぐ)。元の ID は JSON の中と `change.yaml` に残る。
- 記録先を初めて使うときに、`README.md` と、ロックファイルを除く `.gitignore` を書く。
- `state/` は Git の差分で変化を追うためのもの。`git log -p -- state/<…>/<id>.json` でそのリソースの履歴が見える。
- `changes/` は 1 回の変更を単体で読めるようにするためのもの。作成後は書き換えない。
- 既定の `audit_dir` は `~/.local/share/aws-ops-pane/audit`。

### 3.2 `change.yaml`

```yaml
schema: aws-ops-pane.change/v1
change_id: 20261116T021500Z-7f3a
status: success                 # pending | success | failed | partial | interrupted
after: captured                 # captured | unavailable (適用後の状態を取得できなかった)
started_at: "2026-11-16T02:15:00Z"
finished_at: "2026-11-16T02:15:04Z"
tool_version: 0.3.0
context:
  profile: dev-admin
  account_id: "123456789012"
  region: ap-northeast-1
  caller_arn: arn:aws:sts::123456789012:assumed-role/Admin/alice
kind: ec2.security-group
action: update
target: sg-0123456789abcdef0
target_name: web-sg
scope:
  - ec2.security-group/sg-0123456789abcdef0
operations:
  - index: 1
    service: ec2
    api: AuthorizeSecurityGroupIngress
    params: { GroupId: sg-0123456789abcdef0, IpPermissions: [...] }
    precheck: dry-run-ok        # dry-run-ok | params-ok | skipped
    result: success             # success | failed | running | unknown | not-run
    request_id: 1a2b3c4d-…
    error: null
```

### 3.3 2 段階の記録

```text
begin(change)
  1. ロックを取る
  2. scope のリソースを再取得し、before/ と state/ に書く
  3. change.yaml (status: pending) と request.yaml を書く
  4. コミット A  "pre(<kind>): <action> <target>"
     -> 失敗したら例外。呼び出し側は変更を行わない
[AWS への変更を実行。1 操作ごとに change.yaml の result を書き換える (コミットはしない)]
complete(change, results)
  5. scope のリソースを再取得し、after/ と state/ に書く (削除されたリソースは state/ から消す)
  6. change.yaml を結果で更新する
  7. コミット B  "apply(<kind>): <action> <target> [<status>]"
  8. ロックを放す
```

この形にする理由:

- コミット A の差分は「前回の記録以降に、本ツールの外で起きた変化」を表す。コミット B の差分は「今回の変更」だけを表す。両者が混ざらない。
- 適用中に異常終了しても、コミット A と `status: pending` が残る。操作の直前に `running`、直後に結果を書くので、どこまで進んだかも分かる。
- コミット A に失敗したら、書いたファイルを元に戻す。残すと、次回起動時に中断した変更と区別できない。
- 適用後の再取得に失敗した場合 (認証の期限切れなど) も、結果は記録する。`after/` は書かず、`after: unavailable` とする。
- コミット B に失敗した場合 (ディスクや Git の問題)、ファイルは残し、警告を出す。次回起動時に未コミットの記録を検出してコミットをやり直す。

### 3.4 コミット

メッセージの例:

```text
apply(ec2.security-group): update sg-0123456789abcdef0 (web-sg) [success]

Change-Id: 20261116T021500Z-7f3a
Profile: dev-admin
Account: 123456789012
Region: ap-northeast-1
Caller: arn:aws:sts::123456789012:assumed-role/Admin/alice
Time: 2026-11-16 11:15:04 JST
Operations: 2 (ec2:AuthorizeSecurityGroupIngress, ec2:CreateTags)
```

- Git は `subprocess` で `git -C <repo>` を呼ぶ。`shell=True` は使わない。
- コミットは `git add -- <paths>` の後、`git commit -m <msg> -- <paths>` とパスを明示する。これにより、他のステージ済みファイルを含めない (AUD-07)。
- 作者は利用者の Git 設定に従う。未設定なら `-c user.name=aws-ops-pane -c user.email=aws-ops-pane@localhost` を付ける。
- コミットの日時は、環境変数 `GIT_AUTHOR_DATE` と `GIT_COMMITTER_DATE` に設定のタイムゾーンのオフセット付きで渡す (AUD-10)。
- 利用者のフックは実行しない (`-c core.hooksPath=/dev/null`)。`--no-verify` では `post-commit` などが動くため。署名の設定は利用者のものに従う。
- `GIT_DIR` や `GIT_INDEX_FILE` など、対象のリポジトリを変える環境変数は渡さない。Git のフックから起動されたときに、別のリポジトリへ書かないため。
- 記録先が `.gitignore` で無視されていたら、コミットは失敗し、変更は行わない。強制的には追加しない。
- push、pull、リモートの設定は行わない。

### 3.5 ロック

`<audit_dir>/.lock` に `fcntl.flock` で排他ロックを取る。取れなければ、他のインスタンスが変更中である旨を表示して変更を始めない。

### 3.6 中断からの回復

起動時に `changes/` から `status: pending` の記録を探す。見つかったら通知し、利用者が選ぶと次を行う。

0. 接続のたびに `pending` を探し、見つかったら、現在の状態で完結するかを尋ねる。断ると、その起動中は再び尋ねない。
1. `scope` のリソースを現在のコンテキストで再取得する (アカウントかリージョンが記録と違えば行わず、切り替えを促す)。
2. `after/` と `state/` を書き、`status: interrupted` に更新してコミットする。

`operations` の結果は記録済みのものを残す。`running` のままの操作は、AWS に届いたか分からないので `unknown` にする。ロックを取れない間は、別のインスタンスが実行中の変更かもしれないので、中断とはみなさない。

### 3.7 スナップショットの内容

- アダプタの正規化 JSON ([RES-11](02-resource-graph.md)) をそのまま書く。
- 遅延取得する詳細のうち、変更の対象になるもの (例: ターゲットグループの登録ターゲット) は、ミューテータの `scope()` と対応するアダプタの `fetch_ids()` が含める。
- 作成では `before/` が空、削除では `after/` が空になる。

### 3.8 履歴の参照

- 一覧は `changes/` のファイルから作る。Git の履歴は読まないので、コミットに失敗した記録も出る。
- 差分は `before/` と `after/` の正規化 JSON から作る。`after: unavailable` の記録では、差分を出さずにその旨を示す。
- 読めない記録があっても残りを表示し、読めなかった件数を知らせる。

### 3.9 作成と削除の記録

- 作成では、適用前の時点で対象が無い。`change.yaml` の `target` は空、`scope` は 0 件で始め、`before/` は作らない。リソースができた時点で ID を書き足すので、途中で止まっても何を作ったかが残る。
- 削除では `after/` に対象が無く、`state/` のファイルも消える。最後の状態は `before/` と履歴に残る。

## 4. テスト観点

| 対象 | 層 |
| --- | --- |
| ディレクトリ構成、ファイル名の置き換え、`change.yaml` の内容 | 単体 (一時ディレクトリ) |
| `git init` と既存リポジトリ配下の判定 | 単体 (実際の `git` を一時ディレクトリで実行) |
| 他のステージ済みファイルを含めないこと | 単体 |
| コミット A の失敗で変更が行われないこと | 単体 (Git を失敗させる) |
| 失敗・部分失敗の記録 | 単体 + `Stubber` |
| `pending` の検出と回復 | 単体 |
| ロックの競合 | 単体 (2 つのプロセス) |
| コミット日時のタイムゾーン | 単体 |

## 5. 決定事項と保留

- 決定: 既定の記録先は `${XDG_DATA_HOME:-~/.local/share}/aws-ops-pane/audit` (設定で変更可)。
- 決定: 古い変更記録の整理 (圧縮や削除) は行わない。
- 決定: チームで記録を共有する運用 (リモートへの push) は利用者の手作業とし、ツールは関与しない。
