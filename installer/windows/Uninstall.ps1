param([switch]$RemoveUserData)
# Remove only what install.json records for this installation.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:WSL_UTF8 = '1'
$root = [IO.Path]::GetFullPath($PSScriptRoot)
$receiptPath = Join-Path $root 'install.json'
if (!(Test-Path -LiteralPath $receiptPath)) { Write-Host 'install.json がありません。削除を中止しました。' -ForegroundColor Red; exit 1 }
$r = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($r.product -ne 'DenwaMate' -or $r.format -ne 1 -or [IO.Path]::GetFullPath($r.install_root) -ne $root) {
    Write-Host 'この場所の導入記録ではありません。削除を中止しました。' -ForegroundColor Red
    exit 1
}

Write-Host 'DenwaMateを停止しています...'
& wsl.exe -d $r.distro -e sh ($r.wsl_scripts + '/wsl-stop.sh') $r.wsl_app
if ($LASTEXITCODE) { Write-Host '停止を確認できないため、削除を中止しました。画面で通話を終えてから、もう一度実行してください。' -ForegroundColor Red; exit 1 }

if ($r.headset_switch_installed) {
    . (Join-Path $root 'PhoneWorker.ps1')
    if (!(Remove-DenwaMateHeadsetSwitch -Receipt $r -InstallRoot $root)) {
        Write-Host 'ヘッドセット切替を削除できないため、削除を中止しました。管理者の確認を許可して、もう一度実行してください。' -ForegroundColor Red
        exit 1
    }
}

if ($r.phone_worker_registered) {
    $expected = [IO.Path]::GetFullPath((Join-Path $root 'windows-phone'))
    foreach ($package in @(Get-AppxPackage -Name $r.phone_package_name)) {
        if ([IO.Path]::GetFullPath($package.InstallLocation) -eq $expected) {
            Write-Host '通話workerの登録を解除しています...'
            # The worker's own records stay with the history unless user data is removed.
            if (!$RemoveUserData -and $package.IsDevelopmentMode) {
                Remove-AppxPackage -Package $package.PackageFullName -PreserveApplicationData
            } else {
                Remove-AppxPackage -Package $package.PackageFullName
            }
        }
    }
}

$wslArgs = @('--app', $r.wsl_app, '--private', $r.wsl_private, '--install-id', $r.install_id)
if ($RemoveUserData) { $wslArgs += '--remove-private' }
& wsl.exe -d $r.distro -e sh ($r.wsl_scripts + '/wsl-uninstall.sh') @wslArgs
if ($LASTEXITCODE) { Write-Host 'WSL側の削除を完了できませんでした。上の表示を確認してください。' -ForegroundColor Red; exit 1 }

foreach ($path in @($r.shortcuts)) { if ($path -and (Test-Path -LiteralPath $path)) { Remove-Item -LiteralPath $path } }
if ($r.shortcut_directory -and (Test-Path -LiteralPath $r.shortcut_directory) -and
        !(Get-ChildItem -LiteralPath $r.shortcut_directory -Force)) { Remove-Item -LiteralPath $r.shortcut_directory }
foreach ($path in @($r.files)) { if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { Remove-Item -LiteralPath $path } }
foreach ($dir in @(Get-ChildItem -LiteralPath $root -Recurse -Directory | Sort-Object { $_.FullName.Length } -Descending)) {
    if (!(Get-ChildItem -LiteralPath $dir.FullName -Force)) { Remove-Item -LiteralPath $dir.FullName }
}
if (!(Get-ChildItem -LiteralPath $root -Force)) { Remove-Item -LiteralPath $root }
else { Write-Host "導入記録にないファイルは残しました: $root" -ForegroundColor Yellow }
if ($RemoveUserData) { Write-Host 'DenwaMateを削除しました(履歴・APIキーも削除)。' -ForegroundColor Green }
else { Write-Host "DenwaMateを削除しました。履歴とAPIキーは残しています: $($r.wsl_private)" -ForegroundColor Green }
exit 0
