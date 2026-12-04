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

$DenwaMateWorkerFiles = 'AppxManifest.xml', 'inspect.exe', 'inspect.exe.manifest', 'NormalRelay.dll',
    'Assets\Logo150.png', 'Assets\Logo44.png', 'Assets\StoreLogo.png', 'Assets\reception-closing.wav'

function Read-DenwaMateWorkerManifest([string]$Path) {
    $xml = New-Object Xml.XmlDocument
    $xml.XmlResolver = $null
    $xml.Load($Path)
    $identity = $xml.SelectSingleNode("/*[local-name()='Package']/*[local-name()='Identity']")
    return [pscustomobject]@{
        Name = $identity.GetAttribute('Name')
        Publisher = $identity.GetAttribute('Publisher')
        Version = $identity.GetAttribute('Version')
        Executables = @($xml.SelectNodes("//*[local-name()='Application']") | ForEach-Object { $_.GetAttribute('Executable') })
    }
}

# .NET directly: Get-FileHash is unavailable under an inherited module path.
function Get-DenwaMateFileHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)) } finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}

function Test-DenwaMateSamePath([string]$Left, [string]$Right) {
    if (!$Left -or !$Right) { return $false }
    return [IO.Path]::GetFullPath($Left).TrimEnd('\') -eq [IO.Path]::GetFullPath($Right).TrimEnd('\')
}

# Compares the registered phone worker with this installation's windows-phone
# folder (verified against the pinned release when it was installed). Read only.
# State: 'absent', 'here' (this folder), 'current-elsewhere' (same version and
# files), 'outdated' (same package, other version or files) or 'foreign'.
function Get-DenwaMateWorkerStatus {
    param([Parameter(Mandatory=$true)][string]$InstallRoot)
    $folder = Join-Path $InstallRoot 'windows-phone'
    $manifest = Join-Path $folder 'AppxManifest.xml'
    $wanted = Read-DenwaMateWorkerManifest $manifest
    $existing = @(Get-AppxPackage -Name $wanted.Name)
    $status = [pscustomobject]@{ State = 'absent'; Folder = $folder; Manifest = $manifest; Wanted = $wanted; Package = $null }
    if (!$existing.Count) { return $status }
    $status.Package = $existing[0]
    if ($existing.Count -ne 1 -or $existing[0].Publisher -cne $wanted.Publisher) {
        $status.State = 'foreign'
        return $status
    }
    $location = [string]$existing[0].InstallLocation
    $here = Test-DenwaMateSamePath $location $folder
    $same = [string]$existing[0].Version -eq $wanted.Version
    if ($same -and !$here) {
        foreach ($file in $DenwaMateWorkerFiles) {
            $old = if ($location) { Join-Path $location $file }
            if (!$old -or !(Test-Path -LiteralPath $old -PathType Leaf) -or
                    (Get-DenwaMateFileHash $old) -ne (Get-DenwaMateFileHash (Join-Path $folder $file))) {
                $same = $false
                break
            }
        }
    }
    $status.State = if (!$same) { 'outdated' } elseif ($here) { 'here' } else { 'current-elsewhere' }
    return $status
}

# The manifest that can register the old worker again, or $null when what is
# needed to restore it is not there.
function Get-DenwaMateRestoreManifest($Package, $Wanted) {
    try {
        if (!$Package.IsDevelopmentMode -or !$Package.InstallLocation) { return $null }
        $path = Join-Path $Package.InstallLocation 'AppxManifest.xml'
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
        $old = Read-DenwaMateWorkerManifest $path
        if ($old.Name -cne $Wanted.Name -or $old.Publisher -cne $Wanted.Publisher -or
                $old.Version -ne [string]$Package.Version -or !$old.Executables.Count) { return $null }
        foreach ($executable in $old.Executables) {
            if (!(Test-Path -LiteralPath (Join-Path $Package.InstallLocation $executable) -PathType Leaf)) { return $null }
        }
        return $path
    } catch { return $null }
}

# What is still using the phone worker: the worker process itself, or a DenwaMate
# console (reception and its supervisor run inside it) in a running WSL
# distribution. Stopped distributions are not started. Anything that cannot be
# checked is listed too, so an empty result means stopped.
function Get-DenwaMateWorkerUsers([string[]]$WorkerFolders) {
    $users = @()
    try {
        foreach ($process in @(Get-CimInstance -ClassName Win32_Process -Filter "Name='inspect.exe'" -ErrorAction Stop)) {
            $image = [string]$process.ExecutablePath
            if (!$image) { $users += "確認できない inspect.exe (PID $($process.ProcessId))"; continue }
            foreach ($folder in $WorkerFolders) {
                if (Test-DenwaMateSamePath (Split-Path -Parent $image) $folder) { $users += "通話worker (PID $($process.ProcessId))"; break }
            }
        }
    } catch { $users += "通話workerの処理を確認できません: $($_.Exception.Message)" }
    $encoding = $env:WSL_UTF8
    $env:WSL_UTF8 = '1'
    try {
        $all = @(& wsl.exe -l -q | ForEach-Object { ([string]$_).Trim([char]0, ' ') } | Where-Object { $_ })
        if ($LASTEXITCODE) { throw 'WSLの一覧を取得できません' }
        $running = @(& wsl.exe -l -q --running | ForEach-Object { ([string]$_).Trim([char]0, ' ') } | Where-Object { $_ })
        if ($LASTEXITCODE) { throw '起動中のWSLを確認できません' }
        foreach ($distro in @($running | Where-Object { $all -contains $_ -and $_ -notlike 'docker-desktop*' })) {
            $lines = @(& wsl.exe -d $distro -e ps -eo args)
            if ($LASTEXITCODE) { $users += "WSL ($distro) の処理を確認できません"; continue }
            if (@($lines | Where-Object { $_ -match 'tools/(windows_launcher|poc_server)\.py' }).Count) {
                $users += "WSL ($distro) で起動中のDenwaMate"
            }
        }
    } catch { $users += "WSLの状態を確認できません: $($_.Exception.Message)" }
    finally { $env:WSL_UTF8 = $encoding }
    return $users
}

function Test-DenwaMateWorkerStopped([string[]]$WorkerFolders) {
    $users = @(Get-DenwaMateWorkerUsers $WorkerFolders)
    if (!$users.Count) { return $true }
    Write-Host 'DenwaMateが動いているため、通話workerは入れ替えていません。待受中・通話中は入れ替えません。' -ForegroundColor Yellow
    foreach ($user in $users) { Write-Host "  - $user" }
    Write-Host '通話を終えてから、DenwaMateの窓で Ctrl+C を押すか「DenwaMateを停止」で止め、もう一度実行してください。'
    return $false
}

# Removes the old registration and registers this version; on failure registers
# the old manifest again. -PreserveApplicationData keeps the worker's records.
# Returns 'registered', 'not-removed', 'restored' or 'restore-failed'.
function Update-DenwaMatePhoneWorker($Status, [string]$RestoreManifest) {
    $old = $Status.Package
    $name = $Status.Wanted.Name
    try {
        Write-Host '古い通話workerの登録を外しています...'
        Remove-AppxPackage -Package $old.PackageFullName -PreserveApplicationData -ErrorAction Stop
    } catch {
        Write-Host "古い登録を外せませんでした: $($_.Exception.Message)" -ForegroundColor Red
        if (@(Get-AppxPackage -Name $name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $old.InstallLocation }).Count) {
            Write-Host '元の通話workerの登録はそのままです。'
            return 'not-removed'
        }
    }
    try {
        Write-Host '今回の版の通話workerを登録しています...'
        Add-AppxPackage -Register $Status.Manifest -ErrorAction Stop
        if (!@(Get-AppxPackage -Name $name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $Status.Folder }).Count) {
            throw '登録後に今回の版を確認できません'
        }
        Write-Host '通話workerを今回の版に入れ替えました。' -ForegroundColor Green
        return 'registered'
    } catch {
        Write-Host "今回の版を登録できませんでした: $($_.Exception.Message)" -ForegroundColor Red
    }
    try {
        Write-Host '元の版を登録し直しています...'
        foreach ($left in @(Get-AppxPackage -Name $name)) {
            if (!(Test-DenwaMateSamePath $left.InstallLocation $old.InstallLocation)) {
                Remove-AppxPackage -Package $left.PackageFullName -PreserveApplicationData -ErrorAction Stop
            }
        }
        Add-AppxPackage -Register $RestoreManifest -ErrorAction Stop
        if (!@(Get-AppxPackage -Name $name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $old.InstallLocation }).Count) {
            throw '登録し直した後に元の版を確認できません'
        }
        Write-Host "元の版の通話workerを登録し直しました: $($old.InstallLocation)" -ForegroundColor Yellow
        return 'restored'
    } catch {
        Write-Host "元の版を登録し直せませんでした: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "通話workerは登録されていない可能性があります。元の版のファイルは残っています: $($old.InstallLocation)"
        Write-Host 'DenwaMateを停止したまま、もう一度「スマホ受付を有効にする」を実行してください。'
        return 'restore-failed'
    }
}

