# Windows版インストーラー

Windows側の通話worker（`tools/windows_phone/build_package.ps1` の成果物）と、WSL側の受付アプリ・Pythonランタイム・ブリッジ用ランタイム・起動/停止入口を、1つの配布フォルダ（zip）から一括で導入・削除するための仕組みです。

配布zip `DenwaMate-v0.2.2-windows.zip` は [GitHub Releases（v0.2.2）](https://github.com/zufall-upon/DenwaMate/releases/tag/v0.2.2) から入手します。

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
| `payload/phone-entry/` | 「スマホ受付を有効にする」の入口（`Enable-PhoneReception.cmd` / `.ps1`）と登録処理（`PhoneWorker.ps1`）。導入先にコピーされます |

WSLの受付アプリは、起動のたびに `src/main.rs`（ブリッジ）をrustcでビルドし、通話にはAsteriskを使います。まっさらなUbuntuにはビルドに必要なCコンパイラが無いため、配布物には**同じソースからビルド済みのブリッジ**を同梱し、起動入口が `DENWAMATE_BRIDGE` でそれを渡します。受付アプリは、ソースのハッシュが一致するときだけこれを使い、一致しなければ従来どおりその場でビルドします。

## 前提

- Windows 10/11、WSL2、**Ubuntu 26.04 (amd64) のWSLディストリビューション**（例: `wsl --install -d Ubuntu-26.04`）
- そのディストリビューションに `python3`（3.12以上、標準で入っています）。Cコンパイラや追加パッケージは不要で、導入中にダウンロードはしません（まっさらなUbuntu 26.04で確認、下記。ただし通信を遮断した状態での確認はしていません）。Asteriskが使う共有ライブラリが足りない場合は、導入時に不足名を表示して止まります。
- `Install.cmd` はWindows PowerShell 5.1を、それ自身のモジュール設定で起動します（PowerShell 7の端末から実行しても動きます）。
- 導入に管理者権限は不要です。スマホ受付には開発者モードが必要で、オンにする操作は管理者が行います。
- スマホ受付を使う場合、スマホはWindowsの「設定」の「Bluetooth」でふつうにペアリングします。
- Phone Link（スマホ連携）の通話機能はオフにしておきます。同じ電話回線を2つのアプリで取り合わないためです。Phone Link自体の削除は不要です。

## 導入

[GitHub Releases（v0.2.2）](https://github.com/zufall-upon/DenwaMate/releases/tag/v0.2.2) から `DenwaMate-v0.2.2-windows.zip` をダウンロードして展開し、`Install.cmd` を実行します。

配布物は未署名のため、Windowsが警告（SmartScreen）を表示することがあります。入手元がこのリポジトリのReleaseであることを確かめてから実行してください。

既定値:

| 項目 | 既定 | 変更するオプション |
| --- | --- | --- |
| Windows側の導入先 | `%LOCALAPPDATA%\Programs\DenwaMate` | `-InstallRoot` |
| WSLディストリビューション | `Ubuntu-26.04` | `-Distro` |
| WSL側のアプリ | `~/.local/share/denwamate/app` | `-WslAppDir` |
| WSL側の履歴・APIキー等 | `~/.local/share/denwamate/private` | `-WslPrivateDir` |
| 画面のポート | 8765（8766は本人専用画面用に予約） | `-Port` |
| スタートメニュー | `DenwaMate` フォルダに起動・停止・スマホ受付を有効にする・アンインストール | `-ShortcutDirectory` / `-NoShortcuts` |
| ヘッドセットのハンズフリー切替 | 有効 | `-DisableHeadsetSwitch` |
| 通話worker（スマホ受付）の登録 | **しない**（導入後に「スマホ受付を有効にする」から登録） | `-RegisterPhoneWorker`（導入中に同じ確認をする） |

例（PowerShellから）:

```powershell
powershell -ExecutionPolicy Bypass -File .\Install.ps1 -Distro Ubuntu-26.04
```

導入先が既にある場合は上書きせず止まります。途中で失敗した場合は、その回に作ったものだけを取り消します。既存のWSL側データ置き場（履歴・APIキー）を指定した場合は中身を変えずに再利用します。

作ったものは導入先の `install.json` に記録され、WSL側の作成物には導入IDの目印を置きます。

## スマホ受付を有効にする

通話workerのパッケージには署名がないため、登録には開発者モードが必要です。

1. Windowsの「設定」を開きます。
2. 「システム」を選びます。
3. 「開発者向け」を選びます。
4. 「開発者モード」をオンにし、表示される確認に同意します。
5. スタートメニューの「DenwaMate」フォルダにある「スマホ受付を有効にする」を開きます（`-NoShortcuts` で導入した場合は導入先の `Enable-PhoneReception.cmd`）。
6. 内容を読み、登録する場合は `yes` と入力します。それ以外の入力では何も登録しません。

開発者モードがオフの場合は登録を試さずに止まり、上の手順を表示して「開発者向け」の設定画面（`ms-settings:developers`）を開きます。この導入とは別の場所の通話workerが登録済みの場合、既存の登録は変更しません。登録した内容は `install.json` に記録します。

## 起動・停止

- 起動: スタートメニューの「DenwaMate」または導入先の `DenwaMate.cmd`。既存の `tools/windows_launcher.py` が受付を起動し、準備ができたらブラウザで画面を開きます。通話や有料接続は自動では始まりません。
- 停止: 起動した窓で Ctrl+C、またはスタートメニューの「DenwaMateを停止」（`DenwaMate-Stop.cmd`）。この導入のアプリから起動した処理だけに停止を依頼し、強制終了はしません。止まらない場合はその旨を表示します。

## 削除

スタートメニューの「DenwaMateをアンインストール」または導入先の `Uninstall.cmd`。

- 先に停止を確認し、確認できなければ削除しません。
- `install.json` に記録したファイル・ショートカット、WSL側のアプリとこの導入で作ったPython環境・ランタイムだけを削除します。記録にないものは残して表示します。
- 履歴とAPIキー（WSL側のデータ置き場）は残します。消す場合は `Uninstall.ps1 -RemoveUserData`（この導入で作ったデータ置き場だけが対象）。
- 通話workerは、この導入で登録した場合（「スマホ受付を有効にする」または `-RegisterPhoneWorker`）だけ登録を解除します。

## 配布物を作る（開発者向け）

```powershell
pwsh -File installer\windows\Build-WindowsInstaller.ps1 -OutputDirectory <新しいフォルダ> [-Ref <コミット>] [-PhonePackage <build_package.ps1の出力>]
```

- 指定コミットの `git archive` からアプリとインストーラー自身を取り出します。
- `-PhonePackage` を省くと `build_package.ps1` でビルドします（MSVCが必要）。どちらの場合も固定ハッシュと一致しなければ止まります。
- 固定版debはビルド用WSL（`-BuildDistro`、既定 `DenwaMate-Ubuntu-26.04`）で `tools/setup_poc.sh --download-only` により取得します。インストール・登録・起動・署名・公開は一切しません。

## 確認済みの範囲（2026-12-03）

既存の受付用WSLディストリビューションの別ディレクトリと、新しく作ったUbuntu 26.04.1のディストリビューション（一般ユーザー、sudo権限なし、Cコンパイラと ensurepip なし）で、いずれも別の導入先・別ポート、APIキーなし、ヘッドセット切替無効、通話worker未登録の条件で確認しました。

- 配布zipの展開、Windows PowerShell 5.1での導入（PowerShell 7の端末から `Install.cmd` を呼んだ場合を含む）
- 起動入口からの起動と画面の表示（HTTP 200）、停止入口での停止
- 削除。既定では履歴とAPIキーの置き場を残し、`-RemoveUserData` ではこの導入で作ったWSL側のデータも消す
- 空白と日本語を含むフォルダへ展開し、ダウンロード扱いの印（Zone.Identifier）を付けた状態での導入

新しいUbuntuには起動時のブリッジのビルドに必要なCコンパイラが無いため、配布物に同梱したビルド済みブリッジと固定版 `libxslt1.1` を使います。

「スマホ受付を有効にする」の入口は、テスト用に作ったUbuntu 26.04のディストリビューションと、別の導入先・ショートカット作成先で確認しました。通話workerは登録していません。

- 入口のショートカットが作られ、導入先の `Enable-PhoneReception.cmd` を指すこと
- 開発者モードがオフと判定した場合（判定を差し替えて確認）は、手順を表示して登録を試さないこと
- 確認で `yes` 以外を入力した場合は、登録状態が変わらないこと
- 削除で入口が消えること

## 未確認・未対応

- 通信を遮断した状態（オフライン）での導入
- エクスプローラーからのダブルクリックでの実行、スタートメニューからの起動
- 既定の導入先（`%LOCALAPPDATA%`）と既定のスタートメニューへの導入
- 「スマホ受付を有効にする」または `-RegisterPhoneWorker` による実際の通話workerの登録と、その登録解除
- 開発者モードがオフのときに設定画面が自動で開くこと
- Phone Linkを使ったことのないPCで、Bluetoothのペアリングだけで電話回線が使えること
- 実際の着信・通話・有料API接続
- 別のWindows PC・別のユーザー（ユーザー名に空白や日本語、OneDrive配下のフォルダ、組織のポリシー）
- WSLが未導入、または仮想化が無効なPCでの導入
- ブラウザでダウンロードしたzipをエクスプローラーで展開する操作と、その際の警告表示
- Windowsのバージョン・言語の違い、Edge以外の既定ブラウザ
- Bluetooth・Phone Link・ヘッドセットなど、PCごとに異なる機器
- ヘッドセット切替の常設導入（`tools/windows_phone/install_headset_switch.ps1`）はインストーラーに含みません。
