# Jev 評価と実レビューの照合

Issue #221 の実装は [共通証拠](trusted-ci.md) に渡す読み取り専用ライブラリ。
[候補判定](merge-policy.md) の同じ対象に対し、評価と承認の二つの記録を検証する。
既存の [Jev](jev-review.md) は承認 API の結果から review ID を保存していない。
過去の summary からの逆算は認めない。現行 workflow に署名鍵や発行処理はなく、
通常の merge_evidence は引き続き Jev を unavailable とする。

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
5. 保護された調整役が署名と check_evaluation を確認し、候補かつ未使用なら Ledger.reserve をコミットする。
   人間には対象と評価 ID を提示し、所有者の実承認を待つ。自動方式では許可された専用主体だけが
   head を指定して承認し、その呼出しで受け取った応答を直接 bind に渡す。今回の自動方式はモック限定。
6. bind は評価と最新 run を再検証し、対象 PR のレビューと権限を別途取得する。
   人間は所有者 ID 113755559 と User、専用主体は固定 Bot ID と login、いずれも write/admin を要求。
   変更要求、dismissal、古い commit_id、後続の不確かなレビューを拒否する。
   自動方式は有効かつ非 dry-run、作成応答の PR、ID、主体、時刻、状態、commit の一致が必要。
   対応記録には evidence_id、対象、review ID・主体・種別・権限・時刻・状態・commit、
   recorded_at、approval_executed（自動操作のみ）を含め、別鍵で署名する。Ledger.finish で一度だけ確定する。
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
  最新 run、attempt 指定の単一成功 job、時間範囲を要求する。同じ develop 上の別 PR の新しい実行も
  古い評価を無効化する。PR イベント、失敗後の古い成功への退避、共有 Bot は受け付けない。
  現行手動実行には既定ブランチ制限があり、この条件と一致することも未実証。
- PR コード、依存、キャッシュ、未検証成果物を読み込まない。秘密・本文・API エラーを公開しない。
  封筒は非公開の制限領域に保管し、公開ログへの出力は状態と固定理由だけ、上限 4 KiB を推奨。
  監査用保管は30日を提案。台帳の使用済み情報は期限と鍵の廃止を確認するまで削除しない。
- 専用の永続 SQLite ファイルを単一調整役が管理する。初回のみ initialize、検証接続は mode=ro。
  対象と用途、証拠 ID、対応 digest、review ID の一意制約と条件付き更新を使う。
  pending の途中失敗、重複、失効、台帳障害は停止する。監査の再読は消費しない。
  GitHub 操作と DB の原子性はない。復旧時は全レビューと操作記録を突合し、自動再送しない。
  台帳の巻き戻し防止、分散排他、鍵の隔離、失効配布は #218。空 DB で運用を再開しない。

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