# 'Auto' reads the Windows setting; 'On' and 'Off' replace that reading for checks.
function Test-DenwaMateDeveloperMode([string]$Mode) {
    if ($Mode -ne 'Auto') { return $Mode -eq 'On' }
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock'
    $value = Get-ItemProperty -LiteralPath $key -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue
    return [bool]($value -and $value.AllowDevelopmentWithoutDevLicense -eq 1)
}

# Returns 'registered', 'current-elsewhere', 'declined', 'developer-mode-off',
# 'elsewhere', 'running', 'unrestorable', 'not-removed', 'restored' or
# 'restore-failed', and records the package in the install receipt. Registering
# or replacing an older worker needs one typed answer 'yes'.
function Register-DenwaMatePhoneWorker {
    param(
        [Parameter(Mandatory=$true)]$Receipt,
        [Parameter(Mandatory=$true)][string]$InstallRoot,
        [ValidateSet('Auto', 'On', 'Off')][string]$DeveloperMode = 'Auto',
        [switch]$NoSettings
    )
    $status = Get-DenwaMateWorkerStatus -InstallRoot $InstallRoot
    $manifest = $status.Manifest
    $Receipt.phone_package_name = $status.Wanted.Name
    if ($status.State -eq 'here') {
        Write-Host 'この導入の通話workerは登録済みです。' -ForegroundColor Green
        $Receipt.phone_worker_registered = $true
        return 'registered'
    }
    if ($status.State -eq 'current-elsewhere') {
        Write-Host "今回と同じ版の通話workerが別の場所に登録済みです。そのまま使います: $($status.Package.InstallLocation)" -ForegroundColor Green
        return 'current-elsewhere'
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
    if ($status.State -eq 'foreign') {
        Write-Host '同じ名前で発行元の違う登録、または複数の登録があります。既存の登録は変更しません。' -ForegroundColor Yellow
        return 'elsewhere'
    }
    if ($status.State -eq 'outdated') {
        $old = $status.Package
        $folders = @([string]$old.InstallLocation, $status.Folder) | Where-Object { $_ }
        Write-Host '古い版の通話workerが登録されています。' -ForegroundColor Yellow
        Write-Host "  現在の登録: 版 $($old.Version)  $($old.InstallLocation)"
        $restore = Get-DenwaMateRestoreManifest $old $status.Wanted
        if (!$restore) {
            Write-Host '元の版に戻すための情報(元の場所のマニフェストと実行ファイル)がそろっていないため、入れ替えていません。' -ForegroundColor Yellow
            return 'unrestorable'
        }
        if (!(Test-DenwaMateWorkerStopped $folders)) { return 'running' }
        Write-Host '古い登録を外して、今回の版を登録します。登録に失敗した場合は元の版を登録し直します。'
        Write-Host 'スマホはWindowsの設定(Bluetooth)でペアリングし、Phone Link(スマホ連携)の通話機能はオフにしておいてください。'
        $answer = Read-Host '入れ替える場合は yes と入力してください'
        if ($answer -cne 'yes') {
            Write-Host '通話workerは入れ替えませんでした。'
            return 'declined'
        }
        # Reception may have started while the question was open.
        if (!(Test-DenwaMateWorkerStopped $folders)) { return 'running' }
        $result = Update-DenwaMatePhoneWorker $status $restore
        if ($result -eq 'registered') { $Receipt.phone_worker_registered = $true }
        return $result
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