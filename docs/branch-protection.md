# main と develop の保護計画

## 現状と制約

2026-12-12 にコネクタで個人所有 Public、既定 main、Auto-merge 無効を確認した。
develop に CODEOWNERS はない。匿名 REST は制限で HTTP 403。別途 GitHub コネクタ経由で
branches/main と branches/develop は両方 protected=false、protection.enabled=false、
required_status_checks の enforcement_level は off、contexts と checks は空。rulesets 一覧も空だった。
両 protection 詳細は integration の権限不足で HTTP 403。rules/branches と actions/permissions/workflow は
コネクタ対象外。評価中・無効ルールを含む管理画面、承認数、strict、発行元、bypass、直接 push、削除、
force push、Actions 既定権限と承認許可は所有者確認が必要。下記は別途承認後の案で、未適用。

[ブランチ保護](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
と [Ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
は Public で選択可能。組織・企業ルールによる必須 workflow と
[Merge Queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)
を個人所有の前提にしない。App 指定だけでは同じ App の別 workflow を区別できない。
[必須チェック](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)
では skipped や neutral も通り得るため、[独立検証](trusted-ci.md) が必要。

## 所有者による適用と検証

1. Settings → Rules → Rulesets で各 branch の対象条件、除外、継承、状態と bypass を記録する。
   Settings → Branches の既存ルールも照合する。Administration read で
   [protection](https://docs.github.com/en/rest/branches/branch-protection)、rulesets と各 ID、
   rules/branches/{branch} を取得し、一覧と実際に適用されるルールの違いを確認する。
2. 各 branch に個別の branch ruleset を作る場合は対象名を完全一致にし、Active を選ぶ。
   Require a pull request、Restrict deletions、Block force pushes、Require status checks を選択する。
   PR Validation Gate の期待発行元を GitHub Actions に限定し、Require branches to be up to date を有効にする。
   発行元を選べない場合は直近の正規実行を確認し、Any source で代用しない。
   bypass 一覧は空、従来の保護では管理者にも適用する。所有者自身の設定変更リスクは残る。
3. main は人間がリリース PR と README --check を確認し、自動化対象から外す。
   develop は検証基盤の変更に独立レビューを要求し、依存更新も最新 push への承認と stale 承認破棄を推奨する。
   両方で承認1件以上を要求する前に独立した write 権限のレビュアーを確保する。
   作者は自己承認できない。単独所有者が自作 PR を処理できなくなる場合は共同管理者を先に整備し、
   bypass を常用しない。[CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners)
   は base 側で .github、scripts、config、tests、自身を担当させ、Require review from Code Owners と組み合わせる。
   独立担当者未確定のため今回追加しない。
4. Settings → Actions → General → Workflow permissions と承認許可を確認する。
   読み取りを既定とし、Bot のレビューが必須承認数に算入されるかは専用の隔離環境で確認する。
   適用後は再度 GET と Rules Insights、PR の merge box で正規成功、別 App、古い base、
   追加 push 後の失効、管理者にもブロックが及ぶことを照合する。直接 push、削除、force の拒否試験は
   隔離環境で実施する。protection_model は想定条件の単体試験専用で実設定の検証を代替しない。

## 権限と競合

[Dependabot 起点](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-on-actions)
の pull_request は原則読み取りトークンで通常の Actions Secrets は使えない。
同名の Dependabot Secret の有無を Settings → Secrets and variables で確認する。Jev キーの可用性は未確認。
Jev の contents read、pull-requests write 宣言は実効権限を保証しない。手動実行は既定ブランチ条件と
Actions 側の Secrets、実行主体・設定に依存する。承認が必要なら専用 App の権限分離を別途審査する。
pull_request_target への単純移行を避け、workflow_run でも PR の成果物・キャッシュ・スクリプトを
特権環境で実行しない。検証器には書き込み権限を与えない。

Issue #218 は strict と直前の head、base、develop、merge、tree、全ゲートの再照合を併用する。
[マージ API](https://docs.github.com/en/rest/pulls/pulls) の sha は head 条件で base の原子的比較を提供しない。
concurrency は同じグループの処理に限られ、別 PR、手動マージ、管理者による変更を排他できない。
保護の適用や競合防止を実証できない場合は自動化を停止する。#211 と #212 の残存リスクも事前に評価する。
