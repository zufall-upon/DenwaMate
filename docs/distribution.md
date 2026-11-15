# Windows・Ubuntu向けソース配布基盤

基準日：2026-11-10。更新日：2026-11-15。これは配布基盤であり、インストーラー・配布許可・実機合格・フェーズ1完成・初版完成ではない。

## 同一版の梱包

`.github/workflows/distribution.yml`は`distribution/windows-ubuntu`ブランチへのpushで自動起動し、手動の`workflow_dispatch`も保持する。他のブランチへのpush、タグ、pull requestでは自動起動しない。GitHubの手動起動は既定ブランチにworkflowが存在することが必要。WindowsとUbuntuは同じイベントの完全コミットSHAをcheckoutし、指定SHAとHEADの一致を確認する。明示リストにある通常ファイルのGit blobだけを読み、個別に内容確認したSHA-256と一致したときだけWindows ZIPとUbuntu tar.gzを作る。作業treeの変更・未追跡ファイル・任意ディレクトリ・シンボリックリンクは取り込まない。両方の`DenwaMate/DISTRIBUTION.json`に同じ`source_commit`と各ファイルハッシュを記録する。出力は排他的に新規作成し、既存ファイルを置換しない。

対象内容はアプリケーションのRust/Python/Webソース、セットアップと起動用シェル、合成音声fixture、この手引き。秘密・私的費用観測・台帳・録音・履歴・元の実験画像・個人用デスクトップ自動操作・開発専用検査・過去の相談文書は含めない。fixtureの発話・Rust/Python内の模擬受付例は架空の試験入力であり、実通話記録ではない。内容確認済みハッシュは変更検出用で、自動秘密検出や将来の変更の安全性を証明するものではない。含まれるファイルの変更時は内容を再確認して一覧を更新する。

Actionsの各jobは10分以内、artifactの保持は3日で、Releaseは作成しない。pushまたは手動起動は利用枠・費用・保存容量を使い得るため、実行前に本人の許可・権限・対象コミットと追加課金を生じない条件を確認する。quota拒否、未起動、片方だけ成功、成果物取得失敗は両OS配布の成功ではない。新しいOSS repositoryへ移す場合も権限・予算・利用可否を再確認する。タグ作成・Release公開・有料API・実通話は今回の対象外。

## 対象と未検証

対象は**Ubuntu 26.04 amd64**とWindowsの**WSL2 Ubuntu 26.04 amd64**。Windowsネイティブ実行形式ではない。梱包runnerのUbuntu 24.04はアプリの対応版ではない。ランタイムは同梱しない。26.04 amd64、`python3`、`dpkg`/`dpkg-deb`、`apt-get`、Cコンパイラ、必要な共有ライブラリが必要。

静的・非課金検査では実コミットから両形式を作成し、同一版・包含/除外・依存閉包・展開した公開入口と非課金の費用保護を確認する。Windows/WSL2の転送・セットアップ、実機、ブラウザ聴取、HGW、Bluetooth、実API、実通話、実費、製品としての安全性は未検証。ソースの梱包成功をアプリの実OS動作・製品完成・配布承認へ読み替えない。

```sh
python3 tools/make_distribution.py windows /path/to/new-windows.zip --revision FULL_COMMIT_SHA
python3 tools/make_distribution.py ubuntu /path/to/new-ubuntu.tar.gz --revision FULL_COMMIT_SHA
# 旧入口も同じWindows梱包処理。省略時の版はHEAD。
python3 tools/make_windows_bundle.py /path/to/new-windows.zip --revision FULL_COMMIT_SHA
```

親ディレクトリは事前に用意する。途中失敗で残った新規ファイルは不完全物として利用しない。取得後は両方のメタデータのコミットとハッシュを照合し、既存treeに混ぜず展開する。`DENWAMATE_PRIVATE`はソースの外のLinux filesystem上の絶対パスを指定し、本人所有0700の私有領域を用いる。

ローカル検証済みの梱包を保全する場合は、Git対象外の`packages/DenwaMate-windows.zip`と`packages/DenwaMate-ubuntu.tar.gz`を使える。`check_distribution.py`はこれらがある場合も現在のコミット・内容との一致を確認する。存在自体を実機合格・公開許可とは扱わない。

## 費用・既存データをリセットしない

アプリは既定で非課金mock。有料開始の条件は従来のLive＋Responses累積30 USDと、費用照合・当該ソースの計画・明示開始を維持する。時間/usage停止は金額上限の保証ではない。配布物から過去観測を除いたことを、過去費用ゼロや新しい許可と扱わない。

