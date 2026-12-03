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
| `payload/linux/debs/` | `tools/setup_poc.sh` が使う固定版のAsterisk 22.5.2・Rust 1.93.1・liburiparser1 |
| `payload/python/` | websockets 15.0.1（固定ハッシュの純Python wheel） |
| `payload/wsl/` | WSL側の導入・停止・削除スクリプト |

WSLの受付アプリは起動のたびに `src/main.rs`（ブリッジ）を同梱のrustcでビルドし、通話にはAsteriskを使います。そのため、ブリッジは「ソース＋固定版rustc」として同梱し、導入時に一度ビルドできることを確かめます。

## 前提

- Windows 10/11、WSL2、**Ubuntu 26.04 (amd64) のWSLディストリビューション**（例: `wsl --install -d Ubuntu-26.04`）
- そのディストリビューションに `python3`（3.12以上）と Cコンパイラ（`gcc`）。Asteriskが使う共有ライブラリが足りない場合は、導入時に不足名を表示して止まります。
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
2. zipを展開し、Windows PowerShell 5.1で導入（ショートカット3つ、WSL側のアプリ・Python・ランタイム、ブリッジの試しビルド）
3. 起動入口から起動し、`http://127.0.0.1:8791/` がHTTP 200で画面を返す
4. 停止入口で停止し、ポートが閉じて処理が残らない
5. 削除（既定）でプログラム・ショートカット・Python・ランタイムが消え、履歴置き場だけ残る
6. 前後で現用の8765の待受状態と登録済み通話パッケージが変わらない

## 未確認・未対応

- **まっさらなUbuntu 26.04 WSLへの導入は未確認**です（確認は既存の受付用ディストリビューション内の別ディレクトリで行いました）。gcc やAsteriskの共有ライブラリが無い環境では、導入時に不足を表示して止まる作りですが、その表示も実環境では未確認です。
- `-RegisterPhoneWorker`（通話workerの登録）と、その登録解除は実行していません。実機の電話登録にあたるため、この準備段階では試していません。
- 実際の着信・通話・有料API接続は試していません。
- 既定のスタートメニュー・既定の導入先（`%LOCALAPPDATA%`）への導入は試していません（試験では別フォルダを指定）。
- ヘッドセット切替の導入（`tools/windows_phone/install_headset_switch.ps1`）は含めていません。
- 配布物は未署名です。ダウンロードしたzipではWindowsの警告が出る場合があります。
