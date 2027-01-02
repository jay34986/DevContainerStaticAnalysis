# E-9 方針と E-10 読み取り専用 Gate

関連 Issue #198、#204、#218 のテスト中心の案 B を採用する。通常マージは停止中。
依存更新の滞留を減らし、運用で発見した問題は Issue、修正、回帰テストで追跡する。

## 実行条件

導入後、信頼済み develop のクリーンな checkout で Python、PyYAML と読み取り専用の
GH_TOKEN または GITHUB_TOKEN を使い、ルートから `python -B -m scripts.final_gate 246` を実行する。
base と merge の Git オブジェクトを取得しておく。PR コードを checkout、import、実行しない。
独立したプロセスで起動し、PR 由来の環境変数、依存、キャッシュや判定 JSON を渡さない。
develop と異なる検証コード、余分な pyc も HOLD。必要権限は Contents、Pull requests、Actions、Checks の read。
上流公開タグの参照も必要。全候補を再収集するため API 残量と 600 秒の制限に注意する。

終了値 0 と evaluation=PASS は先頭5条件の診断成功を示す。失敗や出力欠損は HOLD。
execution_safety は常に停止し、decision=HOLD、merge_authorized=false。終了値をマージ許可に使わない。

| Gate | 従来の診断・実験 | E-10 |
| --- | --- | --- |
| candidate_policy | v2 | 同じ全件収集、対象、差分、タグと SHA、重複・後継、最新性 |
| trusted_ci | 構造検証と別署名・実行環境の保証を分離 | GitHub の発行元、最新 Run・attempt、Job・step、両 CPU、CodeQL と5 ZIPの再検証 |
| approval | Jev 署名、個別 review と receipt | 候補とテスト、差分、再照合の成功で許可 |
| vulnerability_delta | 残存 Critical は例外なしで review | v3 は同一 instance の不変 Critical を記録 |
| revalidation | 実験用の再観測 | 全候補、develop、head、merge と CI を再取得し、期限内の一致を要求 |
| execution_safety | merge_control の模擬実行 | 書き込み経路なし、停止固定 |

PRValidation、NativeInputs の Testinfra と CodeQL の必須 step が成功した範囲で更新 Action を確認する。
push 専用の変更は同じ Action と同じ更新先 SHA が PR 側でも実行された場合のみ対象。
これは push 固有の設定や Action 内部の正当性までは証明しない。
未検証は HOLD。Major の一律除外は追加しない。Jev は判断不能時の調査補助に限り、拒否を覆せない。
独自署名、Jev 証拠、receipt、merge_control は検証資産に限定し、本番判定は一本化する。

## 差分契約

同一 DB、48 時間未満、CPU 別に SBOM、Grype と SARIF を再照合する。
新規・悪化 Critical／High は件数や解消と相殺しない。解消と不変 High は従来どおり記録する。
Unknown、修正状態 unknown、曖昧な対応は HOLD。Medium 以下の扱いは維持する。
Issue #232 で actionlint 等と OS 側 npm を継続管理し、公式修正版を通常 CI で評価する。
独自ビルド、パッチ、再配布、機能削除、個別例外の反復はしない。E-10 は例外設定が空の場合のみ評価する。

候補 v2 は固定。比較 JSON の delta_policy=3 を再計算結果と照合する。
final-gate/read-only/v1 の digest は契約名、develop SHA、候補 digest、比較ルールを束縛する。
旧証拠、診断の unknown、署名の有無、ZIP digest、Job 成功のいずれも単独では許可にならない。

PR #246 Run 53265658035 attempt 1 の base 18451708540／18451934999、merge 18453250271／18451644363
（amd64／arm64）、comparison 18452349916 を取得。GitHub digest と内部ハッシュを照合し、
旧版で当時の時刻を用いて replay した比較行を v3 で再集計した。両 CPU 合計で不変 Critical 10、
High 412、Medium 238、Low 42。review から clear に変化した。旧契約のため PR は HOLD のまま。

## E-11 設定案（未適用）

| 項目 | 現状 | 変更と理由 | 残存リスク |
| --- | --- | --- | --- |
| Strict | develop の ruleset 29414477 は false | Strict を有効化し古い base のままのマージを抑止 | 更新待ちの増加 |
| 必須チェック | PR Validation Gate、Actions 15368、別途 CodeQL | 独立した発行元の最終チェックを追加し同名偽装を防ぐ | Actions ID だけでは workflow を識別できない |
| Auto-merge | 無効、個人所有 | 必須条件を確認後に有効化。queue は不要 | 予約後に条件や停止状態が変わる |
| 主体 | E-10 は read のみ | 信頼済み App に Checks write、予約側に Contents と PR write を限定付与 | 権限漏えい、bypass は付けない |
| Update branch | 常時提案は無効 | 遅延時のみ expected_head_sha 付きで更新し CI を待つ | 競合、再発火漏れ、連続更新 |
| 対象 | v2、承認必須数 0 | 同一 repo の対象 bot だけ予約。対象外の手動経路もチェックで区別 | 必須化による一般 PR の停止 |
| 停止・復旧 | 書き込みなし | 停止時は発行と予約を止め既存予約を解除。復旧時は停止原因を確認し再収集 | 解除との競合 |
| develop 更新 | 手動診断 | push と PR 更新で旧判定を失効し全対象を再評価 | 同じ head の古い成功、通知漏れ |

標準チェックだけでは DB 期限や同一 head の再実行を保証できない。
予約の確実な失効を担保できない場合は、直前再検証と head SHA 指定の限定 Merge API を比較検討する。
