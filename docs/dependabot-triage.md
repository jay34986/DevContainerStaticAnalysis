# Dependabot PR の整理・分類

Issue #203 の分類器は、`develop` 向けに同じリポジトリから開かれた `dependabot[bot]` の PR を集計します。
Draft も一覧に含め、人間確認へ回します。処理は GitHub API の読み取りと指定したローカルファイルへの出力に限ります。
[Jev Review](jev-review.md) の承認候補、モデルのスコア、閾値とは独立しています。

## SecretLint のグループ更新

npm の `secretlint` と `@secretlint/secretlint-rule-preset-recommend` のみを、通常のバージョン更新の
minor・patch に限ってグループ化します。Major は個別更新の対象です。片方だけの更新や異なるバージョン番号も
あり得ます。分類器では本体と preset を別々の依存関係として扱い、互換性は `unverified` と記録します。

設定の読み取り元はデフォルトブランチの `.github/dependabot.yml` です。現在は `main` が設定の読み取り元で、
`target-branch: develop` が manifest の探索先と通常 PR の宛先を指定します。設定を通常のリリース手順で
`main` に取り込んだ後、Dependabot の通常の更新ジョブでグループ化が適用されます。セキュリティ更新は
デフォルトブランチを対象とし、この npm 設定の適用範囲外です。

- [Dependabot の設定方法](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/configure-version-updates)
- [Dependabot 設定リファレンス](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference)

## 実行方法

信頼済みチェックアウトで Python 3.10 以降と PyYAML を使用します。
公開リポジトリも、全件の取得に必要な API 枠を確保するために認証を推奨します。
対象リポジトリへのアクセスを限定した読み取りトークンに **Contents: Read** と **Pull requests: Read** を付与します。
`GH_TOKEN` または `GITHUB_TOKEN` を環境から渡します。Action のリリース照合には上流リポジトリの
公開タグの読み取りも必要です。Jev キーは不要です。

```bash
python3 -m venv /tmp/dependabot-triage-venv
source /tmp/dependabot-triage-venv/bin/activate
python -m pip install PyYAML==6.0.3
python -m scripts.dependabot_triage
python -m scripts.dependabot_triage --json --snapshot-out /tmp/dependabot-snapshot.json > /tmp/dependabot-report.json
python -m scripts.dependabot_triage --snapshot-in /tmp/dependabot-snapshot.json --json
```

`--snapshot-out` は権限を所有者の読み書きに限定した新規ファイルを作ります。GitHub の認証情報は収集データに
含めず、設定済みのトークン文字列が出力データ内に見つかった場合はエクスポートを拒否します。
スナップショットには manifest の生データが入ります。そこに含まれる任意の秘密や変換された値の検出・除去は
保証できないため、元ファイルと同じアクセス制限で管理してください。

同じスナップショット、分類器、`config/jev-review.json` で結果を再生できます。再生時はスキーマ、対象リポジトリ、
PR の属性と SHA、ファイル一覧・manifest の対応、同じ SHA とパスの内容、Action タグの形式を検証します。
`--repo` を指定した場合はそのリポジトリとの一致も検証します。不正な入力は終了コード 2 で拒否し、処理候補を返しません。
スナップショットの構造検証で確認できるのは内部整合性です。API 応答の真正性と現在の鮮度は、信頼済みの経路で改めて
確認してください。オフライン再生の取得情報には `replayed: true` が付きます。

## 根拠と信頼境界

- 更新意図は PR の base SHA と head SHA の merge-base から head への差分です。最新の `develop` は
  適用状況の比較に使います。例として #137 の PR base は `9e615de862f0` で、調査時点の develop とは異なります。
- PR のファイル一覧と固定 SHA の比較 API を照合し、固定コミットの通常ファイルを読みます。
  Git tree の切り詰め、ファイル数・SHA の不一致、manifest の欠落や取得失敗があれば不完全です。
  API 読み取りはタイムアウト、リダイレクト拒否、応答 2 MB、ページ上限などの Jev の制約を共有します。
  比較 API の上限を踏まえ、300 ファイル以上の PR、100 件を超える対象 PR、過大な証拠も不完全として扱います。
