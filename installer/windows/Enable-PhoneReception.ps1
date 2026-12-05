param(
    # For checks only: replace the developer mode reading, or do not open Settings.
    [ValidateSet('Auto', 'On', 'Off')][string]$DeveloperMode = 'Auto',
    [switch]$NoSettings,
    # Used by DenwaMate before it starts: do nothing unless an older phone
    # worker is registered, a failed replacement left none, or none is
    # registered and the person has not yet answered the offer to register.
    [switch]$OnlyIfOutdated
)
# Start menu entry: register this installation's phone worker (replacing an
# older DenwaMate worker), then the standby headset switch (one administrator
# approval, skipped when already registered).
# Exit 0 = registered, declined or nothing to do, 2 = developer mode off,
# 3 = another publisher's or several registrations, 4 = DenwaMate is running,
# 5 = the older worker was not replaced, 6 = no phone worker is left registered
# (DenwaMate does not start; the next start guides again), 1 = failed.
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
function Save-Receipt { [IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false)) }
try {
    . (Join-Path $root 'PhoneWorker.ps1')
    if ($OnlyIfOutdated) {
        $status = Get-DenwaMateWorkerStatus -InstallRoot $root
        if ($receipt.phone_worker_recovery) {
            if ($status.State -ne 'absent') {
                # Registered again by other means: nothing left to recover.
                Set-DenwaMateReceiptValue $receipt 'phone_worker_recovery' $null
                Save-Receipt
                if ($status.State -ne 'outdated') { exit 0 }
            }
        } elseif ($status.State -eq 'different' -or $status.State -eq 'newer') {
            # Never offered by itself: two installations would keep swapping.
            if ($status.State -eq 'newer') { Write-Host '今回より新しい版の通話workerが登録されているため、入れ替えていません。' -ForegroundColor Yellow }
            else { Write-Host '同じ版番号で中身が違う通話workerが登録されています。入れ替えるときは「スマホ受付を有効にする」を開いてください。' -ForegroundColor Yellow }
            Write-DenwaMateRegistration $status
            exit 0
        } elseif ($status.State -eq 'absent') {
            # None registered on this PC: offer it until the person answers.
            $offer = Read-DenwaMateOffer
            if ($offer -eq 'declined') { exit 0 }
            if ($offer -eq 'developer-mode-off' -and !(Test-DenwaMateDeveloperMode $DeveloperMode)) { exit 0 }
            Write-Host ''
            Write-Host 'スマホ受付の通話workerが、このPCにまだ登録されていません。' -ForegroundColor Yellow
            Write-Host 'スマホの着信を受付で扱うには、この登録が必要です。受付画面だけを使う場合は「いいえ」を選んでください。'
        } elseif ($status.State -ne 'outdated') { exit 0 }
        if ($status.State -eq 'outdated') {
            Write-Host ''
            Write-Host 'DenwaMateを起動する前に、スマホ受付の通話workerを確認します(「スマホ受付を有効にする」と同じ操作です)。' -ForegroundColor Yellow
        }
    }
    $before = (Get-DenwaMateWorkerStatus -InstallRoot $root).State
    $state = Register-DenwaMatePhoneWorker -Receipt $receipt -InstallRoot $root -DeveloperMode $DeveloperMode -NoSettings:$NoSettings -AllowUnrestorable:(!$OnlyIfOutdated)
    if ($state -eq 'restore-failed') {
        Save-Receipt
        Write-Host 'スマホ受付の通話workerが登録されていません。DenwaMateは起動していません。もう一度起動すると、登録し直す案内が出ます。' -ForegroundColor Red
    } elseif ($state -eq 'restored') {
        Save-Receipt
    }
    if ($before -eq 'absent' -and !$receipt.phone_worker_recovery) {
        # The answer to a first registration; the start check does not ask again.
        if ($state -eq 'declined') {
            Save-DenwaMateOffer 'declined'
            Write-Host 'DenwaMateは受付画面だけで使えます。次の起動からは、この確認を出しません。'
            Write-Host 'あとで登録するときは、受付画面の準備(3/5)の「このPCでスマホ受付を有効にする」か、タスクトレイのDenwaMateのメニューの「スマホ受付を有効にする」を選んでください。'
        } elseif ($state -eq 'developer-mode-off') {
            Save-DenwaMateOffer 'developer-mode-off'
        }
    }
    if ($state -eq 'registered' -or $state -eq 'current-elsewhere') {
        # The uninstaller removes the registration only when the receipt records it.
        Save-Receipt
        Clear-DenwaMateOffer
        Write-Host 'スマホ受付を有効にしました。' -ForegroundColor Green
        try {
            $null = Add-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $root
            Save-Receipt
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
if ($state -eq 'restore-failed') { exit 6 }
if ('unrestorable', 'not-removed', 'restored', 'newer' -contains $state) { exit 5 }
exit 0
