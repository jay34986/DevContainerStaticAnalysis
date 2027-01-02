# SF-06D 自動マージ実行制御と検証記録

2026-12-13 UTC、#218 / #204。実運用は不可。Jev 自動承認とマージは別々に保留。
本変更の範囲は読み取り検証と隔離実行。実 PR への書き込みアダプター、起動 workflow、鍵や権限は追加していない。
実行テストの成功は環境の認証、例外承認、実効保護を意味しない。

## 実行経路

- 再生は [候補判定](merge-policy.md) の replay。保存データだけを使い、最終不許可。
- 実取得は保護されたクリーンな環境で、対象限定の読み取り GH_TOKEN を秘密ストアから供給し
  `python -B -m scripts.merge_evidence` を実行。出力は非公開保管し、complete、origin、freshness、
  各 PR の reasons、gates と merge_authorized=false を確認する。トークンなしでは匿名取得になる。
  実行前にインストール ID または認証ユーザー、権限、残り API 枠を別途確認する。
  全件取得、ページング、固定 manifest、関係再計算、一覧・develop 再照合に失敗したら全件保留。
  401/403/429・通信断では成功へ補完せず、原因と再開可能時刻を確認して最初から再取得する。
- 隔離系は scripts/merge_control.py の Simulation。既定 off。isolated 以外は入口と send で停止する。
  send はリストへの記録のみ。試験では API、時計、モデル、保護、CI、差分検証器を模擬し、一時 Ed25519 鍵と SQLite を使う。
  実データを渡せる実行 CLI はない。試験オブジェクトを特権環境に持ち込まない。
- 実運用は未接続。環境変数やフラグでは開始できない。以下の条件をすべて満たし、別途レビューした配備が必要。

## 信頼境界と選定

> 2026-12-13 の #235 再評価で以下の初期推奨を変更した。[実測と所有者作業](trusted-read.md) を優先する。
> hosted と読み取り専用トークンで候補を絞り、人間確認を残す。VM・App は費用対効果を再審査する場合のみ比較する。

小規模なためビルドは GitHub-hosted の使い捨て環境、特権境界のみ独立した短命 VM と対象限定 App を推奨する。
候補ゼロの期間は配備を見送る。以下は目標構成。各役割で PR 由来 JSON、アーカイブ、ログは未信頼入力。

| 主体 | コード・認証・秘密 | 入力と信頼できる出力 |
| --- | --- | --- |
| 未信頼ビルド | hosted、contents read、秘密なし | PR を両 CPU で実行。ZIP は検査対象 |
| 独立観測者 | 承認済み VM、短命 ID、成果物署名鍵 | VM 外の checkout・upload 観測、再スキャンから署名 |
| Jev 評価 | 固定イメージ、read、Jev API・評価鍵 | 確定 manifest と Profile から署名評価を非公開 outbox へ |
| 対応発行者 | 別 VM、PR read、対応鍵 | 直接応答と最新 review・評価台帳から署名 |
| 検証者 | 固定コード、read、固定公開鍵のみ | 生 API と取得バイトから短命な操作別判定 |
| 承認 App | 専用 ID、pull requests write | 予約した head の review ID を返す |
| マージ App | 別 ID、contents write、bypass なし | 一度だけ sha を指定し結果を返す |
| 台帳管理者 | 専用サービス、DB の唯一の書込者 | 状態、操作 ID、試行 ID、独立追記監査と世代を保存 |

検証には Metadata、Contents、Pull requests、Checks、Actions の read と保護監査用 Administration read を分離する。
所有者承認＋Jev は初期検証用。定常方式と承認算入は未決定。所有者の代行を行わない。