コード内にあった台帳以前の観測は、私有`budget-private/baseline.json`へ分離した。欠落・不正・危険な所有/権限・読み込み後の変更時は有料開始を拒否し、ゼロ件の台帳を自動生成しない。非課金画面は過去データなしでも利用できる。既存ledger、active/未確定marker、消費済み計画は消去しない。元の観測・根拠・ledgerを必ず保全する。

既存利用者は、更新前の`tools/api_budget.py`と`tools/api_setup.py`を私有領域に保全する。対応する旧ソースのハッシュを確認し、import/実行せず定数だけを移す補助入口がある。既存baselineは上書きしない。対応外の旧ソースなら推測せず停止する。

```sh
python3 tools/migrate_budget_baseline.py /private/previous-tools "$DENWAMATE_PRIVATE"
```

これは観測の移送だけでAPI開始やledger初期化ではない。別マシンへ移す際はbaselineも秘密ファイル同様に私的経路で引き継ぎ、対象所有者0600、親0700とする。元の診断録音先は旧マシンの私有パスのまま保持されるため、新マシンで自動的に録音を有効化しない。ledgerの観測移送は既存`budget_transfer.py`を使う場合もbaselineの引継ぎが別途必要。私有ファイルを配布物やGitへ入れない。旧ソースで登録した計画は新しい実行指紋と一致しないので再利用不可。費用観測や消費済み状態を消さず、許可されたときだけ新ソースの計画・費用照合を行う。今回の有料禁止は解除しない。

## 起動

`tools/start_wsl_poc.sh`は専用Python環境があればそれを、なければ`python3`を使う。`websockets==15.0.1`が必要。既存の別版や不完全な環境は削除・再作成しない。専用環境が存在せずシンボリックリンクでもない場合に限り、まずシステム側を確認する。

```sh
python3 -c 'import importlib.util; print("missing" if importlib.util.find_spec("websockets") is None else "installed")'
python3 -c 'import websockets; from websockets.sync.server import serve; print(websockets.__version__)'
```

1行目が`missing`の場合だけ、ネットワーク・venv/pipが利用可能なら次を使える。他のimport失敗は無視しない。専用環境が既存なら上の`python3`を`"$DENWAMATE_PRIVATE/.sortie-env/python/bin/python"`へ置き換えて検査する。

```sh
mkdir -p "$DENWAMATE_PRIVATE/.sortie-env"
python3 -m venv "$DENWAMATE_PRIVATE/.sortie-env/python"
"$DENWAMATE_PRIVATE/.sortie-env/python/bin/python" -m pip install 'websockets==15.0.1'
```

展開した`DenwaMate`内から`sh tools/setup_poc.sh`、`sh tools/start_wsl_poc.sh`を使う。前者は固定版を私有領域へ展開し既存の非互換runtimeを置換しない。セットアップはネットワークを使うが有料APIや電話を開始しない。後者は過去費用の要確認状態を保持してローカル画面を起動する。既存サービスを止めず、port競合時は`DENWAMATE_PORT=8767 sh tools/start_wsl_poc.sh`等の別portを用いる。開発用`check_poc.py`一式や個人用Dots操作runnerは配布せず、アプリが使う共有部分は`poc_runtime.py`へ分離している。画面からの明示opt-in音声経路は維持する。

## 統合担当への共通変更

- `poc_runtime.py`へ既存共有処理を移し、`check_poc.py`は同じモジュールidentityを公開する互換入口とした。通常起動・着信・Mobile・SIP profileは共有モジュールを直接参照し、開発検査群を必要としない。
- `budget_baseline.py`と移送補助を追加。`api_budget.py`/`api_setup.py`の過去観測・診断先は私有baselineへ移し、不明時の拒否を追加した。ledgerの版・既存データ・費用上限・消費済み状態は変更しない。実行指紋は私有baselineの内容と共有依存も束縛し、配布しないデスクトップ補助は不在自体を束縛する。再起動時を含め、変更・追加後に以前の計画は使えない。
- Webの過去個別観測を一般的な引継ぎ説明へ変更。Rustの合成入力に関する履歴ラベルだけを一般化し、判定文字列・受付の挙動は変えていない。ママ代理UXは実装していない。
- 元の現用tree・既存server・私有ファイルには適用していない。統合前にbaselineを保全・移送し、通常の非課金検査を実施する。実機・有料確認を今回の静的検査で代替しない。
