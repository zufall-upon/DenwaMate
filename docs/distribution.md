# Windows・Ubuntu向け導入パッケージ

基準日：2026-11-10。更新日：2026-11-15。これはオンライン依存準備付きの導入パッケージであり、配布許可・実機合格・フェーズ1完成・初版完成を意味しない。

## 同一版の梱包

`.github/workflows/distribution.yml`は`distribution/windows-ubuntu`ブランチへのpushで自動起動し、手動の`workflow_dispatch`も保持する。他のブランチへのpush、タグ、pull requestでは自動起動しない。GitHubの手動起動は既定ブランチにworkflowが存在することが必要。同じイベントの完全コミットSHAをcheckoutし、指定SHAとHEADの一致を確認する。明示リストにある通常ファイルのGit blobだけを読み、個別に内容確認したSHA-256と一致したときだけ梱包する。Ubuntu 26.04 amd64のビルド環境で、そのGit blobからRust 1.93.1でbridgeを一度だけ生成し、同じ実行物と`BRIDGE-BUILD.json`をWindows ZIPとUbuntu tar.gzに入れる。作業treeの変更・未追跡ファイル・任意ディレクトリ・シンボリックリンクは取り込まない。両方の`DenwaMate/DISTRIBUTION.json`に同じ`source_commit`と各ファイルハッシュを記録する。出力は排他的に新規作成し、既存ファイルを置換しない。

対象内容はアプリケーションのRust/Python/Webソース、両OSの導入・起動・削除入口、合成音声fixture、この手引き。秘密・私的費用観測・台帳・録音・履歴・元の実験画像・個人用デスクトップ自動操作・開発専用検査・過去の相談文書は含めない。fixtureの発話・Rust/Python内の模擬受付例は架空の試験入力であり、実通話記録ではない。内容確認済みハッシュは変更検出用で、自動秘密検出や将来の変更の安全性を証明するものではない。含まれるファイルの変更時は内容を再確認して一覧を更新する。

Actionsの梱包jobは15分、Windows入口jobは10分以内、artifactの保持は3日で、Releaseは作成しない。pushまたは手動起動は利用枠・費用・保存容量を使い得るため、実行前に本人の許可・権限・対象コミットと追加課金を生じない条件を確認する。quota拒否、未起動、片方だけ成功、成果物取得失敗は両OS配布の成功ではない。新しいOSS repositoryへ移す場合も権限・予算・利用可否を再確認する。タグ作成・Release公開・有料API・実通話は今回の対象外。

## 対象と未検証

対象は**Ubuntu 26.04 amd64**とWindowsの**WSL2 Ubuntu 26.04 amd64**。Windowsネイティブ実行形式ではない。梱包runnerのUbuntu 24.04はアプリの対応版ではない。bridgeは同梱し、Asterisk等はネットワークで固定版を取得する。`python3`、`dpkg`/`dpkg-deb`、`apt-get`、`ldd`/`ldconfig`、必要なOS共有ライブラリと接続可能なUbuntu package repositoryが必要。通常の導入・起動に`cc`や`rustc`は不要。OS packageの導入やsudoは行わず、必要な依存が利用できなければ理由を出して停止する。

検査は同一版・包含/除外と、実際の両形式からの隔離環境での導入・非課金起動・削除・保全を扱う。Windows runnerの梱包やWSL入口の検査は、実Windows/WSL2での導入・起動の代わりではない。実Windows/WSL2、本人のUbuntu実機での新パッケージ確認、ブラウザ聴取、HGW、Bluetooth、実API、実通話、実費、製品としての安全性はそれぞれ別に確認が必要。梱包・CI成功を実機成功や製品完成へ読み替えない。

```sh
python3 tools/make_distribution.py ubuntu /path/to/new-ubuntu.tar.gz --revision FULL_COMMIT_SHA --also-windows /path/to/new-windows.zip
# 旧入口も同じWindows梱包処理。省略時の版はHEAD。
python3 tools/make_windows_bundle.py /path/to/new-windows.zip --revision FULL_COMMIT_SHA
```

