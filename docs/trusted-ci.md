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
policy_version は文字列 1、schema は整数 1。正規化は json.dumps の sort_keys=True、allow_nan=False、UTF-8。
固定値は `4c727465a74cc83adc81bd3b3417e2c7a21c0b48d31ab00f1627cf297dcf3692`。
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

## CI の照合順序

1. 候補の PR と develop を取得前後に照合する。[PR API](https://docs.github.com/en/rest/pulls/pulls) の
   未マージ時の merge_commit_sha について親を base、head の順で確認する。
   初期対象は head と検証用コミットの tree が同一の場合に限る。再帰 tree の切り詰め、追加、削除、
   rename、許可外の blob 差分、通常ファイル以外の manifest を拒否する。
   #215 の固定比較と併せ、ローカル Action、テスト、共有処理、設定、将来の例外設定も保護する。
2. [Runs](https://docs.github.com/en/rest/actions/workflow-runs) で repository 971908696、
   workflow 448359640、.github/workflows/PRValidation.yml、pull_request、head、PR 番号と両側の repo・SHA を照合する。
   同じ head の該当 run を成功で絞らず、複数なら保留。関連 PR 配列が過去時点の不変な記録とは仮定しない。
   REST の run・suite・job・check の head_sha が PR head と一致する形だけをサポートする。
   別形式は未確認とする。[イベントの GITHUB_SHA](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
   は PR の検証用マージ。changes、unit、image、dockerfile で checkout 直後の HEAD と比較し、
   SHA を含む固定ステップの成功を要求する。過去 run に現在の merge SHA を代入しない。
3. [Jobs](https://docs.github.com/en/rest/actions/workflow-jobs) の通常一覧は既定 latest。
   run_attempt 指定で全件を要求し、部分再実行を過去の成功で補わない。100件超や件数不一致も保留。
   run を再取得し変化を拒否する。各 job の check_run_url から ID のみを抽出し固定 API に問い合わせる。
   [Check](https://docs.github.com/en/rest/checks/runs) と [Suite](https://docs.github.com/en/rest/checks/suites)
   の ID、GitHub Actions App（期待値 15368 と slug）、対象、状態と結論を照合する。
4. ci_changes.select_jobs が unit、image、dockerfile を要求する場合に限定し、changes と gate も必須とする。
   必須ジョブの workflow 内の全明示ステップを順序付きで照合する。README の生成・lint、pytest、
   ビルド、Syft、Grype、実コンテナテストを含む。[既存の main 向け --check](pr-validation.md) を維持する。
   不要ジョブは skipped 限定。actions は呼出元の skip または両子ジョブの skip を要求する。
   develop 専用 SARIF 公開も skip 必須。未観測の表示名、必須の neutral、欠落、未知状態は保留する。
5. 取得開始から600秒以内でも開始から24時間を経た CI は保留する。日次で変わり得る外部入力への暫定上限。
   updated_at は更新時刻として記録し、完了の観測には最終成功ジョブの completed_at を別記する。
   #218 で実測し、利用直前に全 SHA、run、レビュー、時刻と保護を再確認する。

[Artifacts API](https://docs.github.com/en/rest/actions/artifacts) から devcontainer-security の一意性、
ID、run、head、作成・失効時刻、digest を調べる。attempt、生成 job、merge の帰属は未立証のため null。
Issue #217 では独立した信頼済み発行元がこの組と digest を認証し、match_archive で取得バイトも比較する必要がある。
重複、期限切れ、欠損、前回 attempt の残存、自己申告は採用しない。現在は trusted=false で差分ゲートは未実装。

## 承認

[Reviews](https://docs.github.com/en/rest/pulls/reviews) を時系列で全ページ読み、
PR URL、review ID、所有者 ID 113755559、User、login、submitted_at、commit_id と現在の head、
collaborators の permission（admin または write）を照合し、再取得する。
過去を含む変更要求、所有者の PENDING、最新の COMMENTED や DISMISSED、同時刻の曖昧な履歴を保留する。
これは保守的な独自条件で、コメントが GitHub の承認を取り消すという意味ではない。
GitHub の stale 設定は差分や merge base の変化に関係する。ここでは base 更新時に常に再評価する。
レビュー単独では承認時点の base を証明できない。

推奨案は所有者による Dependabot PR の実承認と独立した [Jev 評価](jev-review.md) の併用。
人間単独は手動判断用。Bot 単独は作成 workflow と権限を確定できず対象外。
match_jev は将来の照合案で、対象、設定ファイルの SHA-256、コード、workflow、precheck、guardrails、
AUTO_APPROVE、confidence 0.40、probability 0.60、margin 0.20、review ID を fixture で確認する。
既存 workflow にはこれらを一体で認証する発行経路がない。高得点、dry-run、workflow 成功、Bot 名を代用しない。
ENABLE_AUTO_APPROVE は既定 false のまま。Bot 承認案なら有効化・非 dry-run・実行結果・review ID と
専用主体の検証がさらに必要。所有者の方式決定と [保護設定](branch-protection.md) の実証まで停止する。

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
