# PR 検証と品質ゲート

`PR Validation` は `develop` / `main` 向けの PR、`develop` への push、手動実行で動きます。
ワークフローにパスフィルターを設定せず、ジョブの実行要否を Git の差分から決定します。
PR ではベースと head の共通祖先からの差分、push ではイベントの更新前後の差分を取ります。
ファイル名は NUL 区切りで処理し、リネームは削除と追加の両方を判定します。
PR の変更判定はベースコミットの分類器で実行します。
ベースに分類器がまだない導入時は、Git が共通祖先を特定できれば全検証を実行します。
手動実行は push と同様に単一コミットを検証します。従来の個別ワークフローの手動起動も利用できます。

| 変更パス | 必要な検証 |
| --- | --- |
| `.devcontainer/**` | Docker-free 単体テスト、Hadolint、イメージビルド・スキャン・テスト |
| README 生成スクリプト、バージョン・README 生成・CI の単体テスト、Jev の実装・単体テスト・JSON 設定 | Docker-free 単体テスト |
| Dependabot 分類スクリプトとそのテスト | Docker-free 単体テスト |
| [候補ポリシー](merge-policy.md) の JSON、判定スクリプト、単体テスト | Docker-free 単体テスト |
| `scripts/dependency_versions.py` | Docker-free 単体テスト、イメージビルド・スキャン・テスト |
| その他の `tests/**`（イメージテスト、バージョン比較、Linter fixture を含む） | Docker-free 単体テスト、イメージビルド・スキャン・テスト |
| `config/yamllint_config.yml` | Yamllint、イメージビルド・スキャン・テスト |
| `config/.markdownlint.yml` | Docker-free 単体テスト、Markdownlint、Yamllint、イメージビルド・スキャン・テスト |
| `config/.secretlintrc.json` | イメージビルド・スキャン・テスト |
| `.github/dependabot.yml` | Actionlint、Ghalint、Yamllint、Docker-free 単体テスト |
| `.github/workflows/**`、CI 制御スクリプト、未分類パス | 全検証 |
| `.githooks/**`、`*.sh` | ShellCheck |
| `README.md` | Markdownlint、Docker-free 単体テスト |
| その他の Markdown（プロンプトを除く） | Markdownlint |
| `images/**` のうち上記 Lint の対象外のファイル、`LICENSE`、`.gitignore`、Markdown プロンプト | 検証なし |

1 ファイルが複数の条件に該当する場合も、複数ファイルが変わる場合も、必要なジョブを合算します。
たとえば `.devcontainer/setup.sh` は DevContainer の検証と ShellCheck の両方を起動します。
Git hook の削除や種類の変更も拾うため、`.githooks/` 配下の変更で ShellCheck を起動します。
実際の ShellCheck は Git が追跡する通常ファイルのうち、対応するシェルの shebang がある hook や
`*.sh` を検査します。シェルが明示されていない `*.sh` も検査します。
Markdownlint のプロンプト除外はサブディレクトリにも適用します。

Docker-free ジョブはリポジトリルートから `python -m pytest` でバージョン検証、Jev、CI の判定を含む
単体テストを収集し、実行します。ゲートのテストはワークフローの実行ステップを YAML から読み取ります。
pytest プラグインのテストは一時ディレクトリで pytest を起動し、終了コードと診断を確認します。
イメージジョブは新規ビルドした `dev-container:test` に対して、バージョン・バイナリ確認と
8 種類の Linter の正常系・異常系を実行します。件数は固定せず、PR のイメージテストは一度の pytest で収集・実行し、
空の収集、収集エラー、テスト失敗、スキップ、選択除外、xfail を拒否します。

## README のバージョン一覧

一覧の生成元は `.devcontainer/Dockerfile`、`package.json`、`requirements.txt`、`bootstrap-requirements.txt` です。
Dockerfile の最終ステージのベースイメージと明示的な RPM 指定を掲載し、npm、pipx、pip、curl の指定値には
イメージテストと同じ取得処理を使います。RPM のバージョン指定がなければ `Resolved at build time` と表示します。