- hosted は保守が少ないが実行時間を消費し、ビルド内の秘密は保護できない。
  [Artifact Attestations](https://docs.github.com/en/actions/concepts/security/artifact-attestations)
  と OIDC は長期鍵配布を減らす。利用プラン、可視性、issuer、audience、subject、workflow SHA 制約を確認する。
  ビルド出力の由来が分かっても全パッケージの収録までは示せない。
- [JevEvidence](jev-evidence.md) のラベル・if だけでは他 workflow の侵入を防げない。
  専用使い捨て VM はイメージ更新・廃棄・監査費用がかかる。常駐鍵は置かず、独立制御面で
  repo ID、主体、ref、workflow と SHA、起動イメージ・依存・設定の測定値を許可リストと照合してから短期供給する。
  PR のモジュール、設定、キャッシュ、依存をロードしない。測定した承認済みリビジョンと develop の対応が取れるまで
  trusted_code_sha は null。試験の runtime 署名は合成した観測の整合性のみ検査する。
- App は権限・監査主体を分けられるがインストールと鍵管理が増える。用途・承認者 ID ごとに鍵を別管理し、
  公開鍵と有効期間を保護設定に固定する。更新は二者確認し、失効時は進行中の許可も破棄して再評価する。
  例外鍵を発行鍵と共用しない。プラン不足を PAT で回避しない。

## 判定と費用制御

1. controls でモード、停止、権限、排他、[保護モデル](branch-protection.md) を検査する。
   candidate_policy は jev.candidate で全件再計算。trusted_ci は [CI](trusted-ci.md) の inspect で
   分類器の和集合、最新 run・attempt、job、step、producer、checkout、tree を照合する。
2. plan で再照合後に対象と通常 CI の digest で模擬要求を一意化する。別候補・新 base には再利用しない。
   本番評価は統合 CI の自然発火結果だけを使う。以下の別要求は隔離シミュレーションに限る。再実行は古い対象や部分再実行の危険がある。
   [dispatch](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)
   は既定枝への掲載と [Actions write](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
   の確認が必要。main に差分・Jev 証拠定義なし。
   [イベント再発火制限](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
   があるため、push CI を確実に観測できる主体を実証する。将来は専用制御面で要求を永続予約し、実行側で再取得する。
   現在の delta.inventory は pull_request 専用。dispatch 対応には別途対象照合と契約レビューが必要。
3. vulnerability_delta は [差分検証](vulnerability-delta.md) の verify に同一 PR Validation の両 CPU の base/merge、
   比較の計5 ZIP を渡す。run、attempt、job、SHA、tree、digest、署名、画像、設定、DB を照合し、
   保存結果から生の差分を再計算してから正規例外を適用する。clear に加え独立観測を要求する。
   実 SBOM 再生成、4 SBOM の同一展開 DB での Grype 再実行、BuildKit の個別 FROM、外部入力固定は未実証。
   欠損・可変入力・DB 不一致は unknown。再利用には同じ生成元・CPU・tree・入力・設定・鮮度と再スキャンが必要で見送る。
4. 全件再取得後に issue、prepare/reserve、直前再検証、start、pending、模擬承認、bind、verify。
   approval は署名 Profile、モデル閾値、実主体・権限、review ID、commit、最新状態、台帳対応に加え算入を要求。
   試験の算入は模擬。実 outbox 受渡しは未接続。診断の matched や署名だけで昇格しない。
5. revalidation で同一対象を再収集し execution_safety で保護・停止を再確認する。
   対象には repo ID、PR、head/base/develop/merge、ポリシー版・digest、通常 CI 定義・tree を含める。
   差分詳細も同一署名に固定。取得600秒、CI開始24時間、DB構築48時間、Jev評価10分、例外最大30日を個別照合。
   check_gates で必須集合と各時刻を検査し最短期限までに一度だけ送信する。
6. [merge API](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) の sha は head 用。
   base 競合には strict、stale dismissal、必須 Gate 発行元固定、強制更新・削除禁止、bypass なしが必要。
   Actions concurrency と SQLite は手動操作を止められない。Queue はプラン・merge_group と検証 tree の再対応が未確認。
   外部更新を含む排他を保証できなければ停止する。
7. post_merge は merge commit 方式限定。merged PR、両親、tree、develop、最新 push と全11ジョブを読み直す。
   欠落、実行中、取消、失敗、期限超過では即停止。自動待機なし。成功後も最新 base の全件再取得まで排他を維持する。

## 台帳・停止・復旧

checking → approve_reserved → approve_pending → bound → merge_reserved → merge_pending →
monitoring → complete。対象 digest が主キー、未完了はリポジトリ全体で一つ。遷移と監査は同一トランザクション。
外部送信と SQLite は非原子的。送信前に pending を確定し、失敗時は再送しない。

- 送信前に未使用と立証できる期限切れ、確定拒否は failed 等を確認し、所有者が再評価を判断する。
  自動解除しない。bound 後の失効は新証拠に対応付けず人間確認。
- 通信断、応答喪失、クラッシュ、署名・outbox・監査失敗は pending、unknown 等を保全。
  review 一覧が空でも再送しない。新しい head/base、別操作 ID、再起動でもロックを残す。
- 緊急時は発行と App トークン供給を停止し、新規処理を遮断。送信済みは追跡を継続。
  PR、review、コミット親、tree、develop、Actions、App 監査と非公開台帳を突合する。
  巻き戻し検出用の独立世代証跡がなければ復旧不可。DB リセットや自動 rollback はしない。
- 試験通知は alerts のみ。配備時は所有者が非公開通知先を決定し、操作 ID・停止段階・時刻を送る経路を設定、
  配信失敗時の別経路も試験する。所有者が結果確定と障害解消を確認してから全ゲート再評価。
  実通知、復旧コマンド、外部世代照合は未実装。
- リポジトリには縮小対照・期待値・run ID と本記録を残す。ZIP は期限付き Actions 成果物。
  トークン、鍵、評価原文、outbox、SQLite、監査バックアップはアクセス制限付き別保管。

## 有効化チェックと受入照合

| #218 本文順 | 実装・試験 | 分類と残件 |
| --- | --- | --- |
| 1 実例 | test_risk、test_ledger | 部分。#232 最新再スキャンは所有者作業 |
| 2 両 CPU | evidence、test_six_receipts | 部分。独立発行未確立 |
| 3 Jev | simulate、test_timeout、test_crash | 部分。実 outbox、隔離、鍵、算入未確認 |
| 4 真正性 | witness、test_invalid | 部分。実行イメージ・発行者認証未解決 |
| 5 6ゲート | check_gates、test_gate | 部分。認証 REST 完走未確認 |
| 6 既定 OFF | controls、test_disabled、test_dry | 隔離確認。実書込なし |
| 7 異常停止 | test_change、test_lock、test_audit_failure | 部分。外部巻き戻し対策未解決 |
| 8 結果 | post_merge、test_final_base、test_post | 部分。実監視・通知未接続 |
| 9 実環境 | 下記実測 | 部分。保護なし、認証不足で有効化保留 |
| 10 親受入 | 本表と PR | 部分。親の最終判断待ち |

Issue #204 本文順。1 最新リスクは未完、2 両 CPU は隔離確認、3 真正性不足で保留、
4 分類・6 README・7 検証基盤の改変拒否は test_merge_policy、test_merge_evidence と既存 CI で維持。
5 認証実取得は未完。8 同一 DB・9 例外は test_delta_evidence、test_vulnerability_delta で隔離確認。
10 実測の適用範囲は全候補の両 CPU、例外なし。11 理由表示は既存 dry-run、
12 失敗停止は隔離確認、13 最小権限は実主体未確認、14 既定 OFF と停止・15 保護提案は文書化済み。

- 実環境確認済み。下記 SHA と保護不足、既存 CI の履歴。保護不足は阻害条件。
- 隔離確認済み。6ゲート、期限、二重予約、成否不明、停止、結果照合。
- 設計・実装済みで実環境未確認。候補再取得、署名検算、厳格なマージ後検査。
- 所有者作業。main への通常リリース要否、App 導入と最小権限、必須レビュー・strict・bypass 監査、
  Jev 方式・閾値、両 CPU 最新評価、残存リスク・例外、運用費と担当者、通知と復旧訓練を決定する。
  Jev とマージはそれぞれ明示承認するまで OFF。
- 未実装・未解決。独立発行・失効管理、保護イメージと依存の認証、実 dispatch、実書込、外部排他・台帳世代。
  未確認が一つでも残れば運用不可。

## 実環境の読み取り記録

開始 develop `60bc57263a0fdcf81922c27d62ff37b91aa2e01b`、main `420abd3ae28612ec027a354b884862fc97f97b5f`。
公開 REST は両方 protected=false、rulesets 空。保護詳細と Actions permissions は401。
GitHub 接続 login jay34986、検索1回と PR 詳細15回（詳細並列2.024秒）。検索の完全性は保証しない。
全件 base 不一致。次の順は PR、head、base の先頭12桁。

```text
191 e652bdddae42 23b929d2d91f
190 1fd8215364ed 23b929d2d91f
189 d82a33fefc9c 23b929d2d91f
185 d0a3e9dc344f 23b929d2d91f
184 bee34910baaa 23b929d2d91f
174 50073765cd4c 23b929d2d91f
173 74350b32e825 23b929d2d91f
172 5ae8c21847b6 23b929d2d91f
171 36481c3d51d5 23b929d2d91f
170 b74d4de37f54 23b929d2d91f
166 339144fa8654 23b929d2d91f
164 50b3179ce6b1 23b929d2d91f
156 079148a81460 23b929d2d91f
145 88e522c52d57 68dfffec3cef
137 4314808a6adf 9e615de862f0
```

直接 REST の認証は401。接続の資格情報は収集器に渡せない。匿名収集 07:34:31–49 UTC、
17.407秒、get 70回中取得失敗19回、全15件 candidate_policy=revalidate、確定候補0、除外確定0、
残り5ゲート未成立。承認・マージ・追加起動・PR変更0。公開一覧の直後は残り53。認証枠、反復コスト、
実際の期限切れ率は不明。#190 の接続 review 取得0.723秒、空。未実行の証明には使わない。

Issue #233 の run 49080872636 は接続で11ジョブ成功、SHA 検索では空。post_merge の公開再照合は403。
49079465064 / 49079389142 の成果物一覧0.653 / 0.592秒、対象6 ZIP の API サイズ計15,083,271 bytes。
接続で並列ダウンロード参照取得4.186秒。ローカル実バイト検算、再スキャン、真正性は未確認。

[過去実測](212-integrated-validation.md) は312/273秒、比較7秒、再検算約36秒。
Issue #233 参考は通常199秒・runner 275秒、追加467秒・runner 1296秒、DB 約104秒、計1571秒。
15件全件起動と比較した回避上限は仮に19,440 runner 秒。実節約額は不明。
直列なら追加診断だけで候補数×467秒が目安。600秒から残る133秒に依存せず長時間工程後に再取得する。
Jev はその後に開始。失効時は再評価し、残り時間で再検証できない場合は人間確認。

Issue #232 は open。両 CPU 各305（Critical 5、High 187、Medium 95、Low 7、Unknown 11）は過去値。
全 Critical を除いても High 374、Unknown 22 が review。例外0。Go、npm、arm64 警告、展開 DB 差、
各実体の対処期限を最新 develop で再調査する。過去のマージは例外の根拠にしない。

## 再現と変異記録

```bash
python -B -m pytest -p scripts.ci_pytest tests --ignore=tests/docker_image_test.py
python -B -m pytest tests/test_merge_control.py
python -B -m scripts.mutate_merge_control
```

初回提出時の Docker-free 1005件、97サブテスト成功。追加87件。test_success は一時鍵と模擬 API で承認1、マージ1。
単発の関数累積時間は全体68.17ms、候補評価9.85、evidence 22.20、issue 4.99、prepare 5.53、
bind 8.21、verify 24.55、遷移0.09、ゲート照合0.01ms。入れ子を含む。実モデル・runner 費用は未測定。
Issue #225、#226、#217 の test_risk は合成対照。test_ledger は実測 TSV の縮小再生。

一時コピーで CASES 順に一箇所だけ変更。初回4、7、9は後段拒否で終了0、失敗0。
停止理由まで検査して再実行した。以下は全行終了1、失敗1、実 API 0。A は模擬承認、M は模擬マージ。

| 番号 | 変異 | テスト | 模擬副作用 |
| --- | --- | --- | --- |
| 1 | 必須集合無視 | gate missing | AM |
| 2 | unknown 許容 | gate unknown | AM |
| 3 | pass 取込 | invalid pass | AM |
| 4 | コード照合なし | invalid code | なし |
| 5 | 対象混在 | gate mixed | A |
| 6 | 成功 run だけ選択 | latest failed | なし |
| 7 | CPU 集合無視 | invalid cpu | なし |
| 8 | 観測署名省略 | invalid witness | AM |
| 9 | 承認期限無視 | gate expired | A |
| 10 | start 省略 | success | なし |
| 11 | dry-run 許可 | disabled dry_run | AM |
| 12 | OFF 無視 | disabled off | AM |
| 13 | 最終 base 無視 | final_base | AM |
| 14 | sha キー欠落 | success | AM |
| 15 | 不明時再送 | timeout merge | AMM |
| 16 | 一意制約削除 | lock | なし |
| 17 | job 結果無視 | post job | AM |
| 18 | 種別・検証器照合なし | substitution reuse | A |
| 19 | 送信直前 pending 省略 | last_send revoked | A |
| 20 | 再接続時の未完了照会なし | reopen approve | A |
| 21 | 発行記録照合なし | substitution replace | AM |
| 22 | 種別・発行記録の照合ブロック省略 | substitution reuse | AM |
| 23 | push attempt 不問 | push_checks attempt | AM |

### PR 234 独立レビュー後の検証

対象は初回 head `89c2de8adf6f709cfffa3d6434097f12e84394df`。追加32件、統合計119件。Docker-free 1037件と97サブテスト成功。
変異1–17を再実行し、18–23を追加。23件とも終了1、各1件失敗、外部書き込み0。
表の呼出列は変異を入れた場合のみ。5は初回 AM から A に変化し、試行内の発行記録照合でも停止した。

- 18は別ゲートからの流用を発行記録で拒否。20は最初の承認後に再接続し、事前照会を抜くと DB 制約で停止。
  いずれも個別検査の欠落を検出し、誤マージ・再送はない。9も後段で停止する。
- 19は失効した承認の模擬送信が発生。21、22は差し替え・流用で模擬マージまで進んだ。
  23は正常な模擬マージ後に異なる attempt を誤受理。試験で各障害を検出した。提出コードではすべて拒否する。
- 実行時間の比較には初回の測定値を流用しない。最新試験は上記コマンドで再実行できる。

### 証拠発行と承認の境界

最終検証ごとに空の _Attempt を作る。候補の全件再計算、通常 CI、差分・観測署名を照合してから
triage、CI 詳細、差分詳細の各 digest を記録する。最新 review と算入の確認後に評価 ID・署名済み対応証拠・
検証結果、直前の対象再取得後に対象と identity、controls 後に操作 ID と保護状態をそれぞれ記録する。
同一内容の重複発行を拒否する。各 Observation は種別、検証器、対象、証拠 digest、取得・検証・期限を保持する。
check_gates は必須集合、時系列、検証器と種別、同一試行で発行されたオブジェクトであることを検査する。
外部の pass、辞書、別ゲート、コピーで置換できない。Python 内部の信頼済み呼出順を前提とする隔離試験であり、
同一プロセス内の悪意あるコードや実環境の発行者を認証する仕組みは未確立。dry-run の trusted_code_sha は null。

承認は start と最初の pending 確認後、send が approve_pending を監査とともにコミットする。
対象と評価 ID、tree、最新 PR・head/base/develop/merge、Jev の操作・試行 ID、pending、失効、期限を再照会し、
モード、停止、保護、実行予約と最短期限を再確認する。送信直前の11異常対照で模擬承認0、マージ0。
ローカル確定と API は分散トランザクションにならず、照会から送信の間の変更には外部排他と配備側の制御が必要。

### ファイル SQLite の実測

一時 DB で次の4件を単独実行し合計0.51秒。各時間は pytest の call でセットアップを除く。

```bash
python -B -m pytest tests/test_merge_control.py -k 'reopen or connections or subprocess' --durations=0
```

| 試験 | 秒 | 結果 |
| --- | ---: | --- |
| approve_pending | 0.04 | 承認1、マージ0。再接続後の追加0 |
| merge_pending | 0.07 | 承認1、マージ1。再接続後の追加0 |
| 2接続 | <0.005 | 書込中は locked、確定後は一意制約。監査失敗時は遷移も取消 |
| 子プロセス | 0.11 | 確定後 os._exit(37)。親で merge_pending と監査を確認、送信0 |

両 pending で DB を閉じて再接続し、初期化の再試行が失敗しても状態が残ること、同一 PR と別 PR・
更新 base が入口で拒否されることを確認。子プロセスは遷移の永続化だけを試験した。
電源断、ストレージ障害、複数ホスト、外部永続化、DB 巻き戻し検出は未検証。

### マージ後確認の状態

push は #216 と verify_checks を共有する。suite、GitHub Actions producer、check と job の対応、
時刻、attempt を照合する。PR の変更パス判定と異なり、push は全11ジョブを必須とし、ローカル定義の
step 名と順序・成功を確認する。PR 専用 README 分類 step は push の必須集合から除く。
実行時にロードされた workflow の真正性、実 checkout の独立観測は未確立。

| 状態 | 観測 |
| --- | --- |
| not_started / running | run 未登録・待機中 / 実行中 |
| failure / cancelled / skipped | 最新 run の失敗・取消・省略 |
| timed_out / expired | GitHub の時間切れ / 24時間境界以降 |
| subject_mismatch / future | 対象不一致 / 未来時刻 |
| その他の検証エラー | 証拠不足、署名元・job・step・check の不整合等 |

成功以外は monitoring を保持して停止し、後続候補に進まない。未開始の待機期限設定、再ポーリング、
監視 workflow、実通知は後続作業。run 未登録だけから期限超過を推定しない。
