# Phone worker registration shared by Install.ps1 -RegisterPhoneWorker and
# Enable-PhoneReception.ps1. Dot-source this file.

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