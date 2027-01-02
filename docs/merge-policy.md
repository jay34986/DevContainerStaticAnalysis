# Dependabot 自動マージ候補の読み取り専用判定

候補抽出後の判定は [E-10 読み取り専用 Gate](final-gate.md) を参照。

## 実行と信頼境界

信頼済み develop の隔離したチェックアウトで、Python と PyYAML を使う。
PR のスクリプト、設定、テスト、依存パッケージを読み込んだ環境にトークンを渡さない。
[分類器](dependabot-triage.md) と同じく、公開情報の匿名取得か、既存の GH_TOKEN または
GITHUB_TOKEN（Pull requests と Contents の読み取り、Metadata のみ）を使う。
Jev キー、承認・マージ権限は不要。CI はネットワーク不要の fixture で検証する。

```bash
python -m scripts.merge_policy
python -m scripts.merge_policy --json
python -m scripts.merge_policy --snapshot-in /tmp/dependabot-snapshot.json --kind snapshot --at 2026-12-12T02:00:00Z --json
```

固定入力には #203 の snapshot-out を使う。新規ファイル限定、0600、32 MB 上限を維持し、
この CLI 自体は保存しない。重複キーや同一 SHA・パスの証拠矛盾は拒否する。
分類済み JSON や外部ゲート結果は受け取らず、毎回 snapshot から JSON v1 を再計算する。
取得エラーは機密を含み得るため概要を表示する。終了 0 は評価完了（候補ゼロを含む）、
1 は入力・ポリシー不正、取得・分類不完全、実取得の期限切れ等、2 は引数エラー。いずれもマージ不可。

collector は #203 の ReadOnlyGitHub で PR 一覧、個別 PR、固定比較と manifest、最後の PR 一覧と
develop を照合する。開始から評価まで最大 600 秒とし、終了も開始と評価の間に要求する。
複数 PR の逐次取得に数分を見込み、長時間停滞した一覧の流用を避ける暫定上限である。
取得後の更新は検出できない。#218 で実行直前に状態と全 SHA を再取得する。

再生の kind は snapshot（保存データ）、reconstructed（コネクタ等で再構成）、
fixture（テスト）、untrusted（外部提供）の説明用。取得元の自己申告や内部整合性から真正性を推定しない。
終了時刻のない従来形式も再生可能だが、常に鮮度未確認。評価時刻の指定は再生に限る。

## ポリシー v2

[設定](../config/merge-policy.json) はキー順を正規化した JSON の SHA-256 を判定コードに固定する。
欠落、型変更、重複項目、ゲート削除を含む設定変更は拒否する。改訂時はバージョン、固定値、
テストを一緒にレビューする。固定値はチェックアウトの真正性を保証しない。

- jay34986/DevContainerStaticAnalysis 内の dependabot[bot] による open、非 Draft、develop 宛てに限定する。
  head と base が固定され、base が最新 develop と一致し、その組に対する mergeable が true であること。
- npm は `.devcontainer/package.json` の dependencies 内の secretlint、
  @secretlint/secretlint-rule-preset-recommend、markdownlint-cli2 に限る。
  pip は `.devcontainer/requirements.txt` の development-tool の cfn-lint、yamllint に限る。
- npm・pip の変更は既存ファイルの固定版の置換のみ。Jev の precheck に加え、置換後の全文を照合する。
  整形だけの差分も除外する。全件が数値三要素、major が 1 以上、major/minor 不変、patch 増加で、
  develop の版が更新元と一致すること。0.x の markdownlint-cli2、範囲、プレリリース、追加・削除は除外する。
- Workflow 専用の経路では全変更が既存の `.github/workflows/*.yml` または `*.yaml` に限られる。
  共通分類器 workflow_versions_only で同一 Action の固定 SHA と上流タグの対応を検証し、
  1.x 以上の安定版の patch・minor・major 更新を候補とする。コメントなしの組は同じ PR 内の
  同じ Action・同じ新旧 SHA の検証済みペアが必要。複数ファイル・複数 Action も全件検査する。
  追加・削除・改名、実行順や設定の変更、他の種類の更新との混在は除外する。
  triage の従来の人間確認表示は維持し、候補理由には v2 の検査結果を使う。
  Workflow の Jev 入力と approval receipt は PR-D の担当であり、承認未成立なら HOLD を維持する。
- 上記以外の .github 配下、Dependabot 設定、CI・判定・生成スクリプト、テスト・pytest プラグイン、
  Linter 等の config、README 全体、Dockerfile、devcontainer.json、bootstrap、ロックファイルを保護する。
  列挙外も除外する。npm 本体も対象外。
- 部分適用、適用済み、新版あり、状態不明、重複、後継、部分重複は人間が確認する。
  一方向の関係も両 PR を止める。自動クローズしない。
  SecretLint グループも全変更が条件を満たす必要があり、同一版でも互換性は未確認。

## JSON v1 と証拠契約

