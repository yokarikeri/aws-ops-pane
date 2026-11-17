# Phase 01 教訓

次回以降に効く気づきを書く。書き方は [../README.md](../README.md)。恒久的なルールは、フェーズの完了時に `AGENTS.md` か仕様へ移す。

## 2026-11-16 計画時の技術検証で分かったこと

- **事象**: 計画の作成時に、採用予定のスタックを開発機で試した。
- **原因**: —
- **対応**:
  - Python 3.14.10 で全依存が wheel から入る。ドラフトにあった「3.13 を採用」は不要だった。
  - `jmespath` は型スタブを同梱していない。mypy strict には `types-jmespath` が要る。
  - `pytest-asyncio` は `asyncio_default_fixture_loop_scope` を設定しないと警告を出す。
  - DryRun を持つのは EC2 の API だけ (823 操作中 779)。ELBv2 と IAM には無い。
  - `pytest-textual-snapshot` は最新版ではなく 1 つ前の版に解決された。Textual 8 との相性を Phase 02 で確かめる。
- **反映先**: [開発計画書 §5.2](../../docs/development-plan.md)、[09-dev-environment](../../docs/specs/09-dev-environment.md)、[04-mutation](../../docs/specs/04-mutation.md)

## 2026-11-17 ruff は Markdown 内の Python コードブロックも整形する

- **事象**: `ruff format .` が `docs/specs/*.md` のコードブロックを書き換えた (コメントの位置がずれ、擬似コードが崩れた)。
- **原因**: 導入している ruff は、Markdown のコードブロックを整形の対象にする。
- **対応**: `pyproject.toml` の `[tool.ruff]` に `extend-exclude = ["*.md"]` を入れた。
- **反映先**: [09-dev-environment](../../docs/specs/09-dev-environment.md) の `pyproject.toml`

## 2026-11-17 アダプタの読み込み順を import 文で決めてはいけない

- **事象**: `resources/__init__.py` に import を並べて登録順 (= サイドバーの順) を決めたら、整形で名前順に並べ替えられた。
- **原因**: ruff の import 整列 (`I`) が順序を変える。
- **対応**: `ADAPTER_MODULES` のタプルにモジュール名を並べ、`import_module` で順に読み込む形にした。
- **反映先**: [02-resource-graph §3.2](../../docs/specs/02-resource-graph.md)、[設計書 D14](../../docs/design.md)、`AGENTS.md`

## 2026-11-17 Textual で踏んだ点

- **事象**: (1) 画面クラスに `_context` という属性を作ったら、Textual の基底クラスの同名メソッドと衝突した。(2) `Footer` はキーの説明文をそのまま表示するので、i18n キーを説明に書く方式と合わなかった。(3) アプリ全体のキー (`p`、`q` など) がダイアログを開いている間も効いた。
- **原因**: Textual の内部名と仕様。
- **対応**: (1) 属性名を `_aws_context` に変えた。mypy が検出するので、型検査を通していれば気づける。(2) キー案内を自前のウィジェットにした。(3) `App.check_action` で、メイン画面が前面のときだけ有効にした。
- **反映先**: [03-tui-ux §3.2](../../docs/specs/03-tui-ux.md)、[設計書 D13](../../docs/design.md)

## 2026-11-17 テストの書き方で分かったこと

- **事象**: 権限不足の経路を moto と一緒に検証する方法、スレッドワーカーを使う画面のテストの待ち方で試行錯誤した。
- **原因**: —
- **対応**:
  - 権限不足は、`BaseClient._make_api_call` を差し替え、特定の操作だけ `ClientError` を送出して残りは元の実装 (moto) に流すと、他の種別が取得できることまで一度に確かめられる。
  - 画面のテストでは、`app.workers.wait_for_complete()` と `pilot.pause()` を数回繰り返してから検証する (`tests/tui/test_app.py` の `settle`)。ワーカーの完了後に UI 更新が続くため、1 回では足りないことがある。
  - `tests/conftest.py` が `AWS_DEFAULT_REGION` を設定している。起動時のリージョン解決を検証するテストでは、この値が入ることを前提にする。
  - 開発中の画面は、Pilot で操作した後に画面の文字を標準出力へ書き出すと、端末なしで見た目を確かめられる。
- **反映先**: なし (このファイルを参照)

## 2026-11-17 AWS Emulator の互換性チェック (P1-15)

- **事象**: 読み取り系の 20 項目を `aws-emulator` スキルの手順で確認した。18 項目が WILL WORK、`ec2:DescribeNetworkInterfaces` が WILL NOT WORK (FAILING_TRACE)、`ec2:DescribeImages` の `Owners=self` が WILL NOT WORK (UNVERIFIED)。
- **原因**: ENI は、操作そのものを主題にしたトレースが最新リリースで mismatch。自己所有 AMI は、それを主題にしたトレースがトレース集に無い。
- **対応**: 任意の結合テスト層として採用する。対象は WILL WORK の操作に限る。開発機の Emulator (1.0.367) は最新 (1.0.471) より古いので、使う前に更新する (`sudo` が要る)。同じ操作でも呼び出し方 (設定値) が違えば別項目として確認が要る点に注意する。
- **反映先**: [09-dev-environment §3.6](../../docs/specs/09-dev-environment.md)、Phase 02 の P2-18

## 2026-11-17 moto 以外の実装で動かすと、表示の難点が見つかる

- **事象**: 検証用のスクリプトで作ったリソースを AWS Emulator 上で本ツールに表示させたところ、118 桁の端末でサブネットの一覧が読みにくかった。CIDR が `10.80.10…` と途中で切れ、AZ が `us-…` になり、短い列見出しまで `Fre…` と省略されていた。詳細には「Routes」という項目が 2 つあった。
- **原因**: テストのデータは列が少なく値が短いため、列幅の割り当てが厳しくなる場面を通っていなかった。幅が足りないと、優先度の低い列から順に最小幅まで縮む。
- **対応**: CIDR は省略させない (`min_width` を 18 にし、自然幅より広げない規則にした)。AZ は先頭側を省略する。12 桁以下の見出しは省略しない。項目名を「Route entries」に変えた。列が多いときの扱いそのものは、Phase 02 の P2-11 で見直す。
- **反映先**: [03-tui-ux §3.3](../../docs/specs/03-tui-ux.md)、Phase 02 の P2-11

## 2026-11-17 手動確認には、確認用のリソースが要る

- **事象**: 手動確認を依頼したが、利用者の環境はリソースを片付けた直後で、手順 3 以降を確認できなかった。
- **原因**: 手順が「すでにリソースがあること」を前提にしていた。
- **対応**: 検証用のアカウントとリソースを作る手順とスクリプトを用意した ([docs/manual-verification.md](../../docs/manual-verification.md))。各フェーズの手動確認には、確認に使うリソースの用意と、手順ごとの期待する結果を含める。
- **反映先**: [docs/manual-verification.md](../../docs/manual-verification.md)、Phase 02 の P2-20
