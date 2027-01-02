# Jev 評価と実レビューの照合

Issue #221 の実装は [共通証拠](trusted-ci.md) に渡す評価発行・承認照合ライブラリ。
[候補判定](merge-policy.md) の同じ対象に対し、評価と承認の二つの記録を検証する。
既存の [Jev](jev-review.md) は承認 API の結果から review ID を保存していない。
過去の summary からの逆算は認めない。専用 workflow は既定無効で、
通常の merge_evidence は引き続き Jev を unavailable とする。

## Workflow 更新の評価入力

署名付き評価の snapshot だけが、最新 develop に一致する候補ポリシー v2 の
Workflow 更新を扱う。単独の Dependabot Jev Review の保護対象は変えない。
候補収集と Trusted CI の両方で固定 blob とタグを照合する。
コメントなしの SHA は同じ PR 内で同一 Action の同じ新旧 SHA が検証済みの場合だけ扱う。

state に workflow_contract=1、ポリシー識別値と各 SHA を含む target、
参照先と位置、検証済みの版と更新種別を含む dependencies、
固定 blob から再構築した差分、更新前後の公開リリース本文を含める。
リリース本文は信頼しない外部データとして扱い、互換性と既存の処理への影響を評価する。
取得失敗、空の本文、プレリリース、サイズ超過では評価を止める。
再検証では質問と入力全体のハッシュを再計算し、旧入力や本文の変更を拒否する。
署名形式、閾値、期限、承認主体の条件は共通で、照合結果だけでマージは許可されない。

## v1 のデータと発行手順

実行例は tests/test_jev_evidence.py の Flow と test_round_trip。
Python、PyYAML、pytest、Ed25519 の署名と検証に対応する /usr/bin/ssh-keygen で
`python -B -m pytest tests/test_jev_evidence.py` を実行する。ネットワークや実鍵は不要。

1. 保護された呼出元が最新の candidate 行、読み取り専用 GitHub クライアント、
   固定した Profile、別途記録した実効 ReviewOptions を用意する。
   対象は #216 の subject 全体。repo 名と ID、PR、head/base/develop/merge、ポリシー版と
   SHA-256、expected_code_sha を含む。trusted_code_sha は未確立のため null。
2. scripts/jev_evidence.py の issue は PR、develop、両親、tree、ローカル定義を検査する。
   空の作業領域で Python の bytecode 出力を止める。固定 SHA ごとに manifest の Git blob を照合し、
   UTF-8 本文の SHA-256 をパス別に記録。既存 collect の依存差分、版、files、本文等を含む state と
   questions（指示・判断基準）、model を含む choice_payload をそのまま Jev に送る。
   送信前後の再取得が一致して初めて発行する。
3. 正規化は Python json.dumps の sort_keys=True、ensure_ascii=True、allow_nan=False、
   separators=(',', ':')、配列順維持、UTF-8。input_sha256 はリクエスト全体、questions_sha256 は質問部。
   署名用 JSON も同じ規則。重複キー、非正規表現、16 KiB 超の各封筒を拒否する。
   response は元の model と answers.review の type、choice、confidence、全三確率だけを保持する。
   validate_choice と model_gates で選択、合計、最大、Decimal の差、各ゲートと auto_candidate を再計算する。
4. 評価本文には schema_version=1、purpose=jev-approval、対象、上記 digest、設定、判定、
   コード SHA、workflow パス、origin（workflow ID、actor ID、event、run ID・番号、attempt、job ID）、
   評価開始・発行・失効時刻を含める。evidence_id は ID 追加前の正規化本文の SHA-256。
   評価開始から10分未満のみ有効。同秒の発行と承認は順序不明で拒否する。
5. 保護された調整役がprepare で検証・予約し、承認直前に Ledger.start をコミットする。
   人間には対象と評価 ID を提示し、所有者の実承認を待つ。自動方式では許可された専用主体だけが
   head を指定して承認し、その呼出しで受け取った応答を直接 bind に渡す。今回の自動方式はモック限定。
6. bind は評価と最新 run を再検証し、対象 PR のレビューと権限を別途取得する。
   人間は所有者 ID 113755559 と User、専用主体は固定 Bot ID と login、いずれも write/admin を要求。
   変更要求、dismissal、古い commit_id、後続の不確かなレビューを拒否する。
   自動方式は有効かつ非 dry-run、作成応答の PR、ID、主体、時刻、状態、commit の一致が必要。
   対応記録には evidence_id、対象、review ID・主体・種別・権限・時刻・状態・commit、
   recorded_at、approval_executed（自動操作のみ）を含め、別鍵で署名する。Ledger.finalize で一度だけ確定する。
