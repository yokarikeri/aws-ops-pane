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
