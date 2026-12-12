# DevContainer のネイティブ比較（#211）

## 実行方法と境界

通常の PR Validation は引き続き amd64。image の名前、devcontainer-security、
develop 専用 SARIF 公開、ゲート、保護設定は変更しない。
比較は書き込み権限・Secrets なしの NativeComparison.yml で行う。
デフォルトブランチに存在すれば Actions の Run workflow から対象 ref を選択する。
それ以前も同じ tree を再現できるよう、明示的な検証用 ref だけ push を受け付ける。

```bash
git push origin HEAD:refs/heads/native-validation/issue-211
git rev-parse HEAD HEAD^{tree}
```

既存 ref を巻き戻さず、新しい検証には別の末尾を付けてもよい。
両方とも DockerImageScan.yml を呼び出し、fail-fast は false。
片方の失敗時も他方を調査できる。再実行は attempt 混在を避けて全ジョブで行う。
単独の手動実行は DockerImageScan の architecture を選ぶ。通常の arm64 単独実行も成果物は別名。
比較は gate 外で、実行されなかった場合は未評価。

[標準ランナー](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) は
[公開リポジトリでは無料](https://docs.github.com/en/billing/concepts/product-billing/github-actions)。
ubuntu-24.04 と ubuntu-24.04-arm はともに 4 vCPU、16 GB RAM、14 GB ディスク。
[上限](https://docs.github.com/en/actions/reference/limits) はジョブ 6 時間、標準同時枠は
Free 20、Pro 40、Team 60、Enterprise 500。所有者の実契約・空き枠・請求額は未確認。
このジョブは 30 分で打ち切る。実測時はいずれも Docker 28.0.4、Buildx 0.39.1、
BuildKit 0.35.2、Python 3.12.3。固定した checkout、Buildx、build-push、upload は両方で動作。
[イメージ更新](https://github.com/actions/runner-images) に伴うツール差に注意。

## 初回実測（2026-12-12 UTC）

[run 48971471125](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48971471125)
attempt 1、push c52f76f391c7a1b17276d9cbad15efc42ee30e6c、
tree cda4238858eeddd464f78b418fb43ff8d787ed58。以下は初回の参考値。
最終提出版との対応は PR 本文に記録する。

|項目（時間は秒）|amd64|arm64|
|---|---:|---:|
|job ID|150623073456|150623073742|
|checkout / Buildx|4 / 9|0 / 6|
|cold（load を含む）|87|113|
|うち Docker import|8.2|19.4|
|warm（load 込み）|1.76|1.92|
|ローカル cache GB|1.741|1.934|
|scanner 導入 / DB 取得・検算|4 / 92|3 / 95|
|SBOM / scan / upload|15 / 4 / 2|16 / 4 / 1|
|Testinfra 導入 / 収集 / 実行|5 / 0 / 12|4 / 1 / 14|
|収集 / 合格|33 / 33|33 / 33|
|job 合計|254|273|
|image bytes|1124821576|1229465104|
|security artifact ID|16615506711|16615313871|

Jobs API の秒丸めを含む。最初の開始から比較終了まで 291 秒、比較 14 秒を含む
合計 541 runner 秒。ピーク 2 枠。比較成果物 16615656545 と両 security ZIP の合計約 3.93 MB。
Docker build record は別途約 0.29 MB。保存はリポジトリ設定に従う（公開では通常 90 日、1〜90 日）。
再実行は外部配布元へのアクセス、枠、保存量を再消費する。

### ネイティブ確認とパッケージ

X64 / x86_64 / linux/amd64 と ARM64 / aarch64 / linux/arm64 を別々に検査。
ローカル socket、単一 docker-container ノード、build.ref、ロードした config ID、
コンテナ uname と実行ファイルのリンク先 ELF64 little endian e_machine（62 / 183）を照合。
QEMU のセットアップなし。actionlint・ghalint は amd64/arm64、Hadolint は Linux-x86_64/Linux-arm64、
ShellCheck・AWS CLI は x86_64/aarch64 を取得。全て展開、実行権限、バージョンと実行を確認。
Node、Python、rg も ELF 検査。8 Linter の正常・異常系を含め skip なし。
Dockerfile、未対応 CPU の拒否、固定値、npm 設定は変更なし。ルートに .dockerignore は存在しない。

Amazon Linux 2023 minimal の index と各 platform SHA256 は以下の順。

```text
index 25fb18d93f8f27b0812bdc61354ce1fd27f4aea43c5883b23590d1ccf4a35f61
amd64 a9320f1719a7d56c1f8018ec8f10d6d1078ad7f49c8bf681c5ee9068d10c0c86
arm64 9530dbe29d1e7953e4d1853a6e42596c91bd6ffddf3c1d841d3a4dab695e31ea
```

dnf update、明示 RPM、SPAL の ripgrep、locale 生成、pip/pipx、npm 導入は成功。
RPM 204 件ずつで名前・version-release 差なし。arm64 は約 105 MB 大きい。
ネイティブ配布物の違いは想定内だが、サイズ差の寄与率は未分解。
releasever=latest、wheel、npm の推移依存は取得時期でも変わる。再現時は
.devcontainer の両 requirements と package.json を直接依存として inventory.json の
インストールパス、SBOM の purl、RPM architecture と照合する。拡張子だけで ABI 互換性を推定しない。

### セキュリティ比較

Syft 1.44.0 の squashed CycloneDX、Grype 0.112.0 の JSON、SARIF、表を保存。
各ジョブで DB を取得後、自動更新を止め、展開済み vulnerability.db をスキャン前後に SHA256 検算。
取得時刻は acquired.txt、構築時刻は db.json。比較は valid な DB の配布 URL と
アーカイブ SHA256、構築時刻、schema、設定、スキャナ固定版、ソース tree、base index が一致する場合だけ行う。
[run 48972160902](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48972160902)
では同一配布物でも展開後の SHA256 が異なり、旧比較が停止した。
[Grype のインポート処理](https://github.com/anchore/grype/blob/v0.112.0/grype/db/v6/installation/curator.go)
はローカルで索引を整備する。差のあるバイトの原因までは特定していない。
展開後ハッシュは各ジョブの改変検査用とし、配布物が違えば両ジョブを再実行する。
この run の配布元は v6.1.10、2026-12-12T06:22:59Z 構築、
SHA256 2d4bbda8d937495a62940a73ccc7a7f960424fa2067ca081289f533424c5fddf。
両方で raw 490、ID 268、ID × 種類 × 名称 × バージョン 468。
Critical 10、High 301、Medium 151、Low 18、Unknown 10、全 490 が fixed（修正候補あり）。
別名は統合せず details の aliases、重複は locations と配列で確認する。
件数だけで安全性を決めない。#212 では両方を調査する。

- Go stdlib 1.26.1 の CVE-2026-27143、1.26.1/1.26.2 の CVE-2026-78663、
  GO-2026-6612、GO-2026-6604 は組み込み元の Go ツールと修正版を追跡する。
- npm tar 7.5.11/7.5.15 の GHSA-23hp-3jrh-7fpw は 7.5.19、
  pipx の uv 0.11.16 の GHSA-hq85-5cpj-mr62 は 0.13.4 が候補。
- High の例は Node.js 24.15.0 系 RPM の ALAS2023-2026-3330。24.22.1 系を調査する。

### キャッシュと障害調査

比較は no-cache、外部 import/export なし。同一 builder で別タグに再ロードし、
両方で CACHED 23 行を確認。永続キャッシュの転送時間・ヒット率は未測定。
通常は [GHA scope](https://docs.docker.com/build/cache/backends/gha/) を
devcontainer-amd64 / devcontainer-arm64 に分離。旧 buildkit は削除せず初回ミスを許容。
develop push のみ書き込み、現状 arm64 の永続 cache は育たない。
[既定 10 GB・7 日未使用で削除](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching)
のため両方の保存は eviction を増やし得る。

失敗時は native.json とログの Endpoint、node、FROM、ELF、取得 URL、dnf、pytest の順に確認。
devcontainer-security-amd64 / devcontainer-security-arm64 の evidence/metadata.json と
対象 SHA、run、attempt、digest を照合し、DB 更新境界なら両方再実行。
native-comparison の comparison.json で共通・片側・修正差を確認する。
報告書は自己申告であり認証済み証拠ではない。将来の SARIF 公開は検証済みの別ジョブで
category を platform ごとに分け、上書きがないことを事前検証する。

## 運用提案

|方式|発見時期とコスト|
|---|---|
|手動|必要時のみ。最小負荷だが実行忘れがある|
|定期|外部依存の変動を検知。変更との対応が遅れる|
|develop push|変更に対応するが発見はマージ後|
|対象 PR|マージ前に検出。対象判定の保守と並列枠が必要|
|必須化|未評価の混入を防止。遅い側や外部障害がマージを止める|

当面は手動比較を維持し、次段階は対象 PR の任意検証を推奨。
初回は並列で約 5 分だが DB 取得だけでも約 90 秒。反復測定とレビュー後に必須化を判断する。

- #204/#216 では .devcontainer、依存定義、image テスト、Linter 設定、workflow の変更を
  base/head 判定の和集合で扱う。旧分類器・未知パスは両方必要とし、必須ジョブ名を個別照合。
  欠落・失敗・skip・取消・部分成功は拒否する。
- #217 は同一 CPU 内の base/PR を同じ DB で比較。別 CPU との差を新規判定に使わない。
  生成 job ID、run/attempt、SHA、image ID、成果物 digest を外部から認証し、不足時は停止。
- #218 は全検証後に Jev 評価・承認を開始し、マージ直前に最新 head/base/develop、
  merge SHA と 10 分 TTL を再確認。未評価のままでは arm64 固有の破損を排除できない。
- #207 は runner、QEMU、ELF、片側テスト省略、成果物・cache 取り違え、別 DB、
  matrix 欠落・取消、経過時間と合計使用時間の混同を評価する。

隔離コピーの変異試験は正常対照から 11 種。test_native_workflow が runner、片側省略、
scope、成果物名、権限、test_builder がホスト省略、test_binary が ELF 誤許容、
test_compare が別 CPU、SARIF 検算漏れ、別 DB を検出。
test_image は当初コンテナの別エラーが platform 省略を隠したため単独不一致に修正し再検出。
必須 matrix 集約は未実装で変異対象外。

## 再検証と差分の調査

[run 48972749008](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48972749008)
は d37136498c81e3087f9a92d177397178aaa393eb、tree 7b8e981d7b22f6a318b4956c3e55e780688d5e8f。
両方 33 件合格。amd64 / arm64 の順に job 150627090402 / 150627090632、
artifact 16615674834 / 16615423813、比較 16615982941。ZIP と内部 digest を照合した。
前述の v6.1.10 配布物を使用し、今回は展開後も両側で
ce8f2a5a74fa99efe96ec80b18cbc6850fddd711919cc93badfaa3d157a727df が一致。

- SBOM は 14974 / 14975 件。ファイル以外の種類・名前・版の多重集合で arm64 のみ
  cross-toolchain-base 74ubuntu1 がある。ShellCheck の ELF note から Syft が検出した
  Ubuntu 配布物の情報で、追加 RPM や固有の Grype match はない。#212 で配布元を追跡する。
- npm 461、PyPI 53 コンポーネントずつ。inventory の .so 以外の 510 エントリは一致。
  cfn-lint 配下の pydantic_core、regex、rpds、PyYAML 等は ABI 名が異なる。
- 共通 468 組、片側のみ 0、重大度・修正情報差 0。ID・名前・版・パスでは 493 組。
  Go 1.26.1 は actionlint、1.26.2 は ghalint。tar は OS npm と /opt/node の npm に同梱。
  High のうち Go stdlib はそれぞれ 68、58 マッチ、tar は各 20 マッチ。
- ジョブ待ち（run 作成から開始）3 / 5 秒、ジョブ 235 / 290 秒、比較 8 秒。
  作成から比較完了 306 秒、合計 533 runner 秒。イメージは 1124780149 / 1229465112 bytes。

初回からこの run までの 3 回は検証スクリプトが異なる。同一 Dockerfile、依存固定値での
参考値として、比較だけが停止した 2 回目も成功した個別ビルドの時間に含めた。
各回の cold と warm は同一 SHA。単位は秒、中央値（最小〜最大）。

|項目|amd64|arm64|
|---|---:|---:|
|cold|102（87〜130）|113（96〜117）|
|warm|1.76（1.33〜2.14）|1.88（1.16〜1.92）|
|job|254（235〜297）|273（238〜290）|

## レビュー対象版の最終実測と追加調査

初回・途中の計測と区別して、レビュー対象 78d02c482f3c1e25f2cf9740fc29b27c8a70cafb の
[比較 48973433389](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48973433389)
を記載する。tree 6ea4b569f36527778ce67ce0cff2b350c76cab0b、
[PR Validation 48974070816](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48974070816)
の merge e115a6938f55c90ecb6a23f8b9a78e68c4650d2c も同一 tree。

|項目|amd64|arm64|
|---|---:|---:|
|job|150629278132|150629278423|
|security artifact|16616800858|16616935017|
|実コンテナ合格|33|33|
|cold / warm 秒|134 / 2.36|91 / 1.13|
|DB 取得・検算秒|107|74|

比較 job 150630880692、artifact 16616388153。追加比較は保存済みの両 Grype JSON を再集計。
各側 490 matches、268 ID、468 組、パス出現 503 回、キーとパスの組は 493、実パス 37 種。
共通キーでマッチ数、パス多重集合、取得できた由来、関連 ID の差はなかった。
当時の成果物には追加した Syft ソース情報がないため、新方式でのイメージ照合は遡及していない。

### 追加比較の読み方

- findings は ID・種別・名前・版の集合。changed は共通キー内の重大度、修正状態、修正版の集合差。
  differences は同じキー内の raw 件数、インストールパスの多重集合、関連 ID・由来の集合を比較する。
  例えば同じパスで 2 回検出されれば集合では 1 件、多重集合では 2 件。
- amd64 から arm64 へ追加・削除された出現を数え、両方向に差があれば changed とする。
  移動の因果関係は推定しない。abi_candidates は CPU 名を含む差分候補で、元のパスを統合しない。
  layerID は再ビルドでも変わるため details に保存し、パスの同一性には使わない。
- RPM の upstream、Go/Rust の組み込み先、npm の親ディレクトリ、Python の環境を取得可能な範囲で記録。
  関連 ID は重複を除いて比較する。CVE/GHSA の同一視、悪化判定、例外承認はしない。

### ベースとスキャン対象の検証範囲

タグ付きの外部 FROM をステージ番号と別名で識別する。内部参照と scratch は除外し、
可変参照・未対応構文・曖昧な manifest は拒否する。native.json の observed は事前の index と
Linux 子 manifest、materials は BuildKit の出力、resolved は両者の対応。
provenance は同じ入力をまとめるため、同じ FROM の各ステージに独立した取得証明はない。
今回の BuildKit は platform 付き URI と index digest を返す。selected_manifest は index から引いた子であり、
直接観測した子 digest と区別する。欠損、別 CPU、矛盾、未解決ステージ、比較間の index 差は失敗。

比較側の Git HEAD、tree、イベント情報、repository 名・ID、run/attempt と両成果物を照合する。
同一 Syft 実行から CycloneDX と Syft JSON を生成し、後者の source 抜粋で imageID を Docker と照合。
Syft JSON の source.id と CycloneDX の bom-ref は別の識別子。
--source-version にロード済み config ID を指定し、両形式の version に記録する。
Grype が CycloneDX から復元する imageID は bom-ref、manifestDigest はこの version であり、
レジストリの manifest digest と区別する。入力 SBOM は前後で SHA256 を検算する。
Grype に入力ファイルの SHA256 はないため、ソースとマッチの参照先を照合する。
SARIF は rule ID、level、先頭の論理パスの多重集合を照合する。JSON と SARIF を結ぶ署名はない。
固定版の出力に必要な構造の検査であり、全仕様の schema 検証や真正性認証は対象外。
設定ファイルのハッシュに加え Grype descriptor の実効設定を比較する。config コマンドが示す既定値と
実行時の環境変数・CLI 引数は異なる。DB 自動更新停止などは実効設定で検証する。

### 後続のレビュー条件

- #212 の修正 PR は両 CPU の全テスト、SBOM、スキャン成功をレビュー条件とする。
  最新 head/base と merge tree を確認し、差分があれば対応する統合結果で再実行する。
  arm64 未実行は未評価。恒久必須化は #204/#216/#217/#218 と整合させて別途判断する。
  永続 cache の warm 性能と eviction は未測定。
- #217 は取得元と digest を信頼できる経路で検証した DB アーカイブを一度取得し、各環境で
  再検算・import する案を検証する。現状は Grype の取得時検証と status に依存し、
  配布アーカイブ自体のバイト列を独立検算していない。展開後の差を索引だけとは断定できない。
  共有で外部取得の重複を減らせるが、配布・保存・再検算と各 CPU での展開が必要で、
  直列の準備ジョブによる待ち時間も再計測する。ベースの子 digest の独立検証も残る。
- #217/#218 で producer、job、attempt、対象 SHA を外部認証するまで調査用として扱う。
  #207 では同一キーの重複、別パス、関連 ID、FROM 見落とし、別 CPU、別 repository、
  tree 不一致、ハッシュが合う不正な SARIF、別イメージ・DB を負の対照に加える。

## レビュー対応後の実装最終版（2026-12-12 UTC）

[途中 run 48977668179](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48977668179)
では両ジョブが成功したが、Syft source.id と bom-ref を同一と仮定した比較が失敗した。
上記の version 照合へ修正後、[run 48978341014](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/48978341014)
で全ジョブが成功。対象 9aecc4dc67485fa38d09a9ff3cc62e1870d1d65b、
tree c5ca3422effbc81585b5d5b6e9d03982f49a48c1。

|対象|job ID|artifact ID|結果|
|---|---:|---:|---|
|amd64|150644942264|16619170440|33 件合格、SBOM とスキャン成功|
|arm64|150644942439|16618476376|33 件合格、SBOM とスキャン成功|
|比較|150646434268|16618551788|共通 468 組、片側のみ 0、changed と differences は空|

各側で raw 490、268 ID、パス出現 503、キーとパス 493 組、実パス 37 種。
builder と最終ステージは前掲の index と一致。各 CPU の子は index から対応付けた。
DB 配布識別は一致し、展開後は amd64 が c5d8bd43…、arm64 が ce8f2a5a…。
スキャン前後は各側で一致。Docker-free 852 件とサブテスト 97 件に合格。
隔離コピーでマッチ数、パス、関連 ID、digest、最初の FROM のみ、別 CPU、
repository ID、tree、SARIF 構造、別イメージ、Grype 内 DB、成果物 CPU、SARIF ハッシュ、
配布 DB の 14 変異をそれぞれ単独で検出した。

この記録の追記だけで Git SHA が変わるため、追記後の提出 head も再実行する。
その SHA、merge tree、run、job、artifact ID は [PR #223](https://github.com/jay34986/DevContainerStaticAnalysis/pull/223)
の先頭に記録し、ここに示した実装最終版の ID と区別する。