7. verify は公開鍵と読み取り専用台帳を使う。署名、最新データからの本文再構築、match_jev、
   台帳との一致を検証し、実行・PR・レビュー・権限・期限を再確認する。jev と review に
   acquisition、structure、authenticity、freshness、status を分ける。correspondence=matched でも
   authenticity=unverified、status=unknown、merge_authorized=false。外部 pass の取込口はない。

## ポリシーと信頼境界

実効値は全5項目を評価時に記録し、検証者が独立して取得した期待値と比較する。
さらにコード固定の Profile.approved で 0.40 / 0.60 / 0.20 と方式別スイッチを要求する。
初期は dry_run=true、enabled=false。専用 Bot 指定時のみ逆の組を試験する。
要求は jev-latest、応答は所有者が事前確認した具体版（jev-数字.数字等）に固定する。
config/jev-review.json の生バイトと #215 の正規化ポリシーは別々に固定する。
公開鍵・実行主体・モデル等の Profile も digest 化。変更時はレビュー、旧証拠失効、再評価が必要。
環境変数や提出 JSON から Profile を作らない。所有者承認済みの本番 Profile はまだない。

API の実行記録単独では評価内容を認証できない。
[Artifact attestations](https://docs.github.com/en/actions/security-for-github-actions/using-artifact-attestations)
は成果物の来歴に有用だが、発行権限と独立したレビュー対応が必要。
OIDC は長期鍵を減らせるが外部の信頼設定と claims 検査が必要になる。
今回はオフライン検証と用途分離のため OpenSSH Ed25519 の署名を選んだ。
評価用 jev-v1-evaluation、対応用 jev-v1-binding の名前空間と鍵を分け、公開鍵を外部固定する。
鍵所持者はその用途で任意の主張が可能。署名から実行コード、Jev 通信、人的意図は証明できない。

- 評価者だけが Jev キーと評価署名権限を持つ。対応記録者だけが対応鍵を持つ。
  自動方式では作成応答を保持する隔離された承認者が対応記録者を兼ねる想定。
  検証者は contents/actions/pull requests 等の読取と権限照会のみ。マージ権限は別管理。
- workflow_dispatch、develop の固定 SHA、指定 workflow、actor と triggering_actor、
  最新 run、attempt 指定の単一成功 job、時間範囲を要求する。共有 Bot は受け付けない。
- PR コード、依存、キャッシュ、未検証成果物を読み込まない。秘密・本文・API エラーを公開しない。
  封筒は非公開の制限領域に保管し、公開ログへの出力は状態と固定理由だけ、上限 4 KiB を推奨。
  監査用保管は30日を提案。台帳の使用済み情報は期限と鍵の廃止を確認するまで削除しない。
- 専用の永続 SQLite ファイルを単一調整役が管理する。初回のみ initialize、検証接続は mode=ro。
  対象と用途、証拠 ID、対応 digest、review ID の一意制約と条件付き更新を使う。
  pending の途中失敗、重複、失効、台帳障害は停止する。監査の再読は消費しない。
  GitHub 操作と DB の原子性はない。復旧時は全レビューと操作記録を突合し、自動再送しない。
  台帳の巻き戻し防止、分散排他、鍵の隔離、失効配布は #218。空 DB で運用を再開しない。

## 発行経路と実行順序

旧 DependabotJevReview.yml の手動実行条件は既定ブランチ main だけで、develop を要求する
検証と両立しなかった。既存の PR 評価範囲・書込権限には触れず、JevEvidence.yml に分離した。
main 起動＋develop 取得案では定義 SHA と評価コード SHA に別の信頼根が必要であり、
main を基準とする run 検索から develop 更新を識別する追加の記録も必要になる。

1. [手動実行の仕様][dispatch] により通常のリリースで定義が main に掲載された後、
   develop を ref として dispatch する。main への反映も runner の登録も今回行わない。
   変数 JEV_EVIDENCE_ENABLED が文字列 true でない限り job は動かない。
   入力は pr_number のみ。GitHub token は actions、contents、pull-requests の read のみ。
2. 既定 job は置かず、専用の一時 runner で実行する設計。公開 repo の
   [self-hosted runner のリスク][secure] がある。ラベルや if はアクセス制御にならない。
   登録済み常駐 runner に鍵を置かない。#218 の外部調整役が一回限りの隔離環境を用意し、
   許可された実行・workflow・固定コミット・主体を環境側で認証してから鍵を提供し、
   終了後は環境を破棄する。PR や他 workflow に到達できる場合は登録・有効化を禁止する。
   .github/actionlint.yaml は専用ラベルを宣言するだけである。
3. 信頼済み Python、PyYAML、OpenSSH と /run/jev-issuer を事前配置する。
   profile.json は Profile の公開設定、evaluation は評価専用鍵、api-key は Jev 用。
   outbox は非公開の永続受渡し領域。対応鍵・台帳書込・承認 token は配置しない。
   python3 -B -m scripts.issue_jev が実行中の run と単一 job を照会する。
   github.workflow_sha は定義の SHA、github.sha は checkout 対象。実 checkout と
   最新 develop も含め全て一致する構成だけを許可し、origin.workflow_sha と code_sha は別々に記録する。
4. issue は送信前後の両方で merge_policy.collect_inventory を呼ぶ。PR 全件を新規取得して
   関係・適用状況・許可依存・patch・バージョン以外の差分・鮮度を再計算する。
   選択した PR の develop/head 本文と固定 blob からの入力を比較する。
   Jev 単体で評価可能でも #215 不適合ならこの経路では送信しない。
   署名済み評価だけを outbox の RUNID-ATTEMPT.json に排他的に保存する。job 成功は自己申告しない。
5. 完了後に別の調整役が prepare に署名済みバイト列、最新の候補行、公開 Profile、
   独立期待値、台帳を渡す。成功・終了時刻はここから API で照合する。発行 job 自体は完了を待たない。
   承認開始前に start、承認後に bind、別権限で verify の順に進める。
   PR 更新時刻が変わる場合は最新行を再取得する。各検査で #215 を再計算し、
   評価対象や実入力が変われば停止する。評価・承認・最終許可は独立の判断である。

### 同一 develop での run 選択

[Run 一覧][runs] の表示名から dispatch 入力を推定しない。prepare、bind、verify の
archive(run_id, attempt) は保管済み署名封筒のバイト列を返す関数。run 一覧を全ページ取得し、
対象 run より新しい実行は、別 PR かつ同じ repo・develop・Profile の署名を検証し、
API の成功、actor、run ID・番号・attempt、job、時刻と照合できたものだけを除く。
同一 PR の新しい評価は head が異なっても除外しない。失敗中・未完了・記録欠損・署名不一致、
過去 run との重複実行が不明なときは保守的に停止する。最新 attempt 以外には戻らない。
除外には別評価の発行先だけを使い、その承認を流用しない。

### 操作と評価試行

operations の主キーは用途・repo ID・PR・head・base の digest。
merge の再生成や Profile 更新で不明な操作を回避できない。attempts は証拠 ID を主キーとし、
操作ごとに同時に一つだけ有効な行を認める部分一意索引を持つ。review ID と対応 digest も一意。
新しい署名形式では origin.workflow_sha が必須。旧台帳のある DB は初期化を拒否する。
移行前に停止し、旧予約・承認・使用済み ID を保全して未確定分を突合する。自動移行は行わない。

| 状態 | 許される遷移と復旧 |
| --- | --- |
| unused | reserve 済み。期限内に start を一度だけ確定。未使用のまま期限切れなら次の reserve で expired |
| cancelled / expired | 未使用の失効・期限切れ。古い ID は保持し、新しい評価 ID で再予約可能 |
| pending | 外部操作前に確定。タイムアウトとクラッシュは再送禁止。確実な未実行・失敗だけ confirmed_failure |
| failed | 調整役が失敗を確証できた状態。新しい評価 ID のみ許可 |
| unknown | 成否不明。失効してもロックを維持。自動解除経路なし |
| bound | 使用済み。失効しても再送禁止。失効前の同一対応記録は再読可能 |

失効フラグは操作状態と独立。bind は予約を先に確認し、署名直前にも pending、対象、ID、
開始時刻、期限、失効を条件付き更新で照合する。BEGIN IMMEDIATE 内で署名し、失敗時はロールバックする。
SQLite と GitHub の分散トランザクションはない。#218 の調整役だけが書込 API を管理し、
事前に期限・全ゲート・予約を再確認する。POST 後の通信断や確定結果の受渡し失敗は自動再送せず、
レビュー全履歴、監査ログ、作成応答を独立照合して所有者判断で復旧する。
レビュー一覧が空であることだけで失敗確定としてはならない。

### 管理負担と評価計画

| 資源 | 導入・運用 | 停止・復旧 |
| --- | --- | --- |
| 評価鍵と対応鍵 | 用途ごとに管理者・配布先・更新日を分離 | 該当署名を停止、公開鍵更新、影響範囲を失効 |
| Profile と応答版 | 所有者レビューと版固定、Jev 側の版更新を監視 | 不一致時停止、再承認後に再評価 |
| SQLite と失効記録 | 単一書込、監査用読取、世代付き保全、ロック監視 | 巻き戻し検査、突合、未解決分を隔離 |
| 隔離環境 | 依存と実行主体の検証、毎回の作成・廃棄 | 起動停止、資格情報破棄、検証済み環境から再構築 |

[Artifact attestation][attest] と OIDC で評価鍵の長期保管を減らせる可能性がある。
発行権限、検証する発行元・ref・用途の制約、後発レビューの独立証明、失効と冪等性は残る。
今回は権限を増やさず二鍵方式を維持する。

15件なら #215 の候補だけを、初期は所有者が対応可能な順、定常時は待ち時間順に一件ずつ処理する。
署名・job 完了・予約・承認・検証までを各評価開始から600秒以内に収める。全件を先に評価しない。
全件再取得は発行2回、prepare と bind 各1回、verify 最大2回。API 制限時は停止する。
Issue #207 は方式別に各段階の所要時間、人的待機、TTL 超過、別 PR 由来の拒否、
API 呼出数と課金を記録する。再評価 R 回で追加 Jev 呼出は最大 R 回、追加時間は各再試行時間の和。
全15件が一度ずつ再評価されれば最大30呼出になる。これは見積りで実測値ではない。

[dispatch]: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch
[runs]: https://docs.github.com/en/rest/actions/workflow-runs
[secure]: https://docs.github.com/en/actions/reference/security/secure-use
[attest]: https://docs.github.com/en/actions/concepts/security/artifact-attestations

## 所有者の選択と運用

[方式比較と保護設定](branch-protection.md) を参照。個人所有 Public での初期検証は所有者＋Jev を推奨。
追加 App は不要だが各 PR に人的作業が残る。既存 workflow は鍵管理負担が小さい一方、
共有 Bot と他 workflow の区別には作成応答を独占する保護経路が必要で、現状は採用しない。
低リスクの定常運用でその分離が困難なら、対象限定の専用 App を検討する。
人的負荷を減らせる代わりにインストール、鍵更新、短命トークン、失効対応が増える。
決定論のみへの切替は行わない。

1. 所有者が方式、モデル、鍵の管理者を選び、別途許可された隔離リポジトリで確認する。
   [Dependabot](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-on-actions)
   の PR では既定 read-only、Dependabot Secrets を使う。Actions Secrets の利用を想定しない。
   [Actions の承認設定][settings] と実効 token 権限を確認する。
2. [レビュー API](https://docs.github.com/en/rest/pulls/reviews) の読取と作成の権限を分離し、
   [App 権限](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app)
   を対象 repo の必要最小限にする。必須承認数1、bypass 無効、古い承認破棄を設定した試験 PR で
   承認前後、更新、取消、権限剥奪のマージ可否とレビュー算入を確認する。実際のマージは不要。
   App の collaborator 権限照会が成立しなければ停止し、代替の installation 検証を設計する。
3. #218 で保護済みコード・依存、認証付き全件取得、承認時点の base の連続性、実効保護、
   実行間の競合と直前再検証を確立する。明示承認まで既定 OFF を維持する。
   異常時は発行と自動承認を停止し、revoke、鍵交換、台帳照合後に新しい対象で dry-run から再開する。

## 観測と回帰ケース

2026-12-12 の develop は ce32367402fd9f1867642ed7b3b4a426386aae9f。
匿名 REST は取得不完全で15件 revalidate、Jev 実行一覧はレート制限。
コネクタで15件の head/base を再確認し、全 head の実行とレビューは各0件。
全件古い base で、固定 Git 差分と過去のタグ情報を使う再構成では human_review 15、候補0。
新規 Jev 通信、保存済み評価の再生、実承認、必須レビュー算入、実鍵の運用は未検証。

Issue #207 向けに隔離コピーで入力、設定、workflow、attempt、署名、review、共有 Bot、dry-run、
期限、台帳、マージ許可、precheck、作成 ID、モデル、真正性の15変異を試験。
初回12検出。別条件に隠れた3件は権限のみ変更、Bot の別名、送信前の precheck で独立に検出した。
今後は同秒拒否、別 PR 実行による失効、短い期限による再評価率と人間の待ち時間を記録する。

[settings]: https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository

### PR #222 再レビュー

隔離コピーで13変異を独立実行した。dispatch の ref、定義 SHA、期限切れ後の再評価、
予約照合、pending と unknown の再送、使用済み ID、候補判定の省略、
同一 PR の新しい実行の無視、未帰属 run の無視、別 PR による過剰失効、
review ID 一意性、二重確定、他 run の attempt と job 照合の省略を全件検出した。
候補判定省略時には minor と 0.x を含む8件が失敗した。
正常対照として未使用期限切れ後に新しい run から再発行し、予約・確定・再検証まで確認した。
