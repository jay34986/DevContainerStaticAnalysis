# 依存更新の CI と承認証拠

## 実行と信頼境界

信頼できる develop のクリーンな別 checkout と、管理された Python、PyYAML を使用する。
PR ブランチ、PR の依存パッケージ、キャッシュ、成果物を評価環境に読み込まない。
リポジトリ直下で次を実行する。CI の通常テストは API も認証情報も使わない。

```sh
python -B -m scripts.merge_evidence
python -B -m pytest -p scripts.ci_pytest tests/test_merge_evidence.py
```

GH_TOKEN または GITHUB_TOKEN は省略可能。匿名では制限が厳しい。
対象リポジトリの Metadata、Contents、Pull requests、Actions、Checks の read を用い、
保護設定の別途監査には Administration read も確認する。権限不明、403、途中失敗は未確認とする。
[分類器](dependabot-triage.md) の ReadOnlyGitHub、固定 Git tree と manifest、[候補判定](merge-policy.md) を再利用する。
終了 0 は候補の取得完了だけを表す。候補以外は not_evaluated。取得失敗時は complete と errors も見る。

v1 への追加項目は repository_id、policy_schema_version、policy_sha256、expected_code_sha、trusted_code_sha。
候補のルートにポリシーとコード識別情報、各候補の gates に共通レコードを置く。
旧出力は監査専用とし、欠けた識別情報を補完せず再取得する。
policy_version は文字列 2、policy_schema_version は整数 2。正規化は json.dumps の sort_keys=True、allow_nan=False、UTF-8。
固定値は `2552071cea8098dd7653cc5725d02cc842322b1c222d2d1d90edef88e03268e4`。
設定単独の書き換えを検出する。期待する判定コードは取得した develop、検証対象は別の merge_sha。

対象候補について scripts、config、.github のファイル一覧、モード、Git blob とロード元パスを照合する。
未追跡ファイルや既存の bytecode も障害になり得る。source_tree_match_sha はディスク上の照合結果を示す。
実行前の差し替え、インポート済みコード、Python 本体、外部依存、取得元の保護を自己証明できない。
このため trusted_code_sha は null、両ゲートは整合しても unknown。全経路で merge_authorized は false。
Issue #218 で保護された発行元、固定ランタイム、依存と実行コードの検証を確立するまで有効化しない。

validate_record は型・期待値・時刻の照合のみ。外部 JSON からゲートを採用する入口はない。
保存済み snapshot、コネクタからの reconstructed、fixture、未信頼入力は #215 の --kind で別扱いにする。
historical_jobs は過去の jobs 配列と固定 run ID の対応のみを再生し unverified を返す。
source、verifier、replayed、ID、ハッシュ、pass の自己申告で実取得へ昇格できない。

## 完了状態と診断の読み方

ルートの complete は #215 の一覧取得・分類・候補評価時の鮮度に関する値を引き継ぐ。
CLI は complete=true なら 0、不完全または致命的エラーなら 1。後続診断が失敗しても 0 になり得る。
候補なしも 0 になり得るため、終了コードからマージ可否や証拠の有無を推定しない。
各 PR の gates.trusted_ci と gates.approval に次のフィールドを追加する。旧出力の欠落は未確認とする。

| 項目 | 判定対象 |
| --- | --- |
| acquisition | collected は照合対象の取得完了、failed は API 障害、incomplete は途中停止 |
| structure | valid は観測した CI または所有者承認の整合、missing は必須項目・記録なし、invalid は不整合 |
| authenticity | unverified は発行元と検証環境を独立に認証できない状態 |
| freshness | current は観測時に対象不変かつ期限内、changed は対象変化、expired は期限切れ、unverified は未確認 |
| status | 各ゲートの結論。実取得では現在 unknown に留める |

対象外は各欄 not_evaluated。個別の未実施検証にも not_evaluated を使う。
例としてレビューが空なら collected / missing、API 通信失敗なら failed / not_evaluated、
必要キーがなく途中停止したら incomplete / missing、対応関係の矛盾なら incomplete / invalid となる。
構造が valid でも対象の変更や失効は別に記録する。複数の異常は uncertainty も確認する。
各時刻はその観測時のものなので利用時にも expires_at と対象を再照合する。

