# Phone worker registration and the standby headset switch, shared by
# Install.ps1 -RegisterPhoneWorker, Enable-PhoneReception.ps1 and Uninstall.ps1.
# Dot-source this file.
$DenwaMateHeadsetRoot = Join-Path $env:ProgramData 'DenwaMate\HeadsetSwitch'

function Set-DenwaMateReceiptValue($Receipt, [string]$Name, $Value) {
    if ($Receipt -is [Collections.IDictionary]) { $Receipt[$Name] = $Value }
    else { $Receipt | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force }
}

# 'present', 'partial' or 'absent'. Reading needs no administrator approval.
function Get-DenwaMateHeadsetSwitchState([string]$SwitchRoot) {
    $targets = Test-Path -LiteralPath (Join-Path $SwitchRoot 'targets.json')
    $tasks = @('HeadsetSwitch Off', 'HeadsetSwitch On' | Where-Object {
        Get-ScheduledTask -TaskPath '\DenwaMate\' -TaskName $_ -ErrorAction SilentlyContinue })
    if ($targets -and $tasks.Count -eq 2) { return 'present' }
    if ($targets -or $tasks.Count) { return 'partial' }
    return 'absent'
}

function Test-DenwaMateHeadsetOwner($Receipt, [string]$SwitchRoot) {
    $path = Join-Path $SwitchRoot 'owner.txt'
    return (Test-Path -LiteralPath $path) -and ([IO.File]::ReadAllText($path)).Trim() -eq $Receipt.install_id
}

# A separate process: the script ends itself with an exit code.
function Invoke-DenwaMateHeadsetScript([string]$InstallRoot, [string[]]$Arguments) {
    $script = Join-Path $InstallRoot 'install_headset_switch.ps1'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script @Arguments | Out-Host
    return $LASTEXITCODE
}

# Registers the standby headset switch with one administrator approval. An
# existing registration is reused as it is. Returns 'disabled', 'reused',
# 'partial', 'no-headset', 'installed', 'declined' or 'failed'.
function Add-DenwaMateHeadsetSwitch {
    param(
        [Parameter(Mandatory=$true)]$Receipt,
        [Parameter(Mandatory=$true)][string]$InstallRoot,
        [string]$SwitchRoot = $DenwaMateHeadsetRoot
    )
    if (!$Receipt.headset_switch) {
        Write-Host 'ヘッドセット切替は使わない設定(-DisableHeadsetSwitch)で導入されているため、登録しません。'
        return 'disabled'
    }
    $state = Get-DenwaMateHeadsetSwitchState $SwitchRoot
    if ($state -eq 'present') {
        if (Test-DenwaMateHeadsetOwner $Receipt $SwitchRoot) { Set-DenwaMateReceiptValue $Receipt 'headset_switch_installed' $true }
        Write-Host 'ヘッドセット切替はこのPCに登録済みです。そのまま使います(上書きしません)。' -ForegroundColor Green
        return 'reused'
    }
    if ($state -eq 'partial') {
        Write-Host 'ヘッドセット切替の登録が一部だけ残っています。自動では変更しません。手順書の「ヘッドセット切替」を確認してください。' -ForegroundColor Yellow
        return 'partial'
    }
    Write-Host 'Bluetoothヘッドホンのハンズフリーを確認しています(スマホは対象外)...'
    $code = Invoke-DenwaMateHeadsetScript $InstallRoot @('-Detect')
    if ($code -eq 2) {
        Write-Host '対象のヘッドホンがないため、ヘッドセット切替は登録しません。後でペアリングした場合は、もう一度「スマホ受付を有効にする」を実行してください。'
        return 'no-headset'
    }
    if ($code -ne 0) {
        Write-Host 'ヘッドホンを確認できなかったため、ヘッドセット切替は登録していません。' -ForegroundColor Yellow
        return 'failed'
    }
    Write-Host '上のヘッドホンのハンズフリーを、待受中だけ自動でOFFにする仕組みを登録します。'
    Write-Host '管理者の確認が1回出ます。続けて開く画面で内容を確認し、登録する場合は y を入力してください。'
    $code = Invoke-DenwaMateHeadsetScript $InstallRoot @('-Owner', $Receipt.install_id)
    if ($code -eq 0) {
        Set-DenwaMateReceiptValue $Receipt 'headset_switch_installed' $true
        Write-Host 'ヘッドセット切替を登録しました。' -ForegroundColor Green
        return 'installed'
    }
    if ($code -eq 3) { Write-Host 'ヘッドセット切替は登録しませんでした。'; return 'declined' }
    if ($code -eq 4) { Write-Host 'ヘッドセット切替は登録済みのため、変更していません。'; return 'reused' }
    if ($code -eq 2) { Write-Host '対象のヘッドホンが見つからないため、登録しませんでした。'; return 'no-headset' }
    Write-Host 'ヘッドセット切替を登録できませんでした。もう一度「スマホ受付を有効にする」を実行できます。' -ForegroundColor Yellow
    return 'failed'
}

# Removes only the switch this installation registered. $false means it is
# still there and the removal should be retried.
function Remove-DenwaMateHeadsetSwitch {
    param(
        [Parameter(Mandatory=$true)]$Receipt,
        [Parameter(Mandatory=$true)][string]$InstallRoot,
        [string]$SwitchRoot = $DenwaMateHeadsetRoot
    )
    if (!$Receipt.headset_switch_installed) { return $true }
    if (!(Test-DenwaMateHeadsetOwner $Receipt $SwitchRoot)) {
        Write-Host 'ヘッドセット切替の登録は、この導入のものではなくなっているため残します。'
        return $true
    }
    Write-Host 'この導入が登録したヘッドセット切替を削除します(管理者の確認が1回出ます)...'
    return (Invoke-DenwaMateHeadsetScript $InstallRoot @('-Uninstall', '-Owner', $Receipt.install_id)) -eq 0
}

# 'Auto' reads the Windows setting; 'On' and 'Off' replace that reading for checks.
function Test-DenwaMateDeveloperMode([string]$Mode) {
    if ($Mode -ne 'Auto') { return $Mode -eq 'On' }
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock'
    $value = Get-ItemProperty -LiteralPath $key -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue
    return [bool]($value -and $value.AllowDevelopmentWithoutDevLicense -eq 1)
}

# Returns 'registered', 'declined', 'developer-mode-off' or 'elsewhere' and records
# the package in the install receipt. Registration needs the typed answer 'yes'.
function Register-DenwaMatePhoneWorker {
    param(
        [Parameter(Mandatory=$true)]$Receipt,
        [Parameter(Mandatory=$true)][string]$InstallRoot,
        [ValidateSet('Auto', 'On', 'Off')][string]$DeveloperMode = 'Auto',
        [switch]$NoSettings
    )
    $folder = Join-Path $InstallRoot 'windows-phone'
    $manifest = Join-Path $folder 'AppxManifest.xml'
    $xml = New-Object Xml.XmlDocument
    $xml.XmlResolver = $null
    $xml.Load($manifest)
    $name = $xml.SelectSingleNode("/*[local-name()='Package']/*[local-name()='Identity']").GetAttribute('Name')
    $Receipt.phone_package_name = $name
    $existing = @(Get-AppxPackage -Name $name)
    $here = @($existing | Where-Object { $_.InstallLocation -and [IO.Path]::GetFullPath($_.InstallLocation) -eq [IO.Path]::GetFullPath($folder) })
    if ($here.Count) {
        Write-Host 'この導入の通話workerは登録済みです。' -ForegroundColor Green
        $Receipt.phone_worker_registered = $true
        return 'registered'
    }
    if (!(Test-DenwaMateDeveloperMode $DeveloperMode)) {
        Write-Host '開発者モードがオフのため、通話workerは登録していません。' -ForegroundColor Yellow
        Write-Host '次の順に開発者モードをオンにしてから、「スマホ受付を有効にする」を実行してください。'
        Write-Host '  設定 → システム → 開発者向け → 開発者モード'
        if (!$NoSettings) {
            try { Start-Process 'ms-settings:developers' }
            catch { Write-Host '設定画面を自動で開けませんでした。上の順に開いてください。' }
        }
        return 'developer-mode-off'
    }
    if ($existing.Count) {
        Write-Host '通話workerは既に別の場所で登録済みです。既存の登録は変更しません。' -ForegroundColor Yellow
        return 'elsewhere'
    }
    Write-Host '通話worker(スマホ受付用)をこのユーザーに登録します。開発者モードが必要です。'
    Write-Host 'スマホはWindowsの設定(Bluetooth)でペアリングし、Phone Link(スマホ連携)の通話機能はオフにしておいてください。'
    $answer = Read-Host '登録する場合は yes と入力してください'
    if ($answer -cne 'yes') {
        Write-Host '通話workerは登録しませんでした。'
        return 'declined'
    }
    Add-AppxPackage -Register $manifest
    $Receipt.phone_worker_registered = $true
    return 'registered'
}