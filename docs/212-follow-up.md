# Issue 212 追加調査

2026-12-12 UTC。develop `324cabd418f70ae0a8ba9cb6949c340398f8b753` を起点とする。
[前回台帳](https://github.com/jay34986/DevContainerStaticAnalysis/blob/183f90f380a854bb7d1012b8912dbe5d847f6087/docs/212-findings.csv)
の base に対応する。#224〜#226 の効果を合算していない。例外登録・承認なし。

## GO-2026-7038 の追加調査（2026-12-12 UTC）

[公式情報](https://pkg.go.dev/vuln/GO-2026-7038)では CVE-2026-97050 と同一。
Go 1.27.0-0 以上 1.27.5 未満で、旧エラー処理が有効な JSON デコード時に大量のエラー値を生成し CPU・メモリを過剰消費し得る。
encoding/json は既定で有効、v2 は既定で無効。
Unknown の危険度は未確定。
旧 Go 1.26.2 は対象範囲外、新 Go 1.27.3 は範囲内。

- govulncheck v1.11.0、DB 2026-12-11T21:51:05Z。
両 Linux 配布物の binary mode で encoding/json の Unmarshal・Decoder.Decode、
v2 の Unmarshal・UnmarshalDecode・UnmarshalRead・Marshal・MarshalEncode・MarshalWrite を検出。
公式記載の内部 newUnmarshalErrorBefore/After は独立したシンボルとして未確認。

- [v1.6.0 ソース](https://github.com/suzuki-shunsuke/ghalint/tree/db3f6a73750c237074a17298010c322ec321e6dc)
の ./cmd/ghalint を Go 1.27.3 で source mode 検査。
validate-input → schema.Run → runActions → readAction →
[download](https://github.com/suzuki-shunsuke/ghalint/blob/v1.6.0/pkg/controller/schema/step.go#L77) →
go-github v93.0.0 GetContents → json.Unmarshal → v2.Unmarshal を静的に確認。
再利用 workflow の外部取得も GetContents を使用。
CLI の出力用 MarshalEncode 経路はデコード入力の到達証明には使わない。

- uses がリポジトリや参照先を選び得るが、デコード対象は GitHub API が整形する応答。
取得ファイルは YAML として解析する。
通常の ghalint run はローカル workflow、設定、actions.lock を YAML として読む。
未信頼 workflow から任意の異常 JSON を直接与える経路は未確認。
静的検査は実際の発火や非到達を証明しない。

- 影響候補は開発端末や CI の CLI 処理停止・資源枯渇。
未信頼入力は資格情報なし、資源・時間制限付きで run に限定し、外部取得を伴う validate-input を隔離することを提案。
既存の Actions lint ジョブの別途固定した 1.3.0 と区別する。

- [正式版](https://github.com/suzuki-shunsuke/ghalint/releases)は 1.6.0 が最新。
Go 修正版はあるが更新済み公式バイナリなし。
Critical 3・High 52 解消と上記リスクを所有者が比較判断。
例外承認なし。
保守者が 2026-12-15 までに再確認し、新配布時は両 CPU を再測定する。

## Node.js と npm の境界

[AL2023](https://docs.aws.amazon.com/linux/al2023/ug/deterministic-upgrades.html) の両 architecture の primary.xml.gz を
repomd.xml の SHA-256 と照合。固定 snapshot GUID は
`f0ef0ea18388b89a2b03f369d9b6e4afe38ee15cb78b18253bbeeee4e2739a31`。
nodejs24 は同 EVR の nodejs24-libs と libnode.so.137 を要求し、node、nodejs24、ABI 137 を提供。
noarch の nodejs24-npm は npm(npm) と nodejs24-npm を提供し、/usr/bin/node-24 と次の Node EVR を等号で要求する。

| Node EVR（x86_64 / aarch64） | npm EVR（noarch） | tar | undici |
| --- | --- | --- | --- |
| 1:24.15.0-1.amzn2023.0.2 | 1:11.12.1-1.24.15.0.1.amzn2023.0.2 | 7.5.11 | 同梱位置になし |
| 1:24.18.0-1.amzn2023.0.2 | 1:11.16.0-1.24.18.0.1.amzn2023.0.2 | 7.5.15 | 6.26.0 |
| 1:24.18.1-1.amzn2023.0.2 | 1:11.16.0-1.24.18.1.1.amzn2023.0.2 | 7.5.19 | 6.26.0 |
| 1:24.21.0-1.amzn2023.0.1 | 1:11.19.0-1.24.21.0.1.amzn2023.0.1 | 7.5.19 | 6.27.0 |
| 1:24.24.0-1.amzn2023.0.1 | 1:11.21.3-1.24.24.0.1.amzn2023.0.1 | 7.5.22 | 6.29.1 |

- 旧 npm と新 Node の組合せは [npm 配布メタデータ](https://registry.npmjs.org/npm/11.12.1) の engines
  (^20.17.0 または >=22.9.0) に収まる。しかし aarch64 の空 installroot で dnf --assumeno
  --releasever=latest install nodejs24-24.24.0 nodejs24-npm-11.12.1 は依存解決に失敗。
  旧版の両 release が 24.15.0 を要求する。x86_64 も同じ Requires。強制無視はしない。
- OS 側だけを Node と更新した pair は 24.21.0 と 11.19.0。tar の Critical は OS 側で消えたが
  /usr/lib/nodejs24/lib/node_modules/npm/node_modules/undici に High 4 件が増えた。
  GHSA-xjj6-f33q-929c、GHSA-rfgv-xxqx-mfg5、GHSA-qrxm-fqhp-jwvm、GHSA-2m5v-pch6-74hx。
  /opt の既存 ID と同じでもインストール箇所が増えるため採用しない。
- /opt/node はビルド時に OS npm で導入し、その後 .bin が PATH 先頭。#229 は package.json の npm のみ
  11.16.0 → [11.19.0](https://registry.npmjs.org/npm/11.19.0)。tar 7.5.15 → 7.5.19、undici 6.26.0 → 6.27.0。
  OS 側 tar の GHSA-23hp-3jrh-7fpw は残る。npm の二重導入は維持する。
- 24.15〜24.24 の noarch npm RPM 14 個を配布 SHA-256 と rpmkeys で検証し展開。
  11.16.0 でも release によって tar が異なる。24.16〜24.21 の候補には undici 6.25〜6.27 が入り、
  24.22 以降には tar 7.5.22 が入る。/opt だけ別版にしても OS 側の追加リスクが残る。
  未ビルド構成の全検出数は不明。#226 は `2be978e2e38419afcbc4e7d7e7ce21aa7c8487b1` のまま保留。
  24.24.0 と両 npm 11.21.3 は tar の新規 High 4 ID × 2。#229 と同時に採用しない。

## AL2023 の更新

[公式 ECR](https://gallery.ecr.aws/amazonlinux/amazonlinux) の調査時最新 2023 minimal と system-release は
2023.12.20261211.0。#191 は 2023.11.20260526.0 → 2023.12.20260909.0 で、今回の候補より古い。
両ステージを同じタグに固定。更新対象イメージの index は build materials を照合し、子 manifest は導出値として扱う。

- os はベースのみ。固定リリースの dnf update の後に releasever=latest install を行うが、明示 pin の
  jq 1.7.1、Python 3.14.4、pip 25.1.1 は残る。High 56 件のうち 43 件消失。
- pins は旧ベースで jq 1.8.1、Python 3.14.8、pip 26.1.1。combined はそれと新ベース。
  combined は Python と libs に [ALAS-3563](https://alas.aws.amazon.com/AL2023/ALAS2023-2026-3563.html) が残ったため
  #228 では 3.14.10 に修正。pip の dist-info の版付きパスは /usr/lib と /usr/local/lib を分けて追跡した。
  GHSA-wf93-45jw-7689 と GHSA-qwm4-qh6w-59xr の Medium は /usr/lib 側で版が変わって残存する。
- 版の文字列順で修正版を選ばない。各 [ALAS](https://alas.aws.amazon.com/alas2023.html) の New Packages と両 CPU の
  リポジトリでその他 RPM High 56 件の修正版を照合。下表は epoch 0 を省略。release だけの修正も含む。
  OS バックポートと上流版の対応が不明な場合は誤検知とみなさない。

| ALAS 2023-2026 | RPM | 元 EVR | 修正候補 | #228 実測 |
| --- | --- | --- | --- | --- |
| 3267 | curl-minimal | 8.17.0-1.amzn2023.0.3 | 8.21.0-5.amzn2023.0.3 | 8.21.0-5.amzn2023.0.5 |
| 3128 | curl-minimal | 8.17.0-1.amzn2023.0.3 | 8.21.0-5.amzn2023.0.2 | 8.21.0-5.amzn2023.0.5 |
| 2035 | gawk | 5.1.0-3.amzn2023.0.3 | 5.1.0-3.amzn2023.0.4 | 5.1.0-3.amzn2023.0.4 |
| 1942 | glib2 | 2.82.2-769.amzn2023 | 2.82.2-770.amzn2023 | 2.82.2-771.amzn2023 |
| 2028 | glib2 | 2.82.2-769.amzn2023 | 2.82.2-771.amzn2023 | 2.82.2-771.amzn2023 |
| 3527 | gpgme | 1.23.2-182.amzn2023.0.1 | 1.23.2-183.amzn2023 | 1.23.2-183.amzn2023 |
| 1860 | jq | 1.7.1-51.amzn2023 | 1.8.1-60.amzn2023 | 1.8.1-60.amzn2023 |
| 3525 | krb5-libs | 1.21.3-7.amzn2023.0.1 | 1.21.3-8.amzn2023.0.3 | 1.21.3-8.amzn2023.0.3 |
| 3182 | krb5-libs | 1.21.3-7.amzn2023.0.1 | 1.21.3-8.amzn2023.0.2 | 1.21.3-8.amzn2023.0.3 |
| 1986 | libacl | 2.3.1-2.amzn2023.0.2 | 2.4.0-1.amzn2023.0.1 | 2.4.0-1.amzn2023.0.1 |
| 1916 | libblkid | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 3255 | libcap | 2.73-1.amzn2023.0.7 | 2.73-1.amzn2023.0.8 | 2.73-1.amzn2023.0.8 |
| 3267 | libcurl-minimal | 8.17.0-1.amzn2023.0.3 | 8.21.0-5.amzn2023.0.3 | 8.21.0-5.amzn2023.0.5 |
| 3128 | libcurl-minimal | 8.17.0-1.amzn2023.0.3 | 8.21.0-5.amzn2023.0.2 | 8.21.0-5.amzn2023.0.5 |
| 1916 | libfdisk | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 1916 | libmount | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 1916 | libsmartcols | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 1798 | libsolv | 0.7.22-1.amzn2023.0.3 | 0.7.22-1.amzn2023.0.4 | 0.7.22-1.amzn2023.0.5 |
| 1916 | libuuid | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 3601 | libyaml | 0.2.5-5.amzn2023.0.2 | 0.2.5-5.amzn2023.0.3 | 0.2.5-5.amzn2023.0.3 |
| 2136 | openssl-fips-provider-latest | 1:3.5.5-1.amzn2023.0.4 | 3.5.8-1.amzn2023.0.1 | 3.5.8-1.amzn2023.0.5 |
| 1853 | openssl-fips-provider-latest | 1:3.5.5-1.amzn2023.0.4 | 3.5.5-1.amzn2023.0.5 | 3.5.8-1.amzn2023.0.5 |
| 2088 | openssl-fips-provider-latest | 1:3.5.5-1.amzn2023.0.4 | 3.5.7-2.amzn2023.0.2 | 3.5.8-1.amzn2023.0.5 |
| 3204 | openssl-fips-provider-latest | 1:3.5.5-1.amzn2023.0.4 | 3.5.8-1.amzn2023.0.3 | 3.5.8-1.amzn2023.0.5 |
| 2136 | openssl-libs | 1:3.5.5-1.amzn2023.0.4 | 3.5.8-1.amzn2023.0.1 | 3.5.8-1.amzn2023.0.5 |
| 1853 | openssl-libs | 1:3.5.5-1.amzn2023.0.4 | 3.5.5-1.amzn2023.0.5 | 3.5.8-1.amzn2023.0.5 |
| 2088 | openssl-libs | 1:3.5.5-1.amzn2023.0.4 | 3.5.7-2.amzn2023.0.2 | 3.5.8-1.amzn2023.0.5 |
| 3204 | openssl-libs | 1:3.5.5-1.amzn2023.0.4 | 3.5.8-1.amzn2023.0.3 | 3.5.8-1.amzn2023.0.5 |
| 3269 | pcre2 | 10.40-1.amzn2023.0.3 | 10.40-1.amzn2023.0.5 | 10.40-1.amzn2023.0.5 |
| 3119 | pcre2 | 10.40-1.amzn2023.0.3 | 10.40-1.amzn2023.0.4 | 10.40-1.amzn2023.0.5 |
| 3269 | pcre2-syntax | 10.40-1.amzn2023.0.3 | 10.40-1.amzn2023.0.5 | 10.40-1.amzn2023.0.5 |
| 3119 | pcre2-syntax | 10.40-1.amzn2023.0.3 | 10.40-1.amzn2023.0.4 | 10.40-1.amzn2023.0.5 |
| 1929 | python3.14 | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 |
| 3232 | python3.14 | 3.14.4-2.amzn2023.0.1 | 3.14.8-1.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 |
| 1962 | python3.14 | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.2 | 3.14.10-1.amzn2023.0.2 |
| 3563 | python3.14 | 3.14.4-2.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 | 3.14.10-1.amzn2023.0.2 |
| 1999 | python3.14 | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.3 | 3.14.10-1.amzn2023.0.2 |
| 1929 | python3.14-libs | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 |
| 3232 | python3.14-libs | 3.14.4-2.amzn2023.0.1 | 3.14.8-1.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 |
| 1962 | python3.14-libs | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.2 | 3.14.10-1.amzn2023.0.2 |
| 3563 | python3.14-libs | 3.14.4-2.amzn2023.0.1 | 3.14.10-1.amzn2023.0.2 | 3.14.10-1.amzn2023.0.2 |
| 1999 | python3.14-libs | 3.14.4-2.amzn2023.0.1 | 3.14.6-1.amzn2023.0.3 | 3.14.10-1.amzn2023.0.2 |
| 3171 | python3.14-pip | 25.1.1-1.amzn2023.0.3 | 26.1.1-1.amzn2023.0.4 | 26.1.1-1.amzn2023.0.4 |
| 1838 | python3.14-pip | 25.1.1-1.amzn2023.0.3 | 26.1.1-1.amzn2023.0.2 | 26.1.1-1.amzn2023.0.4 |
| 3125 | rpm | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.8 | 4.16.1.3-29.amzn2023.0.10 |
| 3398 | rpm | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.9 | 4.16.1.3-29.amzn2023.0.10 |
| 3430 | rpm | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.10 | 4.16.1.3-29.amzn2023.0.10 |
| 1991 | rpm | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.7 | 4.16.1.3-29.amzn2023.0.10 |
| 3125 | rpm-libs | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.8 | 4.16.1.3-29.amzn2023.0.10 |
| 3398 | rpm-libs | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.9 | 4.16.1.3-29.amzn2023.0.10 |
| 3430 | rpm-libs | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.10 | 4.16.1.3-29.amzn2023.0.10 |
| 1991 | rpm-libs | 4.16.1.3-29.amzn2023.0.6 | 4.16.1.3-29.amzn2023.0.7 | 4.16.1.3-29.amzn2023.0.10 |
| 3573 | sqlite-libs | 3.40.0-1.amzn2023.0.7 | 3.40.0-1.amzn2023.0.10 | 3.40.0-1.amzn2023.0.10 |
| 1903 | sqlite-libs | 3.40.0-1.amzn2023.0.7 | 3.40.0-1.amzn2023.0.8 | 3.40.0-1.amzn2023.0.10 |
| 1916 | util-linux | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |
| 1916 | util-linux-core | 2.37.4-1.amzn2023.0.4 | 2.37.4-1.amzn2023.0.5 | 2.37.4-1.amzn2023.0.7 |

## Critical・High の対応台帳

前回 CSV の各行に以下の規則を適用する。#224・#225・#228・#229 は「修正 PR 作成済み」で、
各列で消失した検出だけがその候補イメージで修正済み。develop への適用済みは 0。
担当候補は DevContainer 保守者。期限は UTC、所有者承認前の提案。

| 対象と状態 | 影響・暫定緩和・次の確認 | 再評価 |
| --- | --- | --- |
| actionlint 4C/68H・正式版待ち | 外部 workflow を資源制限下で解析。Go 組込み版更新を追跡。自前ビルドは所有者判断 | 12/15 |
| ghalint 3C/60H・#225 | 3C/52H 消失。残る 8H と新規 Unknown は CLI を隔離し後継配布を確認。採否は所有者判断 | 12/15 |
| uv 1C/2H・#224 | 同梱 CA と quinn-proto。取得元とハッシュを限定し CLI 互換性をレビュー | 12/15 |
| Node 系 RPM 48H・#226 保留 | ネットワークと外部コードを隔離。npm の同梱物を再測定。ALAS の source と npm の別 EVR を照合 | 12/15 |
| OS npm・#226 保留 | tar 1C 残存。外部アーカイブ展開禁止を提案。undici と tar を同時に直す RPM の提供を確認 | 12/15 |
| /opt npm・#229 | tar 1C 消失。未信頼の install を隔離し残存 High を含めて版を再選定 | 12/15 |
| 両 npm 残存 High | tar、undici、brace-expansion 等は同梱版の制約。上流候補の組込み・互換性は個別に再確認 | 12/19 |
| その他 npm 6H・互換性未評価 | js-yaml、markdown-it、smol-toml。外部文書を隔離し linter 更新時に診断を比較 | 12/19 |
| その他 RPM 56H・#228 | TLS・ファイル処理・依存取得でのリスク。認証情報を隔離し ALAS・バックポートと実測を照合 | 12/19 |

一覧の npm 行には重なりがある。未評価の推移依存を上流修正なしと分類しない。
PR #226 の新規 High は前回台帳の 226 列、pair の新規 High は本書の 4 ID が対象。いずれも不採用で例外なし。

## 検証と申し送り

- #217 は ID・種別・名前・インストール先に重大度・fix state を対応させる。同じ Go ID が別バイナリに残る。
  Unknown は順位づけせず影響調査へ送る。総数が減る #226 や pair も新規 High を検出する。
  npm 自身の版だけで bundled dependency の修正を推定しない。RPM は epoch、release、arch と ALAS を確認する。
- #218 はどちらかの CPU が失敗・未実施・取消なら保留。両 CPU の検証、差分評価、残存リスクの所有者判断を経て
  Jev 評価・承認を開始し、10 分 TTL をビルド待ちに使わない。
- #207 の実例は #224 途中版の新規 Low、#225 の Unknown、#226 の新規 High、#229 の片側のみ解消、
  DB 展開差、ベースだけでは残る旧 RPM。重大度のパス間交換、片 CPU の成功偽装は将来の変異試験候補。

### 追加実測

base は前回と同一 tree。各行は amd64 と arm64 それぞれの値。両 CPU で ID・種別・名前・版・
パス・重大度・修正情報・関連 ID・由来の多重集合が一致。比較は各 CPU 内で base を起点とした。
final は #228、npm と repeat は同じ #229。前回の PR の対象 SHA は変更なし。

| 構成 | 生マッチ | 固有 ID | Critical | High | Medium | Low | Unknown |
| --- | --- | --- | --- | --- | --- | --- | --- |
| base | 490 | 268 | 10 | 301 | 151 | 18 | 10 |
| os | 431 | 230 | 10 | 258 | 136 | 17 | 10 |
| pins | 467 | 253 | 10 | 290 | 142 | 15 | 10 |
| combined | 408 | 215 | 10 | 247 | 127 | 14 | 10 |
| pair | 458 | 255 | 9 | 276 | 145 | 18 | 10 |
| final | 404 | 213 | 10 | 245 | 125 | 14 | 10 |
| npm | 478 | 264 | 9 | 297 | 147 | 15 | 10 |
| repeat | 478 | 264 | 9 | 297 | 147 | 15 | 10 |

最終 2 案に新規 ID、重大度・fix state 悪化、同一実体の場所増加なし。
PR #229 で消失した /opt 配下の High は GHSA-3jxr-9vmj-r5cp、GHSA-8x88-c5mf-7j5w、
GHSA-vxpw-j846-p89q、GHSA-w4pp-8pjf-rmxw。前回台帳のその他の High は #229 で残存。
PR #228 は上表の High のみ消失。Node の RPM とそれ以外の言語依存の High は残る。

### 追跡情報

全て attempt 1。下表の秒数は job の開始から終了まで。各 CPU で実テスト 33 件が成功。
両修正とも Docker-free 852 件とサブテスト 97 件、README 生成と Markdownlint、Hadolint 成功。
検証ブランチは提出 head と同一 SHA。GitHub merge と同一 tree、workflow 差分なし。

| 構成 | CPU | Run | Job | 成果物 | 秒 |
| --- | --- | --- | --- | --- | --- |
| base | amd64 | 49038084801 | 150837621833 | 16643577496 | 246 |
| base | arm64 | 49038084801 | 150837622194 | 16644221856 | 285 |
| os | amd64 | 49038089136 | 150837635493 | 16643584295 | 248 |
| os | arm64 | 49038089136 | 150837635199 | 16644022387 | 272 |
| pins | amd64 | 49038136642 | 150837788875 | 16644256566 | 314 |
| pins | arm64 | 49038136642 | 150837788658 | 16643728387 | 227 |
| combined | amd64 | 49038141024 | 150837802935 | 16643733356 | 247 |
| combined | arm64 | 49038141024 | 150837802740 | 16644625959 | 271 |
| pair | amd64 | 49038308368 | 150838349154 | 16644431673 | 234 |
| pair | arm64 | 49038308368 | 150838349328 | 16643997123 | 230 |
| final | amd64 | 49038582484 | 150839244878 | 16644645758 | 235 |
| final | arm64 | 49038582484 | 150839244626 | 16643967844 | 270 |
| npm | amd64 | 49038146302 | 150837820244 | 16643857379 | 300 |
| npm | arm64 | 49038146302 | 150837819992 | 16643527899 | 276 |
| repeat | amd64 | 49038670678 | 150839537591 | 16644780294 | 299 |
| repeat | arm64 | 49038670678 | 150839537286 | 16643518293 | 217 |

#### PR 228

- head `d5d0a4f819e812fc8e5ac1325d60d52fd7062b48`
- merge `ca506a13fd2f773e6b41d0b22558ec396314e141`
- tree `4a1138767d4e303c3fafc88e81599590e981a5a3`
- amd64 image `sha256:b59c182ede3847033fbb2f034faab8f74b14eb7c5c8c27cb154a520e9cac1838`
  - sbom.json SHA-256 `e2cb6ee733f5c70632c160e33c449d5dfcef7057569c1405ede20bad4b8fe662`
  - grype.json SHA-256 `9a57c103b3849ea51778a128931b58c0897bdedcca6c316c2fc7d10ee83a8867`
- arm64 image `sha256:59a5015d70e323f4a50fee724cd3f056556640969c3f4e32461ce594fcece473`
  - sbom.json SHA-256 `21e7ccbb377298d9a7bb06bf477b8071563bed7fc1d95812d9e7deb60a7b7a76`
  - grype.json SHA-256 `0ec1436a643f257ebe374cba76d98c3e416d87fdeefaee746549f360a1e4c955`

#### PR 229

- head `f51ebbe6027552616edb06f33ddc9346687277b0`
- merge `aab357d5b1807acd632b56c21a2c36254788c186`
- tree `ccf5907ac53c3c16fd1858905743dbea9cc2bd8f`
- amd64 image `sha256:e422931c2bd9e5827c1137b72946f34fb5d88b47729809bd8594a28be6753764`
  - sbom.json SHA-256 `4016958784151fd3fd480791aa8445d58179361b81cc5633cfb3b91ead281467`
  - grype.json SHA-256 `b3134b8324446467c095203b83d5b72754e2b720ffc6d6335b9ae9d84a1fa4a7`
- arm64 image `sha256:75d8027ebab3528081e29cd0b0fb7e36a7a8cdbd2740cc0601f39d123039dcc3`
  - sbom.json SHA-256 `6aac54ed7eed96a4ca881958e3608d033a7ae6f0da9deee03a44d3eb607beee1`
  - grype.json SHA-256 `992735c0c591c5c051ce451ebd9d3eefbcf1d1718885382953c5b9ff16a14c73`

### DB 同一性の範囲

Syft 1.44.0 squashed CycloneDX、Grype 0.112.0、v6.1.10 2026-12-12T06:22:59Z、
DB 自動更新停止。native_reports と compare_native.read の整合性検査を再利用し、前後で設定・DB 配布元を照合した。
ベース更新では対象 tree と index の意図した変更を確認した。

- 配布 SHA-256 `2d4bbda8d937495a62940a73ccc7a7f960424fa2067ca081289f533424c5fddf`
- base 展開後 `ce8f2a5a74fa99efe96ec80b18cbc6850fddd711919cc93badfaa3d157a727df`
- ローカル展開後 `c5d8bd4395b5c7bcf9b9fa3859ece82084478811d159b9cf125cf92108369204`

npm 初回と pair の amd64 はローカル側の digest であり、CI 間比較だけでは参考扱い。
前回配布物を検算して import した同一 DB を再利用し、前後の SHA-256 を検算。
全 16 SBOM の再スキャンで各 CI の matches と JSON 多重集合が一致した範囲で評価した。
ローカルのアプリ版問い合わせは通信制限で失敗し、一部で Ubuntu EOL の警告あり。
展開差の原因は未確定。他の DB 差や未検証の生成主体を許容する根拠にはしない。

構造検証と差分集計は 16 成果物で約 2.7 秒。ローカル再スキャンと DB 前後検算は 10 件約 63 秒、6 件約 55 秒。
CI とローカルの Grype 実効設定の差は DB キャッシュの配置のみ。最終版の両 CPU は展開後も base と一致。
前回記録の DB 検算結果を再利用し、今回各 runner の配布バイトを別途検算したわけではない。

[PR 228 CI](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49038610233) と
[PR 229 CI](https://github.com/jay34986/DevContainerStaticAnalysis/actions/runs/49038688225) の Gate 成功。
ベース変更後は両 CPU の評価をやり直す。通常の Gate 成功は自動マージ許可ではない。
