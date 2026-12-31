# PR 検証と品質ゲート

`PR Validation` は `develop` / `main` 向けの PR、`develop` への push、手動実行で動きます。
ワークフローにパスフィルターを設定せず、ジョブの実行要否を Git の差分から決定します。
PR ではベースと head の共通祖先からの差分、push ではイベントの更新前後の差分を取ります。
ファイル名は NUL 区切りで処理し、リネームは削除と追加の両方を判定します。
PR の変更判定はベースコミットの分類器で実行します。
ベースに分類器がまだない導入時は、Git が共通祖先を特定できれば全検証を実行します。
手動実行でも全検証を実行できます。従来の個別ワークフローの手動起動も利用できます。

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
8 種類の Linter の正常系・異常系を実行します。どちらも件数を固定せず、収集と実行を
別のステップにし、空の収集、収集エラー、テスト失敗、スキップ、選択除外、xfail を拒否します。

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
変更判定が失敗した場合は、実行が取り消されていなければ全ジョブを試行し、集約ゲートは失敗します。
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

Syft が CycloneDX SBOM を作成し、Grype は重大度・修正の有無を問わず検出します。
修正可能な脆弱性への絞り込みは適用せず、表、JSON、SARIF を出力します。SBOM とレポートは
実行の `devcontainer-security` artifact で確認できます。ビルド、SBOM、DB を含むスキャンの
実行や成果物の生成に失敗した場合は、必要なイメージジョブと集約ゲートが失敗します。
SARIF の公開は信頼済み develop 上の別ジョブで、その結果はジョブ一覧に表示されます。

現段階では検出件数・重大度による機械的な失敗を設定しません。従来も検出による
失敗条件がなく、比較可能なベースラインと承認済み例外台帳がまだないためです。
この間は、同一 Grype DB で得たベースと PR の結果を可能な範囲で比較し、
**修正状態を問わず新規・悪化した High/Critical**をマージ前レビューの優先対象とします。
既存・修正未提供の High/Critical も影響と緩和策を評価し、担当者と再評価期限を記録します。
例外は個別の Issue に CVE、パッケージ、対象バージョン、理由、緩和策、承認者と期限を記録し、
全結果を表示したままレビューします。期限切れは再審査します。
自動マージ（#204）有効化前に、同一 DB での差分比較と期限付き例外を含むゲートを検討します。

- [Grype CLI と重大度・修正状態のオプション](https://oss.anchore.com/docs/reference/grype/cli/)
- [Dependabot と GitHub Actions の権限](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-on-actions)

## arm64

Dockerfile はダウンロード先を `x86_64` / `aarch64` で切り替えます。
公開リポジトリの標準 GitHub ホストランナー `ubuntu-24.04-arm` なら QEMU を介さず
ネイティブでビルドと Testinfra を試行でき、標準ランナーの利用料は無料です。
ビルド・イメージ読込・スキャン・テストをもう 1 つのランナーで行うため、
使用ランナー時間・キャッシュ・同時実行枠の消費は増加します。並列のため待ち時間は実測が必要です。
image 判定が true のとき image と image_arm64 の両方で同じ 33 件の成功を要求します。
false の場合は両方の skip を要求します。arm64 の結果は devcontainer-security-arm64 に保存し、
develop の SARIF 登録には従来の devcontainer-security を使います。

- [GitHub ホストランナーの仕様と公開リポジトリの利用条件](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

## 検証用 SHA の記録

changes、unit、image、image_arm64、dockerfile は checkout 直後に HEAD と GITHUB_SHA を照合する。
[証拠診断](trusted-ci.md) は固定定義と SHA を含む成功ステップを照合する。権限、イベント、Secrets は変更しない。
