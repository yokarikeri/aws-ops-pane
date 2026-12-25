# Phase 07 教訓

次回以降に効く気づきを書く。書き方は [../README.md](../README.md)。

## 2026-12-25 「存在しない」を表すエラーコードは `NotFound` だけではない

- **事象**: 起動テンプレートを ID で読む処理は、存在しない ID を `.NotFound` で見分けていた。実 AWS は、一度も存在しなかった ID に `InvalidLaunchTemplateId.Malformed` を返す。moto は空の一覧を返すので、テストでは分からなかった。
- **原因**: エラーコードを、ほかの EC2 の API からの類推で決めた。
- **対応**: `.Malformed` も「無い」とみなす。AWS Emulator のトレース集は実 AWS で記録されているので、エラーコードを確かめる資料としても使える。ID のフィルタがある API では、フィルタを使う (存在しない ID はエラーにならない)。
- **反映先**: [08-resource-catalog](../../docs/specs/08-resource-catalog.md) (`ec2.launch-template`)

## 2026-12-25 moto の制約 (増えた種別)

- `DescribeVpcEndpoints` の `vpc-endpoint-id` フィルタは未実装。
- `DescribeLaunchTemplates` は、後から `CreateTags` で付けたタグを返さない。`DescribeTags` には出る。
- `ListCertificates` は、鍵の種類の既定の絞り込みをしない。実 AWS は RSA 1024 / 2048 だけを返す。
- ACM のドメイン名は順序が毎回変わる。順序を比べるテストは、ときどき失敗する。
- **反映先**: なし (テストのコメントに書いた)