RPM は最終ステージのシェル形式の `RUN` で読み取ります。`dnf install -y` と
`dnf --releasever=… install -y` をサポートし、`dnf update -y`、`dnf clean all` と `&&` で連結できます。
パッケージ指定は `NAME` または `NAME-VERSION` で、バージョンには数字とドットを使います。
数字で始まるハイフン区切りの部分はバージョンとして扱います。RPM 用のコマンドを含む行に
`;`、条件分岐、変数展開、JSON 形式などの未対応構文があれば生成は失敗します。
外部スクリプトや動的に組み立てたコマンドの実行内容は一覧の読み取り対象外です。

`main` 向けリリース PR では、PR に含める定義が揃った時点でリポジトリルートから以下を実行し、
生成された `README.md` の差分をリリース PR のブランチにコミットしてください。
リリース元が `develop` の場合は、通常のレビュー経由で README 更新を `develop` に取り込めます。

```bash
python3 scripts/generate_readme.py
python3 scripts/generate_readme.py --check
```

Python 3.10 以降の標準ライブラリで実行できます。別のディレクトリからはスクリプトの絶対パスまたは
相対パスを指定すると、スクリプトが属するチェックアウトの README と定義を読み込みます。
生成コマンドはマーカーの内側を更新し、`--check` はファイルを書き換えず、差分があれば表示して失敗します。

`develop` 向け PR と `develop` への push では、Docker-free ジョブで `--validate` を使用して
現在の定義とマーカーから一覧を生成できることを確認します。入力異常や生成失敗は品質ゲートの失敗になり、
一覧の差分だけでは失敗しません。依存関係更新 PR で README の同期は不要です。
ジョブは `--validate --print` で生成した README を一時ファイルに出力し、
既存設定の `config/.markdownlint.yml` を使って Markdownlint を実行します。
CI から README を自動コミットしたり push したりする処理はありません。

`main` 向け PR ではベース側の分類器の判定にかかわらず Docker-free ジョブを必須にします。
GitHub Actions の `github.sha` が示す PR のマージコミットをチェックアウトし、`--check` の失敗を
集約ゲートに反映します。`develop` 向け PR の README または Markdownlint 設定の変更でも、
旧分類器による unit ジョブのスキップを防ぎます。

## PR Validation Gate

品質ゲートは GitHub Actions の `needs` にあるジョブ結果を検査します。
必要なジョブはすべて `success`、不要なジョブは `skipped` が必要です。
必要なジョブの失敗・未実行・取消は集約ゲートの失敗として表示されます。
変更判定が失敗した場合は、集約ゲートは失敗します。
本文・タイトル編集で base 変更がなければ変更判定を起動せず、集約ジョブは
`PR Metadata Update` として実行します。正式 Gate の名前で skip や success を生成しません。
base 変更や変更情報のない edited は通常判定に進みます。必須チェックの扱いは GitHub 実測待ちです。
ワークフロー全体が取り消され、集約ゲート自体が起動できない場合も、成功した必須チェックは得られません。

Dependabot Jev Review は独立しており、通常の PR でのスキップや Jev の分類・承認結果を
集約ゲートの入力にしません。通常の CI は Dependabot の PR でも同じ基準で動きます。
[Dependabot PR の整理・分類](dependabot-triage.md) の単体テストは固定データとモックで実行します。

## 実行権限と残存リスク

PR のソースを処理するジョブは `contents: read`、資格情報を保存しない checkout を使用します。
リポジトリ Secrets の参照・継承も行いません。集約ゲートは権限なしで動作し、checkout や
テスト生成ファイルの読み込みを行いません。SARIF の公開は別ランナーで行い、
信頼済みの `develop` push / 手動実行で、同じ実行のスキャン成果物だけを処理します。
公開ジョブだけに `security-events: write` を付与し、Dependabot が起動した場合はスキップします。
Actions はコミット SHA で固定します。

PR が変更したテスト、pytest プラグイン、設定や workflow 自体は、テストの削除、判定の変更、
同名チェックの偽装に使われる可能性があります。GitHub Actions の通常の `pull_request` では、
ワークフロー定義も PR の変更の影響を受けます。#204 ではワークフローと検証基盤を
保護対象に指定し、オーナーレビューと信頼済みワークフローの必須化を検討します。
導入段階では PR の CI・テスト・Linter 設定の差分をレビューしてください。
外部フォークの実行承認、マージ競合、ワークフロー全体のキャンセルも、
集約ゲートの成功が取得できない要因です。

