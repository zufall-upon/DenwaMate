param(
    # For checks only: replace the developer mode reading, or do not open Settings.
    [ValidateSet('Auto', 'On', 'Off')][string]$DeveloperMode = 'Auto',
    [switch]$NoSettings,
    # Used by DenwaMate.cmd before it starts: do nothing unless an older phone
    # worker is registered.
    [switch]$OnlyIfOutdated
)
# Start menu entry: register this installation's phone worker (replacing an
# older DenwaMate worker), then the standby headset switch (one administrator
# approval, skipped when already registered).
# Exit 0 = registered, declined or nothing to do, 2 = developer mode off,
# 3 = another publisher's or several registrations, 4 = DenwaMate is running,
# 5 = the older worker was not replaced, 1 = failed.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = [IO.Path]::GetFullPath($PSScriptRoot)
$receiptPath = Join-Path $root 'install.json'
if (!(Test-Path -LiteralPath $receiptPath)) { Write-Host 'install.json がありません。導入先の入口から実行してください。' -ForegroundColor Red; exit 1 }
$receipt = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($receipt.product -ne 'DenwaMate' -or $receipt.format -ne 1 -or [IO.Path]::GetFullPath($receipt.install_root) -ne $root) {
    Write-Host 'この場所の導入記録ではありません。登録を中止しました。' -ForegroundColor Red
    exit 1
}
try {
    . (Join-Path $root 'PhoneWorker.ps1')
    if ($OnlyIfOutdated) {
        if ((Get-DenwaMateWorkerStatus -InstallRoot $root).State -ne 'outdated') { exit 0 }
        Write-Host ''
        Write-Host 'DenwaMateを起動する前に、スマホ受付の通話workerを今回の版に入れ替えます(「スマホ受付を有効にする」と同じ操作です)。' -ForegroundColor Yellow
    }
    $state = Register-DenwaMatePhoneWorker -Receipt $receipt -InstallRoot $root -DeveloperMode $DeveloperMode -NoSettings:$NoSettings
    if ($state -eq 'registered' -or $state -eq 'current-elsewhere') {
        # The uninstaller removes the registration only when the receipt records it.
        [IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
        Write-Host 'スマホ受付を有効にしました。' -ForegroundColor Green
        try {
            $null = Add-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $root
            [IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
        } catch {
            Write-Host "ヘッドセット切替を登録できませんでした: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
} catch {
    Write-Host "通話workerを登録できませんでした: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
if ($state -eq 'developer-mode-off') { exit 2 }
if ($state -eq 'elsewhere') { exit 3 }
if ($state -eq 'running') { exit 4 }
if ('unrestorable', 'not-removed', 'restored', 'restore-failed' -contains $state) { exit 5 }
exit 0