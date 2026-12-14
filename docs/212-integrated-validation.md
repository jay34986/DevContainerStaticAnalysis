# Issue #212 統合後の最終検証

2026-12-13 UTC に develop の統合イメージを測定した。amd64 と arm64 はそれぞれ
**490 → 305 マッチ、268 → 202 固有 ID**。新規 Critical・High と既存指摘の重大度悪化はなく、
ghalint に Unknown が 1 件加わった。修正の検証は完了し、残存リスクは継続管理を推奨する。
この記録は例外承認、リスク受容、自動マージの許可を含まない。

[初回調査](vulnerability-remediation.md) と [追加調査](212-follow-up.md) は各 PR の独立評価。
本書と [統合差分台帳](212-integrated-findings.tsv) は採用変更を同時に含む実イメージの結果を示す。

## 対象と採用範囲

| 対象 | Git SHA | Git tree |
| --- | --- | --- |
| 修正前 | `324cabd418f70ae0a8ba9cb6949c340398f8b753` | `2c500969ba625cc80820279273318a3d2903e1fb` |
| 統合後 | `36664dc4e5997ffab7a01894d8ae494209dc5d04` | `7e91d3e16a029a98f53b4a146ac1610fee39671e` |

検証ブランチ `native-validation/212-integrated-36664dc` は採取時の develop と SHA・tree が一致した。
比較期間中、テスト・検証スクリプト・workflow に変更はない。途中の全マージ tree を個別に再測定したものではない。

| PR | 採用した変更 | マージ後の通常 CI |
| --- | --- | --- |
| #227 | 初回調査記録 | [成功 49040749228](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49040749228) |
| #230 | 追加調査記録 | [成功 49041179710](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49041179710) |
| #224 | uv 0.11.16 → 0.13.15 | [成功 49041375810](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49041375810) |
| #229 | /opt npm 11.16.0 → 11.19.0 | [成功 49041777304](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49041777304) |
| #228 | AL2023、jq、Python、pip | [成功 49042227389](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49042227389) |
| #225 | ghalint 1.5.6 → 1.6.0 | [成功 49042982939](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49042982939) |

PR #228 で両段の AL2023 minimal は 2023.11.20260526.0 → 2023.12.20261211.0、
jq は 1.7.1 → 1.8.1、Python は 3.14.4 → 3.14.10、python3.14-pip は 25.1.1 → 26.1.1。
PR #226 は未マージでクローズ。両 npm の tar 7.5.22 が生んだ新規 High 4 ID・8 マッチは今回の対象に入っていない。

## 両 CPU の差分

各行は CPU あたりの生マッチ。残存は修正前後で対応する検出を示す。

| 重大度 | 修正前 | 解消 | 残存 | 新規 | 統合後 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Critical | 10 | 5 | 5 | 0 | 5 |
| High | 301 | 114 | 187 | 0 | 187 |
| Medium | 151 | 56 | 95 | 0 | 95 |
| Low | 18 | 11 | 7 | 0 | 7 |
| Unknown | 10 | 0 | 10 | 1 | 11 |
| 合計 | 490 | 186 | 304 | 1 | 305 |

- 固有 ID は消失 67、残存 201、新規 1。別名統合前の Grype ID を一度ずつ数えた。
  Critical は 6 → 5、High は 152 → 115、Unknown は 5 → 6。
  ID と artifact.id の組はそれぞれ 10 → 5、293 → 179、10 → 11。
- ID・種別・名前・版の組は 468 → 291、パス出現数は 503 → 309、同キーとパスの組は 493 → 299、実パスは 37 → 31。
- Critical の解消は ghalint 3、uv 1、/opt npm 1。High は Node.js 以外の RPM 56、ghalint 52、
  /opt npm 4、uv と uvx の quinn-proto 2。別の場所で残る ID もある。
- 既存指摘の fix state 悪化なし。全 305 件で Grype は fixed を報告した。
  これは DB 上の候補があることを示し、現在の導入方法で修正版を取得できる保証はない。

### 台帳の読み方

UTF-8、タブ区切り。両 CPU の属性と多重度が一致したため 1 CPU 分を記載した。
各行は生マッチの対応 1 組で、解消・残存・新規の計 491 行。旧版がある行を数えると 490、新版がある行は 305。
同じマッチの複数パス、修正候補、関連 ID はセミコロン区切り。最終列の `""` は空欄。関連 ID が空でも別名がないとは限らない。

