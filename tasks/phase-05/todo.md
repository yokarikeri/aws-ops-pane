# Phase 05 タスク

計画は [plan.md](plan.md)、書き方は [../README.md](../README.md)。

- [x] **P5-01 ロードマップの変更と仕様**。開発計画書、[10-organization](../../docs/specs/10-organization.md)、フェーズの表
- [x] **P5-02 定義ファイル**。`org/definition.py`、`org/template.yaml`。要件: ORG-01、ORG-13
- [x] **P5-03 現状の取得**。`org/inventory.py`。要件: ORG-02、ORG-11
- [x] **P5-04 計画**。`org/plan.py`。要件: ORG-03、ORG-04、ORG-08、ORG-09、ORG-11
- [x] **P5-05 適用と記録**。`org/executor.py`、`org/journal.py`。要件: ORG-07、ORG-10
- [x] **P5-06 コマンド**。`org/cli.py`。要件: ORG-02、ORG-05、ORG-06、ORG-12
- [x] **P5-07 実環境での計画の確認** (読み取りのみ)
  - 結果 (2026-12-23): 35 手順、阻害要因なし。
- [x] **P5-08 検証環境の適用**。利用者の承認を得てから行う。前提: P5-07
  - 結果 (2026-12-23): 2 回に分けて 35 手順を適用し、すべて成功。適用後の計画は「変更なし」。
- [x] **P5-09 手順書**。`docs/manual-verification.md` の §2 と §3 を `org` コマンドに置き換える
- [x] **P5-11 `org profiles` の出力の見直し**。コピー範囲の明示、並び順、設定済みの除外。要件: ORG-12
- [x] **P5-10 フェーズの締め**。P1-16 の手動確認へ引き継ぐ
  - 結果 (2026-12-23): 検証用アカウントに SSO のプロファイルで入れることを確認。Identity Center の MFA は利用者が「サインインごと (常時オン)」に変更した。