## SBOM、脆弱性スキャンとトリアージ

PR の image 判定が true なら、base と merge を amd64 と arm64 で各 1 回ビルドします。
各ジョブは base SHA の control と対象 SHA の source を別に checkout します。
ビルド対象は source のみです。検証スクリプトと Testinfra は control から実行し、
期待バージョンと Linter 設定を source からデータとして読みます。

BuildKit の config digest、Docker image ID、Syft の imageID を照合します。
merge では ID 指定で起動した Testinfra コンテナの Image も照合します。
Grype が CycloneDX から復元する imageID と manifestDigest は bom-ref と version です。
レジストリの manifest は BuildKit materials と観測した index・各 CPU の manifest で検証します。

各ジョブは run と attempt を含む名前で SBOM と証拠を保存し、metadata の SHA-256 を出力します。
compare は 4 件の出力、ファイルハッシュ、対象 SHA と親、tree、CPU、ELF、materials を検査します。
Grype 0.112.0 の DB を 1 回確定し、同じ作業領域で各 SBOM を 1 回スキャンします。
配布物と展開後の SHA-256、schema、built、設定を検査し、自動更新を無効化します。
未来日時または 48 時間以上の DB、対象不足、設定差、説明できない依存差は拒否します。
Dockerfile 差分は従来の同期した Amazon Linux タグ更新だけを許容し、混在変更は比較不能です。
PR の結果は `comparison-<run>-<attempt>` に保存します。develop の SARIF 公開は従来経路です。

Gate は必須処理の成功と判定値の存在を検証します。clear、review、deny はポリシー出力で、
deny を含む正常な判定自体は処理失敗にしません。自動化対象は既存の候補ポリシーが別途判定します。
比較結果は未認証の診断で、常に `merge_authorized=false` です。
旧診断は起動を停止しています。6 ゲート、署名付き receipt、個別承認、Jev は維持し、
統合結果では旧正式証拠を代替できないため、証拠不足は HOLD です。

### 導入と復旧

base に検証コードがない場合、ビルド前に失敗します。初回の Draft も該当します。
所有者審査後、先行コミットの検証コードを信頼済み base に導入してから切り替えます。
PR 側のコードへ自動的に切り替える経路はありません。復旧は Workflow 切り替え以降の変更全体を
レビュー付きで戻します。旧診断だけを再開すると処理が重複します。

### 追加承認後の確認

隔離した対象に検証コードを備えた 2 つの対応 base を用意し、合成 Draft を 1 件使用します。
正常な image 変更 1 回、同一 run の全再実行 1 回で 4 ビルド、4 SBOM、4 スキャン、
2 Testinfra、warm なし、DB と識別子の一致、attempt ごとの独立性を確認します。
次に unit のみの失敗を含む変更 1 回、タイトル編集 1 回、base 変更 1 回を行い、
失敗 Gate の保持、メタデータ専用名、base 変更時の正式 Gate 再評価を確認します。
image 不要の差分を保てない場合は中断し再見積もりします。部分再実行で旧 attempt は受理しません。
機能別の実行時間、課金情報、artifact 容量は実測後に記録します。

- [Grype CLI と重大度・修正状態のオプション](https://oss.anchore.com/docs/reference/grype/cli/)
- [Dependabot と GitHub Actions の権限](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-on-actions)

## arm64

Dockerfile はダウンロード先を `x86_64` / `aarch64` で切り替えます。
公開リポジトリの標準 GitHub ホストランナー `ubuntu-24.04-arm` なら QEMU を介さず
ネイティブでビルドと Testinfra を試行でき、標準ランナーの利用料は無料です。
ビルド・イメージ読込・スキャン・テストをもう 1 つのランナーで行うため、
使用ランナー時間・キャッシュ・同時実行枠の消費は増加します。並列のため待ち時間は実測が必要です。
push と手動実行では従来の image と image_arm64 を使い、develop の SARIF は devcontainer-security を使います。

- [GitHub ホストランナーの仕様と公開リポジトリの利用条件](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

## 検証用 SHA の記録

changes、unit、image、image_arm64、dockerfile は checkout 直後に HEAD と GITHUB_SHA を照合する。
[証拠診断](trusted-ci.md) は固定定義と SHA を含む成功ステップを照合する。権限、イベント、Secrets は変更しない。