- 取得後に各 PR の head/base、状態と Draft、および一覧と `develop` SHA を再確認します。
  API 権限不足、取得中の変更、応答不正で全件判定できなければ `complete: false`、終了コード 2 になります。
  個々の取得済みデータは調査に使えます。全件が揃うまで PR 間の結論と処理候補を保留します。
- npm はファイル、依存区分、名前で識別します。pip はファイルと正規化した名前を使い、
  bootstrap と Linter 用の requirements を区別します。Docker は Dockerfile の各 `FROM` の番号・別名・イメージ名を、
  Actions はワークフロー、job、step の一意な名前・ID、Action パスを使います。
- Actions は固定コミットと、その位置のバージョンコメントに対応する上流 Git タグの解決結果を照合します。
  一致しない場合はバージョン未確定です。コミット SHA 自体の同一性は確認できます。
  Docker はリテラルのタグまたは digest を記録し、Amazon Linux 等のタグに SemVer の順序を適用しません。
- PR タイトルや本文をバージョンの根拠に使用しません。取得したコード、設定、命令文はデータとして扱います。
  認証情報を持つ収集処理には信頼済みチェックアウトの分類器とポリシーを使用してください。

## JSON v1 と判定基準

| フィールド | 内容 |
| --- | --- |
| `schema_version`、`repository`、`base_branch`、`develop_sha` | 判定の対象と固定点 |
| `action_tags` | 取得時点に上流リポジトリで確認した Git タグのコミットと取得エラー |
| `acquisition` | 取得元、取得日時、オフライン再生の有無 |
| `complete`、`errors` | 一覧、取得エラー、全件分類に必要なデータの有無 |
| `prs[].pr`、`comparison` | PR 番号・状態・日時・リポジトリ・ブランチ・マージ可否と head、base、merge-base、develop の SHA |
| `mergeability` | GitHub の報告値、報告の PR base/head SHA、取得した develop との照合結果 |
| `files`、`other_changes` | 変更ファイルと、依存更新で説明できない差分の有無 |
| `dependencies[]` | 依存の位置と名前、更新元・更新先・develop の ref、バージョンと、その根拠・不確実性 |
| `application`、`relationship`、`related_prs` | 適用状況、PR 間の関係、比較 SHA・根拠つき関連 PR |
| `risk`、`risk_reasons`、`uncertainty`、`next_step` | リスク、その理由・証拠欠損、推奨する次の対応 |

更新種別は `patch`、`minor`、`major`、`prerelease`、`downgrade`、`same`、`added`、`removed`、
`unsupported`、`unknown` です。範囲、Python の epoch・post 等は順序を確定せず `unsupported` とします。
通常の順序比較は厳密な三部分の数値で行い、`zero_major` は種別と独立です。

個々の適用状況は `unapplied`、`same_applied`、`newer_applied`、`inconsistent`、`unknown` です。
PR 全体では、全変更が適用済みなら `applied`、適用済みと未適用等が混在すれば `partially_applied` です。
ほかに `unapplied`、`inconsistent`、`unknown` があります。部分適用は人間確認とし、適用済みの依存の
ファイル・名前・PR の対象版・develop の版・一致またはより新しい版の根拠を記録します。取得や再確認に失敗した
場合、取得済みデータからの暫定結果は `observed_application` に残します。

`mergeability.reported` は取得した PR の base/head に対応します。base SHA と固定 develop SHA が異なる場合、
`develop_status` は `base_mismatch` となり人間確認へ回ります。SHA が一致する場合に限り、GitHub の報告に
応じて `mergeable`、`not_mergeable`、`unknown` と記録します。この判定は更新種別と適用状況から独立しています。

PR 間の比較は、エコシステム、manifest、位置、名前、更新元、更新先、現在の develop と追加変更を確認します。
両 PR の全変更が一致すれば `duplicate`、一つ以上の順序付けされた更新がより新しく、残りもカバーすれば
`successor_candidate` です。いずれかの PR に Draft、競合、古い base、追加変更、Major・0.x・重要ファイル
など人間確認の理由がある場合は、PR 全体の判定を保留し、どちらに理由があるかを出力します。
依存単位の一致や新しい更新先は `relations` に残ります。片方にしか含まれない依存があれば双方とも
`partial_overlap`、参照箇所は同じでも完全な関係を裏付けられない場合は `overlap`、
関係がなければ `none`、一覧が不完全なら `unknown` です。

