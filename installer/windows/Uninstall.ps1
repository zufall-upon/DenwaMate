param([switch]$RemoveUserData, [switch]$KeepPhoneWorker)
# Remove only what install.json records for this installation. An update passes
# -KeepPhoneWorker: a phone worker registered outside this folder stays
# registered, and the next version uses it when it is the same.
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

. (Join-Path $root 'PhoneWorker.ps1')
if ((Get-DenwaMateReceptionState $r.port) -eq 'call') {
    Write-Host '通話中のため、削除を中止しました。画面で通話を終えてから、もう一度実行してください。' -ForegroundColor Red
    exit 1
}
Write-Host 'DenwaMateを停止しています...'
& wsl.exe -d $r.distro -e sh ($r.wsl_scripts + '/wsl-stop.sh') $r.wsl_app
if ($LASTEXITCODE) { Write-Host '停止を確認できないため、削除を中止しました。画面で通話を終えてから、もう一度実行してください。' -ForegroundColor Red; exit 1 }
# The tray application leaves by itself once the reception has stopped.
$tray = Join-Path $root 'DenwaMate.exe'
function Get-TrayProcess { @(Get-Process -Name DenwaMate -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $tray }) }
$until = (Get-Date).AddSeconds(30)
while ((Get-TrayProcess).Count -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 300 }
if ((Get-TrayProcess).Count) {
    Write-Host 'タスクトレイのDenwaMateが終了していないため、削除を中止しました。タスクトレイで「終了」を選んでから、もう一度実行してください。' -ForegroundColor Red
    exit 1
}

# Fixed line: an update (-KeepPhoneWorker) keeps the network settings for the
# next version; a removal reverts DenwaMate's .wslconfig line and removes its
# firewall rules (one administrator confirmation).
$network = Join-Path $root 'FixedLineNetwork.ps1'
if (!$KeepPhoneWorker -and (Test-Path -LiteralPath $network)) {
    try {
        . $network
        $null = Disable-DenwaMateFixedLineNetwork
    } catch { Write-Host "固定電話の通信の設定を元に戻せませんでした: $($_.Exception.Message)" -ForegroundColor Yellow }
}

if ($r.headset_switch_installed) {
    if (!(Remove-DenwaMateHeadsetSwitch -Receipt $r -InstallRoot $root)) {
        Write-Host 'ヘッドセット切替を削除できないため、削除を中止しました。管理者の確認を許可して、もう一度実行してください。' -ForegroundColor Red
        exit 1
    }
}

if ($r.phone_worker_registered) {
    # This version's registration folder, and the folder used before v0.2.10.
    $inside = [IO.Path]::GetFullPath((Join-Path $root 'windows-phone'))
    $own = @($inside)
    try { $own += Get-DenwaMateWorkerFolder $root } catch { }
    foreach ($package in @(Get-AppxPackage -Name $r.phone_package_name)) {
        if (!$package.InstallLocation) { continue }
        $mine = @($own | Where-Object { Test-DenwaMateSamePath $package.InstallLocation $_ }).Count -gt 0
        if (!$mine) {
            Write-Host "通話workerの登録は別の場所のものなので残します: $($package.InstallLocation)"
        } elseif ($KeepPhoneWorker -and !(Test-DenwaMateSamePath $package.InstallLocation $inside)) {
            Write-Host "更新のため、通話workerの登録は残します: $($package.InstallLocation)"
        } else {
            Write-Host '通話workerの登録を解除しています...'
            # The worker's own records stay with the history unless user data is removed.
            if (!$RemoveUserData -and $package.IsDevelopmentMode) {
                Remove-AppxPackage -Package $package.PackageFullName -PreserveApplicationData
            } else {
                Remove-AppxPackage -Package $package.PackageFullName
            }
            if ($r.phone_worker_replaced_from -and (Test-Path -LiteralPath $r.phone_worker_replaced_from)) {
                Write-Host "この導入は、別の導入先の通話workerを入れ替えていました: $($r.phone_worker_replaced_from)" -ForegroundColor Yellow
                Write-Host 'そちらでスマホ受付を使うときは、そちらの「スマホ受付を有効にする」を実行してください。' -ForegroundColor Yellow
            }
            Remove-DenwaMateUnusedWorkerFolder $package.InstallLocation $r.phone_package_name
        }
    }
}
# Windows makes this hidden folder in a folder it registers a worker from, and
# leaves it there after the registration is removed. Not in install.json.
$metadata = Join-Path $root 'windows-phone\microsoft.system.package.metadata'
if (Test-Path -LiteralPath $metadata) {
    $folder = Join-Path $root 'windows-phone'
    $name = $r.phone_package_name
    if (!$name) { try { $name = (Read-DenwaMateWorkerManifest (Join-Path $folder 'AppxManifest.xml')).Name } catch { } }
    if ($name -and !@(Get-AppxPackage -Name $name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $folder }).Count) {
        Remove-Item -LiteralPath $metadata -Recurse -Force
    }
}

$wslArgs = @('--app', $r.wsl_app, '--private', $r.wsl_private, '--install-id', $r.install_id)
if ($RemoveUserData) { $wslArgs += '--remove-private' }
& wsl.exe -d $r.distro -e sh ($r.wsl_scripts + '/wsl-uninstall.sh') @wslArgs
if ($LASTEXITCODE) { Write-Host 'WSL側の削除を完了できませんでした。上の表示を確認してください。' -ForegroundColor Red; exit 1 }

foreach ($path in @($r.shortcuts)) { if ($path -and (Test-Path -LiteralPath $path)) { Remove-Item -LiteralPath $path } }
if ($r.shortcut_directory -and (Test-Path -LiteralPath $r.shortcut_directory) -and
        !(Get-ChildItem -LiteralPath $r.shortcut_directory -Force)) { Remove-Item -LiteralPath $r.shortcut_directory }
foreach ($path in @($r.files)) {
    if (!$path -or !(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
    # A just-closed tray application can hold its file for a moment.
    for ($try = 1; ; $try++) {
        try { Remove-Item -LiteralPath $path; break }
        catch { if ($try -ge 20) { throw }; Start-Sleep -Milliseconds 300 }
    }
}
# Start-up and update logs of this installation.
foreach ($name in 'denwamate.log', 'denwamate.log.1', 'action.log') {
    $log = Join-Path $root ('logs\' + $name)
    if (Test-Path -LiteralPath $log -PathType Leaf) { Remove-Item -LiteralPath $log }
}
foreach ($dir in @(Get-ChildItem -LiteralPath $root -Recurse -Directory | Sort-Object { $_.FullName.Length } -Descending)) {
    if (!(Get-ChildItem -LiteralPath $dir.FullName -Force)) { Remove-Item -LiteralPath $dir.FullName }
}
if (!(Get-ChildItem -LiteralPath $root -Force)) { Remove-Item -LiteralPath $root }
else { Write-Host "導入記録にないファイルは残しました: $root" -ForegroundColor Yellow }
if ($RemoveUserData) { Write-Host 'DenwaMateを削除しました(履歴・APIキーも削除)。' -ForegroundColor Green }
else { Write-Host "DenwaMateを削除しました。履歴とAPIキーは残しています: $($r.wsl_private)" -ForegroundColor Green }
exit 0
