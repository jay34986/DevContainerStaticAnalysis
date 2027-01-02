# E-11　develop 向け単発マージ（停止中）

関連 #198 / #204 / #218。残存リスクは #232。今回の配備対象はライブラリとテストのみ。
対話許可なしでは HOLD。E-10 は従来どおり decision=HOLD、merge_authorized=false。
起動 Workflow、資格情報、予約、再試行、Update branch は追加しない。

対話方式は #246 の初回限定実証用の暫定経路。毎回人間が START と MERGE を入力するため、
定常運用の自動化は未完了。無人実行方式は実証後に検討する。

## 方式

[Auto-merge](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request)
は必須チェックとレビューの成立まで予約を保持する。Strict は両方式で必要。
内部 Gate を必須化すると通常 PR にも結果が必要になる。予約中の DB・証拠失効、
同一 head の再実行、停止は GitHub の自動解除条件だけでは扱えず、再判定と解除が要る。
[Merge API](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) の PUT を一度だけ使う。
sha は head のみを拘束する。最新 base は GitHub の
[Strict](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#require-status-checks-to-pass-before-merging)
に依存する。設定変更と並行運用しない。最終 GET 後の停止、CI 再実行、期限切れを
PUT と原子的に比較する機能はない。送信済みの要求は取り消せない。

## E-12 の導入条件

| 対象 | 現在 → 提案 | 理由・復元 |
| --- | --- | --- |
| develop Ruleset 29414477 | active、bypass 空を維持。Strict off → on | 通常 PR も最新化が必要。処理終了・運用停止後も Strict を維持 |
| 既存ルール | PR 必須、承認 0、削除・force 禁止、PR Validation Gate (Actions 15368)、CodeQL errors / high_or_higher 維持 | 内部 Gate は通常 PR に課さない |
| Auto-merge | off を維持 | 予約不要 |
| 実行 | 信頼済み端末で一件ずつ明示許可。並行起動禁止 | 入力しない、または送信前に中断 |
| E11_TARGET | 個別・一覧 GET が 403 のため参照しない | 未設定・旧値・変更のいずれも効力なし |

Settings → Rules → Rulesets → protect-develop (29414477) で Require status checks to pass
内の Require branches to be up to date before merging だけをオンにして保存。
変更前後に rulesets/29414477 と rules/branches/develop を取得し、更新日時以外は
Strict のみの変更と確認する。別途切り戻しを決定した場合のみ、停止後に同じ項目だけオフにし、再照合する。
[公式権限表](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens)
では Ruleset 更新は Administration write、Actions 変数の取得・変更は Variables read・write。
本方式に Variables 権限は不要。API の 403 はリポジトリ管理者でも発生する。

[GitHub の発火仕様](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
では GITHUB_TOKEN 由来の push は後続 CI を起動しない。既存 Workflow で確認した
GITHUB_TOKEN と JEV_API_KEY は書込主体に使わない。
まず既存所有者の認可済み GitHub CLI 等の利用者資格を確認する。対象 repo の Contents write
（Workflow 更新には Workflows write も確認）、bypass なし、無人運用は別判断。
利用可能な資格がなければ停止し、既存の限定 PAT 等を確認してから App の要否を判断する。
通常の利用者 push でも branch 条件、Actions 制限、skip 指示等があるため Run 成功は別途確認する。

## 一件の手順

1. E-11 導入後の develop で両 push CI 成功を確認。自然追従済みを優先。
   #246 は観測時 base 9c86de42、head ccc42225。旧証拠を破棄。E-12D の承認済み条件が成立した場合のみ再承認なしで
   expected_head_sha 指定の Update branch を一件だけ行う。202 は受付のみ。
   新 head と最新 base の一致・自然発火した新契約の PR Validation、CodeQL 完了を待つ。
2. [E-10](final-gate.md) の独立したクリーン環境で最新 develop 完全 SHA を固定し、
   git HEAD と照合。GitHub-hosted runner を使う場合も信頼済み ref に限定し、
   PR の checkout、コード、依存、キャッシュ、環境変数を持ち込まない。独立した読み取り
   資格で Contents、Actions、Checks、Pull requests、Metadata read と
   上流公開タグ、実効ルールおよび bypass 一覧の可視性を確認。欠落時は HOLD。
3. #246 の E-10 実測と限定実行に個別承認を得る。上記設定を再読し、単一の信頼済み
   呼出元から scripts.merge_once.run_once(number, pinned, read_token, writer_token)
   を一回だけ呼ぶ。writer_token は送信時だけ即時取得する関数。読み取りクライアントに
   書込資格を渡さない。同一プロセス内の論理分離であり OS 隔離はない。PR 由来の入力を
   実行しない。資格の対話待ちや外部判定 JSON の持込みは禁止。
   標準入出力が端末であることを確認し、表示された START 行を、
   承認済みの PR番号:develop完全SHA:head完全SHA と照合してから入力する。
   各行の末尾には毎回別の乱数が必要。空行・STOP・不一致・EOF は HOLD。
   評価中は Ctrl+C で中断できる。送信の有無が不明なら再送禁止。遠隔停止はない。
   古い入力は再利用できないが、同じ対象への新規許可や並行実行を防ぐ台帳はない。
   端末と呼出元は信頼境界内に置き、入力の自動化や内部送信関数の直接呼出しは禁止。
4. candidate_policy v2、trusted_ci（両 CPU・必須 Job・更新 Action・CodeQL）、
   vulnerability_delta v3（不変の既存 Critical/High は記録、新規・悪化は拒否、不明は保留）、
   revalidation、approval（方針とテスト）を E-10 で全件再収集して確認。
   5 ゲートと対象の一致を確認後、同じ対象と新しい乱数を照合して MERGE 行を入力する。
5. 入力後に execution_safety を確認する。最新 CI の digest、実効 Ruleset（Strict・CodeQL・
   bypass なし）、PR の head・base・merge・状態、develop、証拠期限の順に再照合する。
   DB 48h、CI 24h、評価 600s と各証拠の最短期限を適用する。
   全条件を満たした場合のみ書込資格を取得し、PUT を一度だけ送信する。
6. PUT の成功・拒否・通信断を問わず PR、develop を再読。MERGED は応答 SHA と
   閉じた merged PR、develop、親 [旧 base, head]、検証済み tree が一致した場合のみ。
   HOLD_OPEN、HOLD_UNKNOWN、HOLD_MERGED_OBSERVED は全て停止。外部操作と応答消失は
   区別できない場合がある。再送せず履歴・設定・PR・CI を所有者が照合する。
7. プロセスを終了。新 develop SHA で両 push CI の自然発火と成功を確認するまで次を止める。
   未発火・失敗時は Issue、修正、回帰テスト後に再承認。復旧時も新しい checkout と
   残り全候補の再評価から開始する。マージ済みの変更の取消は別承認の revert PR で行う。