リスクは `further_evaluation`、`human_review`、`unknown` です。追加評価候補は Jev のファイル許可
ポリシーと manifest precheck を通る、明示した Linter の 1.x 以上の patch 更新に限ります。
既存 Jev の承認候補判定には今回の 0.x・patch 限定条件を追加していません。
bootstrap、パッケージ管理ツール、Docker、Actions、CI・テスト、DevContainer、README 生成・共通取得処理、
Linter 設定、未知パス、ロックファイル、非対応形式、追加・削除、0.x、minor・major は人間確認です。
複数変更には最も保守的な条件を適用します。

`next_step` は `review_cleanup_candidate`、`further_evaluation`、`human_review`、`verify_evidence`
のいずれかです。#204 では未知値と欠損を拒否し、最新 head/base/develop、信頼済み CI の発行元と検証 SHA、
承認、競合、脆弱性差分を実際のマージ直前に再確認してください。

## 2026-12-11 の調査

GitHub の一覧と詳細、変更ファイル、固定コミットの Git オブジェクト、上流 Git タグを照合しました。
全15件が前回一覧と一致しました。比較時点の develop は `3f6a2496ff536c9a07107a1add5eda562ab1df13` です。
認証付きの REST 単独実行は HTTP 401、匿名取得は HTTP 403 で中断しました。GitHub コネクタで再確認した一覧、
詳細、変更ファイルを、ローカルにある同じ SHA の Git オブジェクトと照合したスナップショットを CLI で再生しました。

| PR | head SHA 先頭 | 変更 | 種別 | develop・対応 |
| --- | --- | --- | --- | --- |
| #137 | `4314808a6adf` | pip 26.1.1 → 26.1.2 | patch | 未適用・bootstrap |
| #145 | `88e522c52d57` | CodeQL upload-sarif 4.36.0 → 4.36.2 | patch | 参照箇所の移動・#173 と重複箇所あり |
| #156 | `079148a81460` | actions/checkout 6.0.2 → 7.0.0 | major | 対象7箇所すべて未適用 |
| #164 | `50b3179ce6b1` | pipx 1.12.0 → 1.15.0 | minor | 未適用・bootstrap |
| #166 | `339144fa8654` | cfn-lint 1.51.1 → 1.52.1 | minor | 未適用・人間確認 |
| #170 | `b74d4de37f54` | uv 0.11.16 → 0.11.26 | patch、0.x | 未適用・人間確認 |
| #171 | `36481c3d51d5` | docker/build-push-action 7.2.0 → 7.3.0 | minor | 未適用・Actions、競合 |
| #172 | `5ae8c21847b6` | docker/setup-buildx-action 4.1.0 → 4.2.0 | minor | 未適用・Actions、競合 |
| #173 | `74350b32e825` | CodeQL upload-sarif 4.36.0 → 4.36.3 | patch | 参照箇所の移動・#145 と重複箇所あり |
| #174 | `50073765cd4c` | setuptools 82.0.1 → 83.0.0 | major | 未適用・bootstrap |
| #184 | `bee34910baaa` | markdownlint-cli2 0.22.1 → 0.23.2 | minor、0.x | 未適用・人間確認 |
| #185 | `d0a3e9dc344f` | npm 11.16.0 → 12.0.2 | major | 未適用・パッケージ管理 |
| #189 | `d82a33fefc9c` | secretlint 13.0.2 → 13.0.5 | patch | 未適用・人間確認 |
| #190 | `1fd8215364ed` | SecretLint preset 13.0.2 → 13.0.5 | patch | 未適用・人間確認 |
| #191 | `e652bdddae42` | Amazon Linux のイメージタグ | 順序非対応 | builder と最終ステージで未適用・Docker |

Issue #145 と #173 は両方とも `DockerImageScan.yml` の `build-and-scan` / `Upload Grype report` の
`github/codeql-action/upload-sarif` を更新します。旧 pin は `7211b7c8077e`、更新先はそれぞれ
`8aad20d150bb` と `54f647b7e1bb` です。develop では旧 step がなく、`PRValidation.yml` の
`publish-sarif` に旧 pin が残ります。両 PR は競合しており、完全な後継候補には分類しません。

