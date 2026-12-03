# Windows版インストーラー（準備版）

Windows側の通話worker（`tools/windows_phone/build_package.ps1` の成果物）と、WSL側の受付アプリ・Pythonランタイム・ブリッジ用ランタイム・起動/停止入口を、1つの配布フォルダ（zip）から一括で導入・削除するための仕組みです。

**状態: 準備版（未公開・未署名）。** 下の「確認済み」以外は未確認です。GitHub Releaseやpublic配布はしていません。`distribution/windows-ubuntu` の旧資産とは別物で、旧資産は完成インストーラーとして扱いません。

## 配布物の中身

| 場所 | 内容 |
| --- | --- |
| `Install.cmd` / `Install.ps1` | 導入（Windows PowerShell 5.1で動作） |
| `Uninstall.cmd` / `Uninstall.ps1` | 削除（導入先にもコピーされます） |
| `manifest.json` | 配布物すべてのSHA256と元のGitコミット |
| `payload/app.tar` | 受付アプリ一式（`git archive`） |
| `payload/windows-phone/` | 通話worker。`tools/windows_phone/normal_release.py` の固定ハッシュと全ファイル一致したものだけを同梱 |
| `payload/linux/debs/` | `tools/setup_poc.sh` が使う固定版のAsterisk 22.5.2・Rust 1.93.1・liburiparser1・libxslt1.1 |
| `payload/linux/bridge` | 同じコミットの `src/main.rs` を固定版rustcでビルドしたブリッジと、そのソースのハッシュ |
| `payload/python/` | websockets 15.0.1（固定ハッシュの純Python wheel） |
| `payload/wsl/` | WSL側の導入・停止・削除スクリプト |

WSLの受付アプリは、起動のたびに `src/main.rs`（ブリッジ）をrustcでビルドし、通話にはAsteriskを使います。まっさらなUbuntuにはビルドに必要なCコンパイラが無いため、配布物には**同じソースからビルド済みのブリッジ**を同梱し、起動入口が `DENWAMATE_BRIDGE` でそれを渡します。受付アプリは、ソースのハッシュが一致するときだけこれを使い、一致しなければ従来どおりその場でビルドします。

## 前提

- Windows 10/11、WSL2、**Ubuntu 26.04 (amd64) のWSLディストリビューション**（例: `wsl --install -d Ubuntu-26.04`）
- そのディストリビューションに `python3`（3.12以上、標準で入っています）。Cコンパイラや追加パッケージは不要で、導入中にダウンロードはしません（まっさらなUbuntu 26.04で確認、下記。ただし通信を遮断した状態での確認はしていません）。Asteriskが使う共有ライブラリが足りない場合は、導入時に不足名を表示して止まります。
- `Install.cmd` はWindows PowerShell 5.1を、それ自身のモジュール設定で起動します（PowerShell 7の端末から実行しても動きます）。
- 管理者権限は不要です（通話workerの登録には開発者モードが必要）。

## 導入

配布zipを展開し、`Install.cmd` を実行します。既定値:

| 項目 | 既定 | 変更するオプション |
| --- | --- | --- |
| Windows側の導入先 | `%LOCALAPPDATA%\Programs\DenwaMate` | `-InstallRoot` |
| WSLディストリビューション | `Ubuntu-26.04` | `-Distro` |
| WSL側のアプリ | `~/.local/share/denwamate/app` | `-WslAppDir` |
| WSL側の履歴・APIキー等 | `~/.local/share/denwamate/private` | `-WslPrivateDir` |
| 画面のポート | 8765（8766は本人専用画面用に予約） | `-Port` |
| スタートメニュー | `DenwaMate` フォルダに起動・停止・アンインストール | `-ShortcutDirectory` / `-NoShortcuts` |
| ヘッドセットのハンズフリー切替 | 有効 | `-DisableHeadsetSwitch` |
| 通話worker（スマホ受付）の登録 | **しない** | `-RegisterPhoneWorker`（確認で yes を入力したときだけ登録） |

例（PowerShellから）:

```powershell
powershell -ExecutionPolicy Bypass -File .\Install.ps1 -Distro Ubuntu-26.04
```

導入先が既にある場合は上書きせず止まります。途中で失敗した場合は、その回に作ったものだけを取り消します。既存のWSL側データ置き場（履歴・APIキー）を指定した場合は中身を変えずに再利用します。

作ったものは導入先の `install.json` に記録され、WSL側の作成物には導入IDの目印を置きます。

## 起動・停止

- 起動: スタートメニューの「DenwaMate」または導入先の `DenwaMate.cmd`。既存の `tools/windows_launcher.py` が受付を起動し、準備ができたらブラウザで画面を開きます。通話や有料接続は自動では始まりません。
- 停止: 起動した窓で Ctrl+C、またはスタートメニューの「DenwaMateを停止」（`DenwaMate-Stop.cmd`）。この導入のアプリから起動した処理だけに停止を依頼し、強制終了はしません。止まらない場合はその旨を表示します。

## 削除

スタートメニューの「DenwaMateをアンインストール」または導入先の `Uninstall.cmd`。

- 先に停止を確認し、確認できなければ削除しません。
- `install.json` に記録したファイル・ショートカット、WSL側のアプリとこの導入で作ったPython環境・ランタイムだけを削除します。記録にないものは残して表示します。
- 履歴とAPIキー（WSL側のデータ置き場）は残します。消す場合は `Uninstall.ps1 -RemoveUserData`（この導入で作ったデータ置き場だけが対象）。
- 通話workerは、この導入で登録した場合だけ登録を解除します。