ID・種別・パッケージ名・場所を対応付けてから版・重大度・修正情報を比較した。
同じキーが複数ある場合は修正候補の順で対応付け、多重度を維持した。
版が変わった残存 54 マッチは解消に含めていない。pip は同じインストール先の METADATA の版部分だけを正規化し、
元のファイル一覧を旧パス・新パス列に残した。GHSA-wf93-45jw-7689 と GHSA-qwm4-qh6w-59xr は
/usr/lib 側で残存し、/usr/local/lib 側の検出は消失した。

## 残存リスクと継続管理

担当候補は DevContainer 保守者。日付は 2026 年 12 月 UTC の再評価期限案で、承認済みの例外期限ではない。
個々の ID、実パス、候補版は台帳の新重大度列で抽出できる。

| 統合後の実体 | Critical | High | Unknown | 残存理由と次の確認 | 期限案 |
| --- | ---: | ---: | ---: | --- | --- |
| /usr/local/bin/actionlint | 4 | 68 | 5 | 1.7.12 に Go 1.26.1 が組込み済み。後継配布物を確認 | 12/15 |
| /usr/local/bin/ghalint | 0 | 8 | 6 | 1.6.0 の Go 1.27.3 に残る。後継版と到達性を評価 | 12/15 |
| /var/lib/rpm/rpmdb.sqlite | 0 | 48 | 0 | Node.js と npm の RPM が等号依存。組合せを再測定 | 12/15 |
| /usr/lib/nodejs24/lib/node_modules/npm | 1 | 29 | 0 | npm 11.12.1 の同梱制約。tar・undici を再評価 | 12/15 |
| /opt/node/node_modules/npm | 0 | 28 | 0 | npm 11.19.0 の同梱依存。更新版の実体を検査 | 12/19 |
| /opt/node/node_modules のその他 | 0 | 6 | 0 | 親 Linter の互換性と診断変化が未評価 | 12/19 |

### Go の Critical と Unknown