配布側のビルドにはUbuntu 26.04 amd64、Rust 1.93.1、C linker、`readelf`が必要。既存の開発用Rust環境を使う場合は`DENWAMATE_BUILD_RUSTC`にその`rustc`の絶対パスを指定できる。`BRIDGE-BUILD.json`は元コミット・ソース/実行物のSHA-256・Rust/linker/libcの版・rustc実行物/Rust標準ライブラリ/linkerのSHA-256・実行したビルド条件・ELFの動的リンカとライブラリ・GLIBC symbol版を記録する。生成時はELFと共有ライブラリ、Ubuntu 26.04での実行を検査し、導入・起動時にも記録とハッシュ、ELF、共有ライブラリを検査する。ハッシュは改変検出であり署名や配布元の真正性の証明ではない。成果は信頼できる経路で取得・照合する。

親ディレクトリは事前に用意する。途中失敗で残った新規ファイルは不完全物として利用しない。取得後は両方のメタデータのコミットとハッシュを照合し、既存treeに混ぜず展開する。`DENWAMATE_PRIVATE`はソースの外のLinux filesystem上の絶対パスを指定し、本人所有0700の私有領域を用いる。

旧コミットのローカル梱包は保全してよい。現在のコミットの成果とは区別する。存在自体を実機合格・公開許可とは扱わない。

## 費用・既存データをリセットしない

アプリは既定で非課金mock。有料開始の条件は従来のLive＋Responses累積30 USDと、費用照合・当該ソースの計画・明示開始を維持する。時間/usage停止は金額上限の保証ではない。配布物から過去観測を除いたことを、過去費用ゼロや新しい許可と扱わない。

コード内にあった台帳以前の観測は、私有`budget-private/baseline.json`へ分離した。欠落・不正・危険な所有/権限・読み込み後の変更時は有料開始を拒否し、ゼロ件の台帳を自動生成しない。非課金画面は過去データなしでも利用できる。既存ledger、active/未確定marker、消費済み計画は消去しない。元の観測・根拠・ledgerを必ず保全する。

既存利用者は、更新前の`tools/api_budget.py`と`tools/api_setup.py`を私有領域に保全する。対応する旧ソースのハッシュを確認し、import/実行せず定数だけを移す補助入口がある。既存baselineは上書きしない。対応外の旧ソースなら推測せず停止する。

```sh
python3 tools/migrate_budget_baseline.py /private/previous-tools "$DENWAMATE_PRIVATE"
```

これは観測の移送だけでAPI開始やledger初期化ではない。別マシンへ移す際はbaselineも秘密ファイル同様に私的経路で引き継ぎ、対象所有者0600、親0700とする。元の診断録音先は旧マシンの私有パスのまま保持されるため、新マシンで自動的に録音を有効化しない。ledgerの観測移送は既存`budget_transfer.py`を使う場合もbaselineの引継ぎが別途必要。私有ファイルを配布物やGitへ入れない。旧ソースで登録した計画は新しい実行指紋と一致しないので再利用不可。費用観測や消費済み状態を消さず、許可されたときだけ新ソースの計画・費用照合を行う。今回の有料禁止は解除しない。

## 導入・起動・削除

Ubuntuでは展開した`DenwaMate`で次を使う。Windowsでは既存の対応WSL2ディストリビューション名を確認し、PowerShellで展開先から各入口を呼ぶ。WSLの導入、登録解除、既定変更、OS機能変更、再起動はしない。指定したディストリビューションがWSL2・Ubuntu 26.04 amd64でなければ停止する。

```sh
sh install.sh
sh start.sh                 # http://127.0.0.1:8765/ 、停止はCtrl-C
sh uninstall.sh
```

```powershell
.\Install.ps1 -Distribution 'Ubuntu-26.04'
.\Start.ps1 -Distribution 'Ubuntu-26.04'
.\Uninstall.ps1 -Distribution 'Ubuntu-26.04'
```

実際の名前を`wsl --list --verbose`で確認して指定する。導入後は展開物を消してもWSL内の`~/.local/share/DenwaMate/versions/<コミットSHA>/start.sh`と`uninstall.sh`を使用できる。配布物の入口も同じ版だけを対象にする。WSL内のパスまたは`DENWAMATE_INSTALL_ROOT`の絶対パスに空白があっても引用して使う。

