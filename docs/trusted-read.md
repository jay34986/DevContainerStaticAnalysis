# SF-06D-2 読み取りと証拠発行の成立範囲

2026-12-13 UTC、#235 → #218 / #204。現段階で使うのは候補の絞り込みと欠損報告まで。
PR #234 の独立 VM と App の推奨は見直した。発行元を認証できないため、肯定的なマージ推奨も保留。
6ゲートと最終不許可を維持し、保護や鍵を変更していない。

## 実測と再現

public、個人所有、ID 971908696、既定 main、develop は 8cea6f3e967f27a336c8a15ddb873fdc5d200885。
GitHub 接続で #198、#204、#218、#235、#236、#207、#232 と repository を確認。
以下は別途、作業枝限定 push の ubuntu-24.04 で行った。PR 本文や対象ファイルはデータとしてのみ扱った。

- [初回](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49095945711)
  は180 GET、56.105秒、15件完走。別の ZIP 取得は失敗。
  urllib の NoRedirect が HTTPError より先に ReviewError を送出し、既存 mock では再現できなかった。
  JSON は引き続き転送拒否。ZIP は初回302だけを検査して許可済み HTTPS ホストへ認証なしで再要求する。
- [修正確認](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49096178695)
  は180 GET、40.188秒、6 ZIP 一致。旧版では初回同様、候補外のレビュー・CI を数えていない。
- [拡張計測](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49096311077)
  の job 151024000174、作業枝 81e742ce7db15ede227021edefbf6d9e91197604、ログ区間約65秒。
  job 専用 GITHUB_TOKEN の Actions、Checks、Contents、PullRequests、Metadata はログですべて read。
  ジョブの発火者と token の主体は別。installation ID、実行ホストの独立認証は未取得。
  210 GET、59.260秒、最終 JSON 応答の枠5000、残4723。レビュー0、対象 head の PR Validation なし15。
  この条件では対象の通常 CI 成果物も未観測。他の workflow の有無は推定しない。
  develop 向け同一 repo の open Dependabot 15件すべて human_review、全件 base 不一致、候補0、追加診断0。
  期限超過・再試行なし。新規取得時は古い報告を破棄する。