- actionlint の Critical は CVE-2026-27143、CVE-2026-78663、
  [GO-2026-6612](https://pkg.go.dev/vuln/GO-2026-6612)、[GO-2026-6604](https://pkg.go.dev/vuln/GO-2026-6604)。
  GO-2026-6612 は CVE-2026-78663 の別名、GO-2026-6604 は CVE-2026-56857 に対応。
  ghalint での解消後も actionlint に残る。検証時点では両ツールとも後継正式版を確認できなかった。
- Unknown の共通 5 ID は GO-2026-7037、7039、7049、7051、7052。各バイナリに 1 件ずつ。
  ghalint の 7051 と 7052 は候補が Go 1.26.12 → 1.27.5 に変わった。
- 新規は ghalint の [GO-2026-7038](https://pkg.go.dev/vuln/GO-2026-7038)（CVE-2026-97050）。
  Go 1.27.5 で修正。JSON デコード時に CPU・メモリを過剰消費し得る。追加調査で validate-input から
  GitHub API 応答のデコードへの静的経路を確認。未信頼 workflow から任意の異常 JSON を渡せるかは未確認。
  Unknown を低リスクとみなさず、他の 5 ID も個別評価する。
- 暫定策は未信頼 workflow の検査を資格情報なし・資源と時間制限付きで実施し、外部取得を隔離すること。
  両 CPU の正式版を優先し、自前ビルドは所有者判断とする。

### Node.js と npm

- RPM は nodejs24、libs、docs、full-i18n の 24.15.0 系と nodejs24-npm 11.12.1。
  OS 側の Critical は [GHSA-23hp-3jrh-7fpw](https://github.com/advisories/GHSA-23hp-3jrh-7fpw)
  （CVE-2026-59873）。npm 配下の node_modules/tar/package.json は 7.5.11。候補 7.5.19 は /opt 側でのみ導入済み。
  代替 RPM の組合せでも OS 側の undici に High 4 件が増えたため、ALAS と EVR、両方の npm の実体を再確認する。
- OS npm の High は tar、brace-expansion、ip-address、pacote、picomatch、sigstore。
  /opt npm では tar、brace-expansion、ip-address、undici に残る。その他は js-yaml 4.1.1、
  markdown-it 14.1.1、smol-toml 1.6.1。未評価の候補は親依存の更新と Linter テストで検証する。
- 暫定策として外部アーカイブ展開、依存取得、文書解析をホスト書込み権限や AWS 認証情報から隔離する。

## CI と実行証拠

[通常 CI](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49042982939) は attempt 1。
対象判定 150853577538、Docker-free 150853616174（852 件・97 サブテスト成功）、
イメージ 150853616207（amd64 実テスト 33 件成功）、Hadolint 150853616226、
Gate 150854960122、SARIF 公開 150854960131 が成功。パス判定による対象外ジョブは成功数に含めていない。

NativeComparison.yml の benchmark で両 CPU をコールドビルド。両 Run とも attempt 1。
[修正前 Run](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49038084801) と
[統合後 Run](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49043563627) の結果を示す。

| 対象 | Run ID | Job ID | 成果物 ID | 結果 |
| --- | --- | --- | --- | --- |
| 通常 CI | 49042982939 | 150853616207 | 16645119012 | 成功 |
| 修正前 amd64 | 49038084801 | 150837621833 | 16643577496 | 33 件成功 |
| 修正前 arm64 | 49038084801 | 150837622194 | 16644221856 | 33 件成功 |
| 修正前比較 | 49038084801 | 150839151634 | 16644301345 | 成功 |
| 統合後 amd64 | 49043563627 | 150855426091 | 16646157472 | 33 件成功 |
| 統合後 arm64 | 49043563627 | 150855425887 | 16646332169 | 33 件成功 |
| 統合後比較 | 49043563627 | 150857009355 | 16646218591 | 成功 |

ubuntu-24.04 と ubuntu-24.04-arm で、版、バイナリ、権限、8 Linter の正常・異常系を含む全件を実行した。
統合後のテスト所要時間は amd64 17.43 秒、arm64 14.56 秒。
native_reports と compare_native.read でイメージ識別、SBOM、Grype JSON、SARIF、ハッシュを照合した。
CPU 固有のローダーや Python 拡張などで SBOM 構成要素数は 15,056 / 15,057。
脆弱性キー、場所の多重度、関連 ID、由来、重大度・修正情報に CPU 差はなかった。

## DB と比較可能性

Syft 1.44.0、squashed、CycloneDX 1.6、Grype 0.112.0。DB は v6.1.10、2026-12-12T06:22:59Z 構築。
スキャン中の DB 自動更新を停止。修正前後の設定は一致した。

| 識別対象 | SHA-256 |
| --- | --- |
| Syft 設定 | `11150d0698006eed34cebee7a7fbdf2203ae26ea06085cc8f1cc73d282c152d8` |
| Grype 設定 | `b2b2deba550620d856b5f752387cc6923b4680716a53beb58b88981f5545e509` |
| Grype 実効設定 | `37186000e896c6b94e3f177148bec926128c0ef373c8a8bdcb8558ade3d71a69` |
| 配布アーカイブ | `2d4bbda8d937495a62940a73ccc7a7f960424fa2067ca081289f533424c5fddf` |
| 展開 A | `ce8f2a5a74fa99efe96ec80b18cbc6850fddd711919cc93badfaa3d157a727df` |
| 展開 B | `c5d8bd4395b5c7bcf9b9fa3859ece82084478811d159b9cf125cf92108369204` |

修正前の両 CPU と統合後 arm64 は A、統合後 amd64 は B。**展開差の原因は未確定**。
保管した配布物の実バイトを検算した。各 runner での配布バイトの独立検算は未実施。
同じローカル DB（B）で 4 SBOM を再スキャンし、処理前後の DB ハッシュを確認した。
両 CPU で修正前 490 件、統合後 305 件の matches が各 CI と JSON 多重集合で完全一致した。
実効設定差は DB 配置のみ。ローカルでは本体更新確認が通信制限で失敗し、一部に Ubuntu EOL 警告が出た。
再現性の確認は今回の 4 SBOM に限る。他の DB 差やカタログの網羅性を保証するものではない。

## 後続 Issue への引き継ぎ

- #217 はこの tree と測定条件を基準候補とし、版変更をまたいでパスと属性を保持する。
  別名、複数 npm、Unknown、DB 差を独立に扱う。ハッシュと内部検証だけでは生成主体の認証にならない。
- #218 は統合後の並列ジョブが amd64 312 秒、arm64 273 秒、比較 7 秒、別途再スキャンと検算が約 36 秒。
  片 CPU の失敗・取消・未実行時は保留し、全検証・差分評価・所有者のリスク判断後に Jev の 10 分 TTL を開始する。
- #207 は生マッチ消失 186 と固有 ID 消失 67 の混同、版変更後の残存 54、片方の npm だけの解消、
  新規 Unknown、DB 展開差を実例にできる。重大度のパス間逆転は将来の変異試験候補。

## イメージと成果物のハッシュ

ZIP は GitHub の成果物 digest。ファイルごとの SHA-256 は ZIP 内の実バイトに対応する。

### 修正前 amd64（16643577496）

- ZIP SHA-256 `b3affef29d1737c0a823f953a26d6a3521750477f72a53454df1c7663635f9bc`
- image config ID `sha256:cbacdf07a716628f2edee5f81534fd1ea9e3a10bab681fc8ed5c9442efb1575a`
- sbom.json SHA-256 `8ed04a04643c4587450db949ba2c49c17b65890151429a11892f8fa26b313384`
- grype.json SHA-256 `a605bc6819b1ac8256a5b994b0263bac02a6c62fb82bd9da423223e29f39d11b`
- grype.sarif SHA-256 `1314cbd7ac2bb8dbe8d1e805ef9b2a61654917cf2b0bb97b5579aae9062bcfbc`
- evidence/table.txt SHA-256 `c6af52f4a6856ab5ef6a8cb15b3ced4b82af951d034a954793367bf302839098`

### 修正前 arm64（16644221856）

- ZIP SHA-256 `e818fea5c162735a8e94846bb95ca875a252f3406c6bf493ec5295073d19f725`
- image config ID `sha256:d4a60e233378333c7d7fef026be535ee7d3ef5efad960a33af6ccf4b5c2aa56c`
- sbom.json SHA-256 `d77944c1315e4a01794d9289b86d5c0ac9493573fcca04ab17532dbc2d86d3b5`
- grype.json SHA-256 `a573f88b54ea48dc515565905bf290c2ed895a5300be53bfc0f4132b70b5e2e2`
- grype.sarif SHA-256 `088e6c292774927257f75373e0e6b2b50408ca8f3bfd66a982f2f4eafdce4c37`
- evidence/table.txt SHA-256 `c6af52f4a6856ab5ef6a8cb15b3ced4b82af951d034a954793367bf302839098`

### 統合後 amd64（16646157472）

- ZIP SHA-256 `24599e01218ee7ab2a9cd98144e9a3f534941813cb6f5f1b17311761615b241c`
- image config ID `sha256:2aedb4cc0ba30953f172264d6be621e956813ed9754171e7da1b45a9d88866ed`
- sbom.json SHA-256 `22aa223ede8cc1f5a685284c5f9bd76b8408308fdeab60ccbda0ab35abaf72a1`
- grype.json SHA-256 `a5a82dbdb9498b42f8d5093e9fb104df4e3542a73be396e007fb26e6fa364e0f`
- grype.sarif SHA-256 `1729335453727df7df30302a3e6ab254572a5adbb2fbe8618947f18fe4f33308`
- evidence/table.txt SHA-256 `41844b6120c586786fff3bb398ba72915fbd05383385418e7d6868c87d74dd53`

### 統合後 arm64（16646332169）

- ZIP SHA-256 `ec43a4892ab9708ed130bb70d7fd70f2325457f2563e2a0862542a7406e5747e`
- image config ID `sha256:543dcb78450a1fdc5b3272bc12402b07d09a7329b72ce022135a5f7d13c30c64`
- sbom.json SHA-256 `3685462927f67a33d1b26f83985065cfd8d54af892805b2d3550efd701613a71`
- grype.json SHA-256 `b8cf928a0abbd7ebef8a672770dda902bb12790e062b329aaf37e5662aace5b4`
- grype.sarif SHA-256 `71811a734c83ece5a4152c5a0e2d8d52c9e4bd04bf011623dfec7156a968f846`
- evidence/table.txt SHA-256 `41844b6120c586786fff3bb398ba72915fbd05383385418e7d6868c87d74dd53`

### 通常 CI amd64（16645119012）

- ZIP SHA-256 `eeb936d1da266aa79f64dd48c319ebc5d7fa3389839989b759a274335b35dee0`
- image config ID `sha256:f3ecd8942406a34b4326cc0e69230aceb93201812b58ba45135122050c63b188`
- sbom.json SHA-256 `2a36da7e1ee00683485fcef424b21e20d139fcb1bbbd0474e1503aff71067b37`
- grype.json SHA-256 `7f95fd9dbdd3d9924c706fb37682187363f7c48d496c0bdf047d5aa2e434b9c4`
- grype.sarif SHA-256 `87709aba5d21e755bdf2f5cd43970ca24512c0335d2bdfcd3d0b38c89f9247ae`
- evidence/table.txt SHA-256 `41844b6120c586786fff3bb398ba72915fbd05383385418e7d6868c87d74dd53`

### 修正前比較（16644301345）

- ZIP SHA-256 `96adc9a4a49f82b92c4ae63d9448f24d5aac7756ad098ad5d1a44278f2d25ea1`

### 統合後比較（16646218591）

- ZIP SHA-256 `cd4db8d9aa68a69371f10d0662daa34016d9e3e3d41b9052a4e45ac3df56b269`
- comparison.json SHA-256 `6b611ea97f792fe6fd5bf3128e5c7249e8e9eb931af0054f9f238c722ec89b8e`