Issue #156 は DockerImageScan、DockerfileLint、GitHubActionsLint の2箇所、MarkdownLint、Shellcheck、
yamllint を変更します。7箇所とも旧 pin `de0fac2e4500` のままです。DependabotJevReview と
JevReviewTests の v7.0.1 は別の参照です。#189 と #190 は別パッケージなので独立した更新です。
Issue #191 は builder と最終ステージの両方で `2023.11.20260526.0-minimal` から
`2023.12.20260909.0-minimal` に更新します。develop の両ステージに旧タグが残っています。

全体は未適用13件、参照箇所の不整合2件、適用済み・部分適用0件です。完全重複と完全な後継候補は0件です。
2026-12-12 のレビュー対応で同じ証拠を再生した結果、#189 と #190 は追加評価候補から人間確認へ変わりました。
GitHub がマージ可能と報告した base SHA は両方とも `23b929d2d91f0a1733899a83673fbd4317f9a470` で、
固定した develop SHA と異なります。新しい推奨対応は人間確認15件、追加評価・整理候補・判定不能0件です。
同日に GitHub コネクタで15件の一覧・head・base と develop SHA が前回と同じであることを確認しました。

## 活動停滞の調査

**確認済み**。通常の PR は GitHub Actions 5、pip 5、npm 4、Docker 1 件でした。最新作成は
Issue #191 の 2026-09-10 06:54 UTC です。デフォルトの `main` と `develop` の設定は同一で、
対象ブランチ `develop`、daily、cooldown 7日間、PR 上限の明示なしです。
GitHub の既定上限は通常更新5件で、セキュリティ更新の上限は別に10件です。
設定対象の manifest は Git の develop に存在し、#191 の本文には、
レジストリから公開日を取得できず cooldown を適用できなかった旨の記録がありました。
[Dependabot 設定リファレンス](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference)

**原因候補**。Actions と pip は通常 PR が上限に達しています。npm と Docker は上限未満です。
最後の PR 作成から90日を超え、古い PR が未処理です。GitHub は一定期間に対象の人間操作がない場合に
更新を一時停止し、古い PR の rebase も制限します。公開情報から未記録の手動実行や設定操作の有無は
分かりません。cooldown 7日間や上限だけで全エコシステムの停止は説明できません。
[Dependabot 更新の一時停止条件](https://docs.github.com/en/code-security/reference/supply-chain-security/troubleshoot-dependabot/dependabot-updates-stopped)

**未確認と対応**。運用アカウントでの有効状態、停止バナー、エコシステム別の最終ジョブ日時・結果、
ジョブが検出した manifest、レジストリ接続・依存解決エラーは未取得です。
リポジトリの書き込み権限を持つ担当者が **Insights → Dependency graph → Dependabot →
Recent update jobs → View logs** で各 manifest の実行結果を確認してください。
**Settings → Advanced Security → Dependabot** で有効状態と停止バナーを確認してください。
記録をもとに未処理 PR とジョブのエラーを確認し、上限の変更や手動更新は別途判断します。
[Dependabot ジョブログの表示](https://docs.github.com/en/code-security/how-tos/view-and-interpret-data/view-dependabot-logs)

## CI と後続評価

[PR Validation](pr-validation.md) の Docker-free ジョブが分類器・設定・テストをオフラインで検証します。
CI は GitHub API、Jev、書き込みトークンを必要としません。
Issue #207 へは部分重複、タイトルと manifest の相違、0.x、重要ファイル、情報欠損、古い SHA の負の対照と、
CodeQL の移動、checkout の参照箇所の違いを還元します。レビュー対応では部分適用、古い base の
マージ可否、外部スナップショットの矛盾、双方向の部分一致、高リスクの後継候補を追加しました。

## Workflow の更新分類

`workflow_versions_only` は完全な PR 取得結果について、全変更が既存 Action の
固定 SHA の更新であり、上流タグで確認した数値版が増加した場合に限り真を返す。
SHA と版コメントの版部分だけをマスクし、参照先、順序、空白、その他の設定を比較する。
コメントが両側にない箇所には、同じ PR の同じ Action（サブパスを含む）と
旧新 SHA の組に対して明示タグで一意に確認できた版だけを共有する。
不一致や取得失敗を補完しない。0.x は更新種別と別に記録する。
候補ポリシー v1 では Workflow は引き続き人間確認対象となる。