approval の構造は GitHub 所有者レビュー分のみ。Jev は別欄 jev.acquisition=unavailable。
CI の成果物も details.archive_observation で分離する。ジョブの構造検証後に成果物取得が失敗しても
ジョブの観測は残す。外部から各欄を上書きしても信頼済み証拠として取り込む経路はない。
candidate_policy の結果、後続3ゲートの not_implemented、最終 merge_authorized=false は変えない。

## 複数 run の規則

[GitHub の contexts](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts)
では同じ workflow の新規実行ごとに run_number が増え、再実行では同じ番号で run_attempt が増える。
同じリポジトリ・workflow・PR イベント・head で全件を列挙し、最大 run_number を一度だけ選択する。
API の返却順、完了時刻、run ID の大小には依存しない。番号、ID の重複、最新との作成時刻の同着・逆転、
古い run の実行中・更新時刻が最新の作成以後の場合は、重なりが不明なので保留する。
時刻と重複に関する制約は独自の保守的な条件。古い base の終了済み run は最新の照合に流用しない。
最新だけが現在の PR・base・head に一致し、完了・成功し、最新 attempt 単独で必要な検証を満たす必要がある。
最新が別 PR、旧 base、欠損、失敗、取消、未完了のいずれでも過去へ戻らない。

[Runs API](https://docs.github.com/en/rest/actions/workflow-runs) の絞り込み検索には1,000件の上限がある。
100件ずつ読み、上限到達、途中の件数変化、部分回答、ページ取得失敗を拒否する。
job と check の照合後に再び全ページを取得し、番号順で一覧全体の一致を確認する。
API は原子的スナップショットではないため、観測間だけの変更や最終照合後の更新は #218 でも考慮する。

コネクタの個別 GET から一覧を再構成したオフライン対照では、#220 の head 8a649b2 の
48919697596（番号22）と 48920111550（番号23）は同じ base、両方 attempt 1 で、後者を選択した。
一方 #219 の番号18・19 は PR 配列が空で保留した。これらは選択処理の確認であり、一覧の完全性や真正性は未証明。

## CI の照合順序

1. 候補の PR と develop を取得前後に照合する。[PR API](https://docs.github.com/en/rest/pulls/pulls) の
   未マージ時の merge_commit_sha について親を base、head の順で確認する。
   初期対象は head と検証用コミットの tree が同一の場合に限る。再帰 tree の切り詰め、追加、削除、
   rename、許可外の blob 差分、通常ファイル以外の manifest を拒否する。
   #215 の固定比較と併せ、ローカル Action、テスト、共有処理、設定、将来の例外設定も保護する。
2. [Runs](https://docs.github.com/en/rest/actions/workflow-runs) で repository 971908696、
   workflow 448359640、.github/workflows/PRValidation.yml、pull_request、head、PR 番号と両側の repo・SHA を照合する。
   同じ head の該当 run を成功で絞らず、下記の規則で選ぶ。関連 PR 配列が過去時点の不変な記録とは仮定しない。
   REST の run・suite・job・check の head_sha が PR head と一致する形だけをサポートする。
   別形式は未確認とする。[イベントの GITHUB_SHA](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
   は PR の検証用マージ。changes、unit、dockerfile で checkout 直後の HEAD と比較し、
   SHA を含む固定ステップの成功を要求する。過去 run に現在の merge SHA を代入しない。
3. [Jobs](https://docs.github.com/en/rest/actions/workflow-jobs) の通常一覧は既定 latest。
   run_attempt 指定で全件を要求し、部分再実行を過去の成功で補わない。100件超や件数不一致も保留。
   run を再取得し変化を拒否する。各 job の check_run_url から ID のみを抽出し固定 API に問い合わせる。
   [Check](https://docs.github.com/en/rest/checks/runs) と [Suite](https://docs.github.com/en/rest/checks/suites)
   の ID、GitHub Actions App（期待値 15368 と slug）、対象、状態と結論を照合する。
4. npm・pip は unit、image、dockerfile、Workflow 更新は ci_changes.select_jobs の全種類を要求する。
   changes と gate は共通で必須。Workflow は Actionlint と Ghalint の両方、Shellcheck、MarkdownLint、
   Yamllint も必須。base・head の固定 tree から内容を取得し blob SHA を照合して上流タグを再取得する。
   候補の分類結果を入力せず、共通分類器と v2 の条件を再適用する。
   PR では image の代わりに base/merge 各 amd64 と arm64 の Native image と compare を必須とする。
   CodeQL Advanced（455030162、.github/workflows/CodeQL.yml）も同じ対象で独立に最新 run を選び、
   actions と python の両方について attempt、Job、ステップ、Check、Suite を照合する。
   必須ジョブの workflow 内の全明示ステップを順序付きで照合する。README の生成・lint、pytest、
   ビルド、Syft、Grype、実コンテナテストを含む。[既存の main 向け --check](pr-validation.md) を維持する。
   不要ジョブは skipped 限定。actions が不要の場合は呼出元の skip または両子ジョブの skip を要求する。
   develop 専用 SARIF 公開も skip 必須。未観測の表示名、必須の neutral、欠落、未知状態は保留する。
5. 取得開始から600秒以内でも開始から24時間を経た CI は保留する。日次で変わり得る外部入力への暫定上限。
   updated_at は更新時刻として記録し、完了の観測には最終成功ジョブの completed_at を別記する。
   #218 で実測し、利用直前に全 SHA、run、レビュー、時刻と保護を再確認する。

[Artifacts API](https://docs.github.com/en/rest/actions/artifacts) から同じ attempt の native 4件と comparison 1件の一意性、
ID、run、head、作成・失効時刻、digest を調べる。attempt、生成 job、merge の帰属は未立証のため null。
Issue #217 では独立した信頼済み発行元がこの組と digest を認証し、match_archive で取得バイトも比較する必要がある。
重複、期限切れ、欠損、前回 attempt の残存、自己申告は採用しない。REST だけでは trusted=false。署名付き合成証拠の検証も実行環境の認証にはならない。

## 承認

[Reviews](https://docs.github.com/en/rest/pulls/reviews) を時系列で全ページ読み、
PR URL、review ID、所有者 ID 113755559、User、login、submitted_at、commit_id と現在の head、
collaborators の permission（admin または write）を照合し、再取得する。
過去を含む変更要求、所有者の PENDING、最新の COMMENTED や DISMISSED、同時刻の曖昧な履歴を保留する。
これは保守的な独自条件で、コメントが GitHub の承認を取り消すという意味ではない。
GitHub の stale 設定は差分や merge base の変化に関係する。ここでは base 更新時に常に再評価する。
レビュー単独では承認時点の base を証明できない。

初期の検証では所有者による実承認と独立した [Jev 評価](jev-review.md) を併用する。
[運用方式の比較](branch-protection.md) を踏まえ、定常運用の承認主体は所有者が別途決定する。

### Jev 証拠の構造

match_jev は target（共通の対象、head/base、コード期待値等）、review_id、workflow、code_sha、
config_sha256、precheck、guardrails、auto_candidate、requested_model、options、response を照合する。
options は実行時 ReviewOptions の全項目（dry_run、enabled、threshold、min_auto_probability、
min_auto_margin）。比較する期待値は信頼済み発行経路が確認した適用設定と応答モデルから得る必要がある。
現在の環境変数や証拠自身から復元した値を期待値に使わない。欠落、未確認、不一致は受理しない。

要求モデルは jev-latest。response は model と answers.review の元の Choice 形式を保持する。
validate_choice で type、choice、confidence、AUTO_APPROVE・HUMAN_REVIEW・UNCERTAIN の全確率、
範囲、合計（既存の絶対許容差 1e-5）、最大値との整合を検証する。model_gates は実レビューと共通で
AUTO 選択、confidence、AUTO probability、正かつ閾値以上の AUTO−HUMAN margin を判定する。
既定値は順に 0.40、0.60、0.20。ENABLE_AUTO_APPROVE は既定 false。構造試験は承認操作を行わない。
自己申告の precheck 等、dry-run、高得点、Bot 名、workflow 成功だけでは信頼できない。

## 各ゲートを成功にできる条件と担当

以下は将来必要な条件であり、本番の pass 発行経路は未実装。#216 は読み取り・独立照合・診断までを担当する。

- 共通条件として #218 の隔離検証器が保護されたベース、実行モジュール・設定・依存の出所と
  trusted_code_sha、読取主体と権限、実効保護と bypass を確認する。直接再取得した API 応答または
  発行主体・用途・対象を認証した改変防止済み証拠を検証する。外部フラグや CLI による信頼切替は設けない。
  候補判定と同じ対象・ポリシーで取得完了、構造正常、期限内、不確実性解消をすべて要求する。
- trusted_ci は GitHub Actions が発行する正規 run・job・check を検証器が GitHub から再取得し、
  上記の定義保護、最新実行、SHA、必須結果の全条件を確認した場合のみ成功にできる。
- approval は GitHub が記録する有効な実承認と認証済み Jev 評価の両方を要求する。
  レビュー時点の base、許可主体の権限と review ID、適用設定、モデル、判定コードを結び、
  precheck と承認ガードレールの再現または独立検証を要する。自動承認方式では有効化、非 dry-run、
  実行結果と review 作成主体も照合する。GitHub が要求する承認数は別途満たす。
- #221 の [発行・検証契約](jev-evidence.md) を使う。保護された評価処理が、評価対象、入力 digest、
  適用設定、モデル、結果、発行 run/attempt と時刻を認証可能な形で記録する。後から作られる review は
  検証器が別途取得し対応付ける。失効・再利用防止、鍵と権限の分離、秘密情報除外も受入条件とする。
- #217 は画像ビルド・スキャンの生成元、attempt・job、対象、ダウンロードバイトの digest を検証してから
  脆弱性差分を判定する。#218 は実行環境、認証、権限、直前の全証拠再取得、競合対策と停止制御を担当する。
  個別ゲートの成功を最終許可へ直接変換しない。

## 2026-12-12 の観測と評価

develop は `826b767a06d39fce39e92d03f3be38e438db935c`。
匿名 REST は制限で不完全。コネクタで [前回の一覧](merge-policy.md) と同じ15件の head と base を再確認した。
全件古い base。今回の PR 詳細、固定 Git 差分、#203 のタグを使い最新 develop で再構成すると
human_review 15、候補0。#189 と #190 は mergeable=true だが head 検索の run と commit status が各0件、レビュー一覧も空。
有効な承認、Jev、最新 base の CI は確認できない。他13件の後続ゲートは未評価。

コネクタで #210（48550004463）、#213（48789656969）、#214（48904572816）、#219（48915222295）
各10成功と SARIF 公開 skip を確認。#219 の head には同じ workflow の 48915624496 もある。
Git で be193384 の親 f78ad9fa、39fdc97d と tree 9e00abc4（head と同じ）を確認した。
changes ログにも同じ SHA がある。artifact 16590930883 の digest は取得できた。
コネクタの run 詳細で 48915222295 は pull_request、attempt 1、suite 132237432588、
head_sha は 39fdc97d。関連 PR 配列は空だった。attempt 指定で11 jobs の check_run_url を確認した。
これらは過去の観測。Check API はコネクタ対象外で、App、suite 本体、生成 job の認証付き実証は残る。

Issue #207 向けに隔離コピーで15変異を個別に注入し全件検出した。
test_check は App、test_spoof は workflow と event、test_ambiguous は base、test_links は親順、
test_jobs は結論と attempt、test_protected は保護差分、test_contract は識別値と外部 pass、
test_reviews は古い承認と主体、test_superseded は dismissal、test_jev は review ID の省略を検出した。
後続 pass 化は fixture 準備時にも停止し、既存 test_candidate の3ケースで失敗を確認した。

### PR #220 追加レビューの変異試験

隔離コピーの13変異を個別実行した。確率合計・選択肢・最大値・設定・モデル・閾値の6件、
古い run 選択・失敗許容・ページ総数・再取得の4件、真正性偽装・API 障害の成功化・期限境界の3件。
初回はページ総数の省略が別の件数検査に隠れた。追加レコードと総数が共に増えたケースを
test_run_pages に加え、再試験で全13件を検出した。#207 にはこの途中変化と同着、部分再実行、
UNCERTAIN 優位、設定差異、取得成功と真正性の混同を回帰ケースとして引き継ぐ。