ルートは schema_version、mode（dry_run）、policy_version、repository、base_branch、develop_sha、
origin、acquisition（source、started_at、任意の reconciled_at、判定側が付ける replayed）、
evaluated_at、freshness、complete、errors、prs、merge_authorized を持つ。
不正入力のエラー応答は complete、errors、merge_authorized のみ。
各 PR の triage は #203 の元の判定（比較 SHA、mergeability、変更、関係、リスク、推奨対応を含む）。
checks は条件別の真偽、policy_match は取得経路・鮮度を除いた適合、reasons は失敗条件とリスク理由。

| candidate_status | 意味と next_step |
| --- | --- |
| candidate | 実取得と全候補条件を確認。await_required_evidence で停止 |
| rejected | Draft 等の対象外。対象外の作者・fork・別ブランチ等は列挙時に除外し、再生入力なら不正 |
| human_review | 対象外の差分、古い base、競合、mergeable 不明、適用・関係等を人間が確認 |
| revalidate | 証拠不完全、または適合しても再生のみ・期限切れ。再取得が必要 |

gates.candidate_policy.status は pass、fail、unknown。単独 CLI では後続は not_implemented。[証拠診断](trusted-ci.md) は CI と承認を別途調査する。
missing、invalid、expired 等も成功にしない。ルートと PR の merge_authorized は定数 false。
mergeable、終了 0、候補、[Jev](jev-review.md) の高スコアはいずれも最終許可を与えない。
Jev の互換性評価、承認ガードレール、既定無効、GitHub の承認状態を独立に維持する。

後続の証拠レコード v1 は以下の契約とする。今回は未実装ゲートに status のみを出力し、
外部レコードの受理・検証は行わない。形式検証と取得元・検証主体の信頼性検証を分ける。

| 項目 | 型と意味 |
| --- | --- |
| schema_version, kind, status | 整数 1、ゲート名、検証結果の文字列 |
| repository, number, policy_version | owner/repo、正整数、ポリシー版文字列 |
| head_sha, base_sha, develop_sha, merge_sha | 固定 SHA 文字列。検証用マージがない場合のみ merge_sha は null |
| source, verifier, method | 取得元、検証主体、方式の文字列 |
| acquired_at, verified_at, expires_at | タイムゾーン付き ISO 8601 |
| reasons, uncertainty | 根拠と不足情報の文字列配列 |
| details | 以下の種類別オブジェクト |

- #216 trusted_ci は workflow ID、run ID、attempt、App、イベント、検証 SHA と保護設定を検証する。
  approval は Jev 評価・承認制御と GitHub の承認主体、状態、対象コミットを照合する。
- #217 vulnerability_delta はアーキテクチャ、イメージ、SBOM、スキャナ、DB、比較結果、期限付き例外を扱う。
  通常の Grype 実行成功だけでは満たさない。
- #218 revalidation は直前の全 SHA と証拠の再照合、execution_safety は排他、権限、停止状態を扱う。
  有効化前に認証付き全件取得、信頼済み workflow、#211・#212 の残存リスクを確認する。
- #207 は Jev 併用と決定論単独の比較、0.x、部分適用、片方向の後継、古い報告、再生偽装、
  未実装ゲートの成功化や候補と許可の混同を評価ケースにする。

## 2026-12-12 の調査

develop は `f78ad9fa31da12aaa2b02b3b1549a7bf89a4517e`。
匿名 REST で 15 件を列挙したが HTTP 403 等で証拠が欠け、15 件とも再検証待ち。認証付き完走は未確認。
別途 GitHub コネクタの PR 情報と固定 Git オブジェクトから比較を再構成し、
Issue #203 調査時の Actions タグ情報を再利用した。以下は再構成時の人間確認 15 件で、候補・拒否・再検証待ちは 0 件。
全件の base が古く、現在の mergeable は未確認。過去の判定や fixture を実取得に加算していない。

| PR | head 短縮 SHA | base 短縮 SHA | 確認事項 |
| --- | --- | --- | --- |
| #137 | 4314808 | 9e615de | pip bootstrap |
| #145 | 88e522c | 68dfffe | CodeQL Actions |
| #156 | 079148a | 23b929d | checkout major |
| #164 | 50b3179 | 23b929d | pipx bootstrap |
| #166 | 339144f | 23b929d | cfn-lint minor |
| #170 | b74d4de | 23b929d | uv 0.x |
| #171 | 36481c3 | 23b929d | build-push-action |
| #172 | 5ae8c21 | 23b929d | setup-buildx-action |
| #173 | 74350b3 | 23b929d | CodeQL upload-sarif |
| #174 | 5007376 | 23b929d | setuptools bootstrap |
| #184 | bee3491 | 23b929d | markdownlint-cli2 0.x minor |
| #185 | d0a3e9d | 23b929d | npm 本体 |
| #189 | d82a33f | 23b929d | secretlint 13.0.2 → 13.0.5、最新 base の報告なし |
| #190 | 1fd8215 | 23b929d | preset 13.0.2 → 13.0.5、最新 base の報告なし |
| #191 | e652bdd | 23b929d | Amazon Linux Docker イメージ |