既定の導入先は`~/.local/share/DenwaMate/versions/<コミットSHA>`、私有データは従来どおり`$HOME/_temp/DenwaMate`。`DENWAMATE_INSTALL_ROOT`と`DENWAMATE_PRIVATE`は別々の絶対パスに変更できる。導入時の私有領域・runtime・Pythonを記録し、起動時に別の環境変数で勝手に切り替えない。`DENWAMATE_PORT=8767`等は起動ごとに指定できる。既存サービスを停止せず、port競合時は別portを使う。

固定版Ubuntu debをUbuntu archiveの固定HTTPS URLから取得し、SHA-256を検査して私有`.sortie-env/runtime`に展開する。APT索引が未取得・整理済みでも取得でき、OSの索引更新やAPT hookの実行はしない。必要な共有ライブラリのうち対応する固定版を用意したものは、システムに欠落している場合だけ私有runtimeに追加する。既存の互換runtimeは再利用し、不完全・非互換ならそのまま停止する。Pythonの既存専用環境またはシステムの`websockets==15.0.1`を再利用する。システムに本当に未導入かつ専用環境がない場合のみ、固定URL・SHA-256のpure Python wheelをライセンス表示と共に私有`.sortie-env`に配置する。既存の別版や壊れた版は未導入と見なさず変更しない。取得物は各提供元のライセンス条件を確認する必要がある。セットアップは有料APIや電話を開始しない。

debとwheelはリダイレクト後もHTTPSのみ許可し、HTTP等への移動先は取得前に拒否する。404、タイムアウト、ハッシュ不一致などでは導入を停止し、失敗した取得の一時stageを回収する。ネットワークと取得先を確認して再試行し、解決しなければ保守担当へ連絡する。検証を迂回して取得物を使わない。既存データや既存依存は置き換えないが、先に準備が完了した新規の私有依存は残る場合がある。

固定版URLは将来消失・変更され得るため、恒久的な取得可能性は保証できない。固定ハッシュは内容の一致確認であり、安全性・最新の脆弱性対策・ライセンス適合性を保証しない。保守担当は配布前および継続運用中に各依存の取得可能性、ライセンス条件と安全性を再評価する。自動的に別版や別取得先へ切り替えない。

削除は記録した版の変更されていない所有ファイルのみ。記録の欠落、置換、symlink、追加ファイルなどがあれば削除を拒否する。公開起動入口からの実行中は版ごとのロックで削除を拒否し、実行プロセスへ停止信号を送らない。部分導入で記録済みのファイルは削除できるが、記録前に中断された未知ファイルは自動削除しない。再実行は未導入なら何もしない。別版、共有runtime・Python、設定、baseline、ledger、録音、履歴、既存WSL/OSおよび稼働中の処理は削除・停止しない。対象のアプリを自分で停止した後に削除する。失敗時はメッセージを控え、私有データや所有不明ファイルを消さずに調査する。

## 統合担当への共通変更

- `poc_runtime.py`へ既存共有処理を移し、`check_poc.py`は同じモジュールidentityを公開する互換入口とした。通常起動・着信・Mobile・SIP profileは共有モジュールを直接参照し、開発検査群を必要としない。
- `budget_baseline.py`と移送補助を追加。`api_budget.py`/`api_setup.py`の過去観測・診断先は私有baselineへ移し、不明時の拒否を追加した。ledgerの版・既存データ・費用上限・消費済み状態は変更しない。実行指紋は私有baselineの内容と共有依存も束縛し、配布しないデスクトップ補助は不在自体を束縛する。再起動時を含め、変更・追加後に以前の計画は使えない。
- Webの過去個別観測を一般的な引継ぎ説明へ変更。Rustの合成入力に関する履歴ラベルだけを一般化し、判定文字列・受付の挙動は変えていない。ママ代理UXは実装していない。
- 元の現用tree・既存server・私有ファイルには適用していない。統合前にbaselineを保全・移送し、通常の非課金検査を実施する。実機・有料確認を今回の静的検査で代替しない。