- 同 job で過去の通常 run 49076873405、比較 run 49076873442 を固定して追加10 API GET とストレージ転送6回。
  4.565秒、SHA-256 計約7.4 ms、計15,083,233 bytes。各 ZIP の取得バイトと API digest が一致。
  残4686は最後の一覧応答時点。枠の差は他の利用もあり呼出数に使わない。
  [公式の標準枠](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
  は通常1000件/時/repo。今回のヘッダー値を契約枠とせず、並行収集・自動連打を避ける。

| #233 取得対象 | ID | bytes |
| --- | --- | ---: |
| 通常 | 16660313864 | 1684209 |
| amd64 base | 16660099647 | 1687203 |
| amd64 merge | 16660059925 | 1686944 |
| arm64 base | 16660736617 | 1687610 |
| arm64 merge | 16660965285 | 1687457 |
| 比較 | 16660438997 | 6649810 |

提出版は push 起動を除去。所有者が既定枝への掲載を別途判断後、Actions の Read-only feasibility で
develop を選択する。過去対照は保存期限内だけ historical を有効にする。期限切れ時は失敗で止める。
同じ環境で Python 3 と PyYAML を確認し、job token を GITHUB_TOKEN に限定して
`python3 -B -m scripts.read_probe` を実行。実測は runner 同梱依存を使い、配備版 dispatch は未実行。
発行用には依存を再審査してハッシュ固定する。Secrets・外部鍵・共有キャッシュ・出力 ZIP は不要。

Reader は既存 REST クライアントの取得を上流タグまで計数。認証必須で匿名相当枠も拒否する。
401/403/429・通信断は部分診断を残す通常経路を抜けて停止。10件単位で Link の次ページ有無と
末尾空ページ、件数上限を確認。#215 の一覧再取得、詳細・ファイル数・固定 compare、manifest、
分類と関係の再計算後、全対象レビューと CI 件数、候補のみ #216 の観測、最後に一覧と develop を再照合。
complete はその測定範囲だけ。API に総件数のない一覧の一貫した欠落、観測間の変更後復元、
並行更新の原子性は証明できない。権限や認証主体を rate 値だけで認定しない。
匿名も許す merge_evidence の従来 CLI をこの試験の代用にしない。

## イベントと信頼境界

[イベント仕様](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
と [再利用仕様](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows) に基づく選定。

| 経路 | 定義と対象 | 許す用途 |
| --- | --- | --- |
| pull_request | 通常 PR merge ref と merge SHA、定義も変更可能 | hosted で秘密なし、読取ビルド |
| workflow_run | 既定枝掲載と既定枝 SHA、先行 head は別 | 起動通知のみ。権限・秘密が増え得る |
| workflow_dispatch | 既定枝掲載、指定 ref の定義と先端 | 保護 develop と承認済み SHA 再照合後の手動読取 |
| push | push 先の定義と SHA | 保護後の監視候補。今回の作業枝測定は未信頼 |
| reusable | 相対パスは呼出元と同一 commit | 外部は完全 SHA 固定、呼出元も検査、秘密継承なし |

pull_request_target は使わない。別の短命 hosted job で、所有者が保護した定義・コードのみ読む。
[権限](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
は全体空、必要 job だけ read。PR が同一 repo の場合も workflow 変更自体が危険なため、
repo secrets を発行に使わない。ラベル・if・git HEAD・署名済み自己申告では発行を許さない。
workflow ID/path/ref/SHA、repo ID、actor と triggering_actor、run/番号/attempt/job、実 checkout と親・tree、
config と policy digest、検証定義を独立した許可リストに突合する。trusted_ci.local_files は
blob・追加ファイル・実ロード先を検査するが、Python 本体、PyYAML、外部ツール、runner image、
起動前の改変やキャッシュは証明しない。未信頼成果物を実行せず、PR の依存・設定を発行環境に導入しない。
trusted_code_sha=null、authenticity=unverified、status=unknown、merge_authorized=false を維持。

## 発行者と検証

1. [CI](trusted-ci.md) と delta_evidence.inventory で repo、番号、head/base/develop/merge、
   tree、最新 workflow/run/番号/attempt/job、check 発行 App を照合。実測したのは過去 run と ZIP の対応まで。
2. [Artifacts](https://docs.github.com/en/rest/actions/artifacts) の Actions read で ID を指定し、
   取得 bytes を照合。展開・署名・再実行は実測に含めない。名前や成功 run だけでは job を特定できない。
3. [差分契約](vulnerability-delta.md) の verify で独立した発行記録・用途別公開鍵・有効期限と
   6署名を検査する。一時鍵による試験のみ。実鍵の失効簿、署名者、独立観測は未確立。
4. replay で保存済み結果から再計算し、イメージ、SBOM、設定、DB と差分を照合する。今回の再計算は合成のみ。
5. 別の無権限環境で検証済み4 SBOM に同一ハッシュの DB と固定 Grype を適用し結果を比較する。
   実再スキャン時間は未測定。別 PR との base 再利用はしない。
6. 個別 FROM 解決、BuildKit、外部取得物、各 CPU の独立ビルドと Syft 網羅性は別に観測が必要。
   [両 CPU](arm64-validation.md) と [#212](212-integrated-validation.md) の過去実績では代替できない。

[Attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations) は公開 repo で利用可能。
[OIDC](https://docs.github.com/en/actions/reference/security/oidc) の issuer、audience、repo ID、
workflow/ref/SHA、actor と run を絞り、署名済み subject digest を取得物と検証する設計。
発行には別 job の id-token と attestations write、固定 Action、検証には gh 等と信頼ルート管理が必要。
短命証明書で長期鍵管理を減らせるが公開ログに注意。過去署名の拒否条件と検証ポリシーも必要。
ZIP の内部ファイルに対する署名は ZIP 自体を保証しない。ビルド手順、SBOM 完全性、スキャン妥当性、
Jev 対応契約と同等にならず、二重署名・移行・実発行は行わない。

[Jev](jev-evidence.md) の issue_jev.dispatch と Profile.approved を再利用する。
固定モデル・実効設定・既存閾値と対象4 SHA、発行 job を照合する。現行 self-hosted 指定は変更しない。
hosted 代替は保護された評価専用 Environment だけで API キーと評価鍵を短命ファイルに供給し、
/run/jev-issuer の承認済み profile と非公開 outbox を umask 077、排他作成で扱う設計。
公開 artifact・ログに出さない。破棄前の非公開引き渡しと独立認証が未解決。
承認対応は別 job、別 Environment、別鍵で直接応答と最新 review・台帳を照合する。
所有者は公開鍵を用途別に固定し、交換時は旧鍵を拒否し未消費証拠を失効、再評価する。
実 API・実鍵・承認投稿は未使用。関連鍵を未保護の枝に登録しない。

## 所有者による確認と #236 の停止条件

公開 REST では branches/main と develop の protected は false、rulesets と rules/branches/develop は空。
branches/develop/protection と actions/permissions/workflow は401。environments の copilot と Jev は
protection_rules が空、deployment_branch_policy は null。管理情報、秘密の内容、実効保護全体は不明。

- 設定で [保護](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches)
  と [Ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets)
  を両枝で確認する。公開 repo は Free でも選択可能。上記 GET を管理情報の読取権限で再実行し、
  継承・対象パターン・active・管理者/App/チーム bypass を含めて保存する。PR 必須、最新 base 必須、
  PR Validation Gate と GitHub Actions 発行元、独立レビュー、古い承認破棄、最終 push 者以外の承認、
  force push・削除禁止を確認。workflow、scripts、config の変更は所有者レビューを要求する。
  同じ App の同名 check は定義照合も必要。単独運用で独立レビュー不能なら停止する。
- Settings → Actions で既定権限、許可 Action、fork、PR 作成・承認許可と実 job ログを突合。
  Jev の署名と承認算入は独立。対象 head の review ID、主体 ID、write 以上、自己承認禁止、
  dismiss・CODEOWNERS・変更要求と merge box の算入を[照合](branch-protection.md)する。
  実証前は人間確認を残す。権限や保護を変更する場合は既存の直接更新が止まるため別途承認する。
- [Environment](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)
  は公開 repo で利用可能。対象枝を明示し、必須 reviewer、自認禁止、管理者迂回禁止を確認する。
  保護通過前に job は秘密にアクセスできない。任意 workflow が同じ枝で参照し得るため定義保護も必要。
  本番鍵なしで非許可 ref と未承認 job の拒否を別途観測する。不可なら発行しない。
- [dispatch REST](https://docs.github.com/en/rest/actions/workflows) は Actions write が必要。
  将来の起動主体は読取から分ける。[イベント制約](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
  上、標準 token の dispatch は再起動可能。PR opened / synchronize / reopened は承認待ちになり得る。
  push CI の再発火は期待できない。#236 では実証まで書込不可。外部経路との排他、永続台帳の
  rollback 検出、成否不明時の再送禁止、監視・通知・停止・復旧を別途検証する。実運用は別承認。

## 候補と評価

マーカーは資格ではなく、現行 pull_request に edited がない。本文編集や実 dispatch はしない。
simulate_diagnostic は診断不足を模擬し、plan で全件分類、対象と通常 CI を直前に再計算する。
同一対象・CI digest の要求をプロセス内で抑止。diagnostic_result は要求以降の最新 run と応答の
ID・attempt、全 job を照合し、全件を再取得する。実際の不足判定・永続排他・起動経路は未接続。
現行 delta.inventory は PR イベント専用。dispatch 化時は入力と実 checkout を独立に結び直す。
取得600秒、CI 24時間、DB 48時間、Jev 10分、Critical 例外最大30日を別管理する。
長時間診断後に再収集し Jev は最後。対象・承認・保護・設定・例外変更時は期限内でも破棄する。

Issue #232 は open。#233 の各 CPU Critical 5、High 187、Medium 95、Low 7、Unknown 11 は過去値。
Critical の模擬例外でも High 374、Unknown 22 は人間確認。今回の候補外理由とは別で、新測定・例外登録なし。

```sh
python -B -m pytest -p scripts.ci_pytest tests --ignore=tests/docker_image_test.py
python -B -m scripts.mutate_merge_control
```

ローカル1062件（追加25）と97サブテスト成功、失敗・skip なし。test_read_probe は認証、空集合、
欠落、通信断、誤 digest、権限を対照試験。test_merge_control は候補外、重複、古い要求、再取得失敗、
test_delta_evidence は実 urllib と模擬6署名、test_jev_evidence は一時鍵・模擬応答を検証。
単独合成 round_trip は0.04〜0.05秒、6署名と再計算の valid は約0.18秒。実 API 評価時間は不明。
Issue #207 には既存23/23と追加8/8の隔離検出を還元。新規は302過剰拒否1、匿名枠・欠落2種・
digest・重複・変更・期限の検査欠落7。各対象試験が直接検出し、後段だけの検出0。
新規変異の模擬承認・マージ0、実副作用0。既存変異の模擬誤許可は #234 の記録を参照。
正常系の誤拒否は今回の対照内で0。実運用の誤承認率、滞留改善、人手削減時間は推定できない。

## 費用対効果と判定

[課金仕様](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
上、公開 repo の標準 hosted 実行は無料。大型 runner、保存、外部 API の費用や所有者の契約枠は未確認。
PR #233 過去値は通常経過199秒・runner 275秒、追加467秒・1296秒（DB 準備約104秒）。
今回は追加ビルド0。全15件に機械的に追加する場合の仮想負荷は約5.4 runner 時間。
現行運用からの実削減量ではない。設定・運用工数は相対見積り。

| 案・段階 | 成立範囲と不足 | 初期・保守・復旧 | 実行負荷と人手 |
| --- | --- | --- | --- |
| A / Lv.1 | hosted 読取、来歴未確立 | 小、鍵不要、再取得 | 約65秒、220 GET、一覧確認を短縮 |
| C / Lv.1 | A と人間判断を推奨、肯定推奨は保留 | 小、失効時再審査 | 同程度、全ゲートと最終操作は人間 |
| B / Lv.2 | 保護と Environment、排他・監視不足 | 中〜大、保護監査と障害照合 | 再収集と候補別診断、人間承認、送信だけ省力化 |
| B / Lv.3 | Jev 発行・算入未確立 | 大、鍵分離・失効・復旧 | Lv.2 と評価 API、例外時は人間 |
| D / Lv.4 | VM・App も独立観測の実証が必要 | 最大、更新・鍵・監視・復旧 | 費用未知、候補0では追加効果なし |

Issue #218 は読取を部分統合、#204 は6ゲート維持・有効化保留。#236 は隔離設計のみ着手可能。
所有者は保護と独立承認の成立性を先に判断し、候補数と人間対応時間が増えてから追加基盤を再評価する。