## 配布物を作る（開発者向け）

```powershell
pwsh -File installer\windows\Build-WindowsInstaller.ps1 -OutputDirectory <新しいフォルダ> [-Ref <コミット>] [-PhonePackage <build_package.ps1の出力>]
```

- 指定コミットの `git archive` からアプリとインストーラー自身を取り出します。
- `-PhonePackage` を省くと `build_package.ps1` でビルドします（MSVCが必要）。どちらの場合も固定ハッシュと一致しなければ止まります。
- 固定版debはビルド用WSL（`-BuildDistro`、既定 `DenwaMate-Ubuntu-26.04`）で `tools/setup_poc.sh --download-only` により取得します。インストール・登録・起動・署名・公開は一切しません。

## 確認済み（2026-12-03、隔離環境）

隔離環境 `M:\_work\__DenwaMate\_testenv` と、WSL内の別ディレクトリ `/home/user/_temp/DenwaMate-installer-wintest`、ポート8791、APIキーなし、ヘッドセット切替無効、通話worker未登録で、次を実物で通しました（`_testenv\run-windows-installer-e2e.ps1`）。

1. コミットからの配布物作成（通話workerの固定ハッシュ一致、zip作成）
2. zipを展開し、Windows PowerShell 5.1で導入（ショートカット3つ、WSL側のアプリ・Python・ランタイム・ビルド済みブリッジ）
3. 起動入口から起動し、`http://127.0.0.1:8791/` がHTTP 200で画面を返す
4. 停止入口で停止し、ポートが閉じて処理が残らない
5. 削除（既定）でプログラム・ショートカット・Python・ランタイムが消え、履歴置き場だけ残る
6. 前後で現用の8765の待受状態と登録済み通話パッケージが変わらない

## まっさらなWSLでの確認（2026-12-03）

既存の受付用ディストリビューションとは別に、テスト専用のディストリビューション `DenwaMate-InstallTest`（保存先 `M:\_work\__DenwaMate\_testenv\fresh-wsl\distro`）を `wsl --install Ubuntu-26.04 --name ... --location ... --no-launch` で新しく作り、一般ユーザー（sudo権限なし）を既定にして確認しました（`_testenv\run-windows-installer-fresh-wsl.ps1`）。

- 新しいUbuntu 26.04.1 には **Cコンパイラ（gcc/cc）と ensurepip が無い**ことを確認。
- 最初の試行で見つかった不具合と修正:
  1. PowerShell 7の端末から `Install.cmd` を実行すると、Windows PowerShell 5.1 が `Get-FileHash` を読み込めず、配布物の確認で止まった → ハッシュ計算を.NETの直接呼び出しに変え、`Install.cmd`/`Uninstall.cmd` でモジュールパスを初期化。
  2. Asteriskが `libxslt.so.1` 不足で起動できなかった → 固定版 `libxslt1.1` を同梱。
  3. 受付アプリが起動時にブリッジをビルドできない（Cコンパイラ無し） → ビルド済みブリッジを同梱。
- 修正後、空白と日本語を含むフォルダへ展開し、ダウンロード扱いの印（Zone.Identifier）を付けた状態で、`Install.cmd`（既定のWSL側パス）→ 起動入口で `http://127.0.0.1:8792/` がHTTP 200 → 停止 → `Uninstall.cmd -RemoveUserData`（テスト専用データ）まで通り、WSL側の作成物は残りませんでした。確認後、テスト用ディストリビューションだけを登録解除しました。現用の8765の待受と登録済み通話パッケージは前後で変わっていません。
- 導入は同梱物だけを使い、既存ランタイムの再利用や導入中のダウンロードはしません。通信を遮断した状態での確認はしていません。
- `Uninstall.cmd` の実行後に「指定されたパスが見つかりません」が表示されていた（削除自体は成功）→ 自分自身を消したあとの表示を出さないように修正。

## 別のPCへの導入について

別のWindows PCは用意できていません。上の「まっさらなWSL」で次の点は代えて確認しました。

- WSL側が初期状態（ツール・ライブラリ・ランタイム無し、一般ユーザー）
- ダウンロードしたzipを、空白や日本語を含む場所へ展開した状態
- PowerShell 7の端末からの起動

次の差分は代えられず、**未確認**です。

- Windows側が別のPC・別のユーザー（ユーザー名に空白や日本語、OneDrive配下のフォルダ、組織のポリシー）
- WSL自体が未導入、または仮想化が無効なPC（`wsl --install` からの導入）
- 実際にブラウザでダウンロードしたzipの扱い（SmartScreen、エクスプローラーでの展開）
- Windowsのバージョン・言語の違い、Edge以外の既定ブラウザ
- Bluetooth・Phone Link・ヘッドセットなど、PCごとに異なる機器（通話workerの登録をしないため、そもそも今回の範囲外）

## 未確認・未対応

- 別のWindows PCでの導入（上記の差分）。
- `-RegisterPhoneWorker`（通話workerの登録）と、その登録解除は実行していません。実機の電話登録にあたるため、この準備段階では試していません。
- 実際の着信・通話・有料API接続は試していません。
- 既定のスタートメニュー・既定の導入先（`%LOCALAPPDATA%`）への導入は試していません（試験では別フォルダを指定）。
- ヘッドセット切替の導入（`tools/windows_phone/install_headset_switch.ps1`）は含めていません。
- 配布物は未署名です。ダウンロードしたzipではWindowsの警告が出る場合があります。
