# Phone worker registration and the standby headset switch, shared by
# Install.ps1 -RegisterPhoneWorker, Enable-PhoneReception.ps1 and Uninstall.ps1.
# Dot-source this file.
$DenwaMateHeadsetRoot = Join-Path $env:ProgramData 'DenwaMate\HeadsetSwitch'

function Set-DenwaMateReceiptValue($Receipt, [string]$Name, $Value) {
    if ($Receipt -is [Collections.IDictionary]) { $Receipt[$Name] = $Value }
    else { $Receipt | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force }
}

# DenwaMate.exe runs these scripts without a console (DENWAMATE_GUI=1) and shows
# the question in its own window; from a terminal it is typed as before.
function Test-DenwaMateGui { return $env:DENWAMATE_GUI -eq '1' }
function Read-DenwaMateAnswer([string]$Prompt) {
    if (!(Test-DenwaMateGui)) { return Read-Host $Prompt }
    [Console]::Out.WriteLine('@@ASK:' + $Prompt)
    [Console]::Out.Flush()
    return ([string][Console]::In.ReadLine()).Trim([char]0xFEFF, ' ')
}

# 'standby', 'call' or 'stopped' from the running DenwaMate on this port, or
# $null when no DenwaMate answers there.
function Get-DenwaMateReceptionState([int]$Port) {
    try {
        $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/tray-status")
        $request.Proxy = $null
        $request.AllowAutoRedirect = $false
        $request.Timeout = 3000
        $response = $request.GetResponse()
        try {
            $reader = New-Object IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
            return [string]($reader.ReadToEnd() | ConvertFrom-Json).state
        } finally { $response.Close() }
    } catch { return $null }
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

# The registered headset is gone and another one is there (paired again): after
# a yes, replace the list of headsets with one administrator approval. The
# registration keeps its owner. Returns 'renewed', 'declined', 'standby' or 'failed'.
function Update-DenwaMateHeadsetSwitch($Receipt, [string]$InstallRoot) {
    Write-Host 'ヘッドホンの登録が古くなっています。上のヘッドホンで登録し直すと、待受中だけハンズフリーを自動でOFFにします。' -ForegroundColor Yellow
    $busy = { 'standby', 'call' -contains (Get-DenwaMateReceptionState $Receipt.port) }
    $wait = '待受中のため、ヘッドホンは登録し直していません。待受を止めてから、もう一度「スマホ受付を有効にする」を実行してください。'
    if (& $busy) { Write-Host $wait -ForegroundColor Yellow; return 'standby' }
    $renew = @('-Renew')
    if (Test-DenwaMateGui) {
        Write-Host '登録し直す場合は、続けて管理者の確認が1回出ます。'
        if ((Read-DenwaMateAnswer '上のヘッドホンで登録し直しますか') -cne 'yes') {
            Write-Host 'ヘッドホンは登録し直しませんでした。元の登録を残しています。'
            return 'declined'
        }
        $renew += '-Confirmed'
    } else {
        Write-Host '管理者の確認が1回出ます。続けて開く画面で内容を確認し、登録し直す場合は y を入力してください。'
    }
    # A standby may have started while the question was open.
    if (& $busy) { Write-Host $wait -ForegroundColor Yellow; return 'standby' }
    $code = Invoke-DenwaMateHeadsetScript $InstallRoot $renew
    if ($code -eq 0) { Write-Host 'ヘッドホンを登録し直しました。' -ForegroundColor Green; return 'renewed' }
    if ($code -eq 3) { Write-Host 'ヘッドホンは登録し直しませんでした。元の登録を残しています。'; return 'declined' }
    Write-Host 'ヘッドホンを登録し直せませんでした。元の登録を残しています。もう一度「スマホ受付を有効にする」を実行できます。' -ForegroundColor Yellow
    return 'failed'
}

# Registers the standby headset switch with one administrator approval. An
# existing registration is reused, or renewed when its headset is gone. Returns
# 'disabled', 'reused', 'partial', 'no-headset', 'installed', 'declined',
# 'failed', 'renewed' or 'standby'.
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
        $code = Invoke-DenwaMateHeadsetScript $InstallRoot @('-DetectOutdated')
        if ($code -eq 0) { return Update-DenwaMateHeadsetSwitch $Receipt $InstallRoot }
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
    $register = @('-Owner', $Receipt.install_id)
    if (Test-DenwaMateGui) {
        Write-Host '登録する場合は、続けて管理者の確認が1回出ます。'
        if ((Read-DenwaMateAnswer '上のヘッドセット切替を登録しますか') -cne 'yes') {
            Write-Host 'ヘッドセット切替は登録しませんでした。'
            return 'declined'
        }
        $register += '-Confirmed'
    } else {
        Write-Host '管理者の確認が1回出ます。続けて開く画面で内容を確認し、登録する場合は y を入力してください。'
    }
    $code = Invoke-DenwaMateHeadsetScript $InstallRoot $register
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
    $remove = @('-Uninstall', '-Owner', $Receipt.install_id)
    if (Test-DenwaMateGui) { $remove += '-Confirmed' }
    return (Invoke-DenwaMateHeadsetScript $InstallRoot $remove) -eq 0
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

# The phone worker is registered from a folder outside every installation, one
# folder per version and content. An update removes the installation folder;
# with the same worker it finds the same folder still registered and keeps it.
# Installations before v0.2.10 registered their own windows-phone folder.
function Get-DenwaMateWorkerStoreRoot { return (Join-Path $env:LOCALAPPDATA 'DenwaMate\PhoneWorker') }

# The start check offers a first registration until the person answers it. The
# answer is kept for this user outside the installation, so an update does not
# ask again: 'declined', or 'developer-mode-off' (asked again once it is on).
function Get-DenwaMateOfferPath { return (Join-Path $env:LOCALAPPDATA 'DenwaMate\phone-worker-offer.json') }
function Read-DenwaMateOffer {
    $path = Get-DenwaMateOfferPath
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
    try { return [string](Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json).answer }
    catch { return $null }
}
function Save-DenwaMateOffer([string]$Answer) {
    $path = Get-DenwaMateOfferPath
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path)
    $text = [pscustomobject]@{ answer = $Answer; at = (Get-Date).ToString('o') } | ConvertTo-Json
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}
function Clear-DenwaMateOffer {
    $path = Get-DenwaMateOfferPath
    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }
}

function Test-DenwaMateInWorkerStore([string]$Location) {
    if (!$Location) { return $false }
    return Test-DenwaMateSamePath (Split-Path -Parent ([IO.Path]::GetFullPath($Location).TrimEnd('\'))) (Get-DenwaMateWorkerStoreRoot)
}

# <store>\<version>-<first 12 hex digits of the worker files' SHA-256>.
function Get-DenwaMateWorkerFolder([string]$InstallRoot) {
    $source = Join-Path $InstallRoot 'windows-phone'
    $version = (Read-DenwaMateWorkerManifest (Join-Path $source 'AppxManifest.xml')).Version
    $text = -join ($DenwaMateWorkerFiles | ForEach-Object { $_ + '=' + (Get-DenwaMateFileHash (Join-Path $source $_)) + "`n" })
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text)) | ForEach-Object { $_.ToString('x2') }) }
    finally { $sha.Dispose() }
    return Join-Path (Get-DenwaMateWorkerStoreRoot) ($version + '-' + $digest.Substring(0, 12))
}

function Test-DenwaMateSameWorkerFiles([string]$Left, [string]$Right) {
    foreach ($file in $DenwaMateWorkerFiles) {
        $a = Join-Path $Left $file
        $b = Join-Path $Right $file
        if (!(Test-Path -LiteralPath $a -PathType Leaf) -or !(Test-Path -LiteralPath $b -PathType Leaf) -or
                (Get-DenwaMateFileHash $a) -ne (Get-DenwaMateFileHash $b)) { return $false }
    }
    return $true
}

# Puts this installation's verified worker files into the registration folder
# before it is registered. A copy already there is used when it is the same.
function Install-DenwaMateWorkerFolder($Status) {
    $target = $Status.Folder
    if (Test-Path -LiteralPath $target) {
        if (Test-DenwaMateSameWorkerFiles $Status.Source $target) { return }
        if (@(Get-AppxPackage -Name $Status.Wanted.Name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $target }).Count) {
            throw "登録中の通話workerのフォルダの中身が配布物と違います: $target"
        }
        Remove-Item -LiteralPath $target -Recurse -Force
    }
    $partial = "$target.part-" + [guid]::NewGuid().ToString('N')
    try {
        foreach ($file in $DenwaMateWorkerFiles) {
            $to = Join-Path $partial $file
            $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to)
            Copy-Item -LiteralPath (Join-Path $Status.Source $file) -Destination $to
        }
        Rename-Item -LiteralPath $partial -NewName (Split-Path -Leaf $target)
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Recurse -Force }
    }
}

# Removes a registration folder of the store that nothing is registered from
# any more. Anything else is left as it is.
function Remove-DenwaMateUnusedWorkerFolder([string]$Location, [string]$Name) {
    try {
        if (!(Test-DenwaMateInWorkerStore $Location) -or !(Test-Path -LiteralPath $Location)) { return }
        if (@(Get-AppxPackage -Name $Name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $Location }).Count) { return }
        Remove-Item -LiteralPath $Location -Recurse -Force
    } catch { Write-Host "使わなくなった通話workerのフォルダを削除できませんでした: $Location" -ForegroundColor Yellow }
}

# The other DenwaMate installation a registered worker folder belongs to, or $null.
function Get-DenwaMateOwnerInstall([string]$Location) {
    try {
        if (!$Location -or (Split-Path -Leaf $Location) -ne 'windows-phone') { return $null }
        $root = Split-Path -Parent $Location
        $path = Join-Path $root 'install.json'
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
        if (([IO.File]::ReadAllText($path) | ConvertFrom-Json).product -ne 'DenwaMate') { return $null }
        return $root
    } catch { return $null }
}

# Compares the registered phone worker with this installation's registration
# folder; the files are the windows-phone folder of the installation (verified
# against the pinned release when it was installed). Read only.
# State: 'absent', 'here' (this folder), 'current-elsewhere' (same version and
# files), 'outdated' (older version), 'newer' (newer version), 'different'
# (same version, other files) or 'foreign'.
function Get-DenwaMateWorkerStatus {
    param([Parameter(Mandatory=$true)][string]$InstallRoot)
    $source = Join-Path $InstallRoot 'windows-phone'
    $wanted = Read-DenwaMateWorkerManifest (Join-Path $source 'AppxManifest.xml')
    $folder = Get-DenwaMateWorkerFolder $InstallRoot
    $manifest = Join-Path $folder 'AppxManifest.xml'
    $existing = @(Get-AppxPackage -Name $wanted.Name)
    $status = [pscustomobject]@{ State = 'absent'; Folder = $folder; Source = $source; Manifest = $manifest; Wanted = $wanted
        Package = $null; OtherInstall = $null }
    if (!$existing.Count) { return $status }
    $status.Package = $existing[0]
    if ($existing.Count -ne 1 -or $existing[0].Publisher -cne $wanted.Publisher) {
        $status.State = 'foreign'
        return $status
    }
    $location = [string]$existing[0].InstallLocation
    $here = Test-DenwaMateSamePath $location $folder
    if (!$here) { $status.OtherInstall = Get-DenwaMateOwnerInstall $location }
    $registered = $null
    $current = $null
    if (![version]::TryParse([string]$existing[0].Version, [ref]$registered) -or
            ![version]::TryParse([string]$wanted.Version, [ref]$current)) {
        $status.State = 'different'
        return $status
    }
    if ($registered -lt $current) { $status.State = 'outdated'; return $status }
    if ($registered -gt $current) { $status.State = 'newer'; return $status }
    if ($here) { $status.State = 'here'; return $status }
    if (!$location -or !(Test-DenwaMateSameWorkerFiles $location $source)) {
        $status.State = 'different'
        return $status
    }
    $status.State = 'current-elsewhere'
    return $status
}

# Where the registration is, in words a person can act on.
function Write-DenwaMateRegistration($Status) {
    $old = $Status.Package
    Write-Host "  現在の登録: 版 $($old.Version)  $($old.InstallLocation)"
    Write-Host "  今回の版:   版 $($Status.Wanted.Version)  $($Status.Folder)"
    if ($Status.OtherInstall) {
        Write-Host "  この登録は、別の導入先のDenwaMateのものです: $($Status.OtherInstall)" -ForegroundColor Yellow
    } elseif (!(Test-DenwaMateSamePath $old.InstallLocation $Status.Folder) -and !(Test-DenwaMateInWorkerStore $old.InstallLocation)) {
        Write-Host '  この登録は、この導入先とは別の場所のものです。' -ForegroundColor Yellow
    }
}

# Whether the old registration's files are there to register it again.
function Test-DenwaMateWorkerFiles([string]$Location) {
    if (!$Location) { return $false }
    foreach ($file in $DenwaMateWorkerFiles) {
        if (!(Test-Path -LiteralPath (Join-Path $Location $file) -PathType Leaf)) { return $false }
    }
    return $true
}

# The manifest that can register the old worker again, or $null when what is
# needed to restore it is not there.
function Get-DenwaMateRestoreManifest($Package, $Wanted) {
    try {
        if (!$Package.IsDevelopmentMode -or !(Test-DenwaMateWorkerFiles $Package.InstallLocation)) { return $null }
        $path = Join-Path $Package.InstallLocation 'AppxManifest.xml'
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
            # Also a relative path or another command line that runs the reception.
            if (@($lines | Where-Object { $_ -match '(^|[\s/])(windows_launcher|poc_server|incoming_trial)\.py(\s|$)' }).Count) {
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
    Write-Host '通話を終えてから、タスクトレイのDenwaMateで「終了」を選ぶか「DenwaMateを停止」で止め、もう一度実行してください。'
    return $false
}

# Removes the old registration and registers this version; on failure registers
# the old manifest again. -PreserveApplicationData keeps the worker's records.
# Returns 'registered', 'not-removed', 'restored' or 'restore-failed'.
function Update-DenwaMatePhoneWorker($Status, [string]$RestoreManifest) {
    $old = $Status.Package
    $name = $Status.Wanted.Name
    try { Install-DenwaMateWorkerFolder $Status } catch {
        Write-Host "今回の版の通話workerのファイルを用意できませんでした: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host '元の通話workerの登録はそのままです。'
        return 'not-removed'
    }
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
        Remove-DenwaMateUnusedWorkerFolder $old.InstallLocation $name
        return 'registered'
    } catch {
        Write-Host "今回の版を登録できませんでした: $($_.Exception.Message)" -ForegroundColor Red
    }
    try {
        if (!$RestoreManifest) { throw '元の版のファイルがそろっていないため、登録し直せません' }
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

# What the next start needs to guide the person after a replacement that left no
# phone worker registered; cleared once a registration exists again.
function Set-DenwaMateRecovery($Receipt, $Old, [string]$Reason = 'replace') {
    $manifest = $null
    if ($Old -and $Old.InstallLocation) { $manifest = Join-Path $Old.InstallLocation 'AppxManifest.xml' }
    Set-DenwaMateReceiptValue $Receipt 'phone_worker_recovery' ([pscustomobject]@{
        old_location = [string]$Old.InstallLocation; old_manifest = $manifest; at = (Get-Date).ToString('o'); reason = $Reason })
    $Receipt.phone_worker_registered = $false
}

# Registers this version when a failed replacement left none. Returns
# 'registered', 'declined', 'restored' or 'restore-failed'.
function Repair-DenwaMatePhoneWorker($Receipt, $Status) {
    $old = $Receipt.phone_worker_recovery
    if ($old.reason -eq 'update') {
        Write-Host '更新のときに、前の版の通話workerの登録が外れました(v0.2.9以前は導入先の中に登録していたため)。' -ForegroundColor Yellow
        Write-Host '今回の版からは、更新で消えない場所に登録します。'
    } else {
        Write-Host '前回の入れ替えで、スマホ受付の通話workerが登録されていないままになっています。' -ForegroundColor Yellow
    }
    if ($old.old_location) { Write-Host "  前の登録の場所: $($old.old_location)" }
    if ((Read-DenwaMateAnswer '今回の版を登録し直す場合は yes と入力してください') -cne 'yes') {
        Write-Host '登録していません。次の起動でもう一度案内します。'
        return 'declined'
    }
    try {
        Install-DenwaMateWorkerFolder $Status
        Add-AppxPackage -Register $Status.Manifest -ErrorAction Stop
        if (!@(Get-AppxPackage -Name $Status.Wanted.Name | Where-Object { Test-DenwaMateSamePath $_.InstallLocation $Status.Folder }).Count) {
            throw '登録後に今回の版を確認できません'
        }
        $Receipt.phone_worker_registered = $true
        Set-DenwaMateReceiptValue $Receipt 'phone_worker_recovery' $null
        Write-Host '通話workerを登録し直しました。' -ForegroundColor Green
        return 'registered'
    } catch { Write-Host "今回の版を登録できませんでした: $($_.Exception.Message)" -ForegroundColor Red }
    try {
        if (!$old.old_manifest -or !(Test-DenwaMateWorkerFiles $old.old_location)) { throw '前の版のファイルがそろっていません' }
        Add-AppxPackage -Register $old.old_manifest -ErrorAction Stop
        Set-DenwaMateReceiptValue $Receipt 'phone_worker_recovery' $null
        Write-Host "前の版の通話workerを登録し直しました: $($old.old_location)" -ForegroundColor Yellow
        return 'restored'
    } catch {
        Write-Host "前の版も登録し直せませんでした: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host '開発者モードがオンかを確かめて、もう一度「スマホ受付を有効にする」を実行してください。'
        return 'restore-failed'
    }
}

# Returns 'registered', 'current-elsewhere', 'declined', 'developer-mode-off',
# 'elsewhere', 'newer', 'running', 'unrestorable', 'not-removed', 'restored' or
# 'restore-failed', and records the package in the install receipt. Registering
# or replacing a worker needs one typed answer 'yes'. -AllowUnrestorable also
# offers to replace a registration whose old files are gone (the entry a person
# opens, never the check before a start).
function Register-DenwaMatePhoneWorker {
    param(
        [Parameter(Mandatory=$true)]$Receipt,
        [Parameter(Mandatory=$true)][string]$InstallRoot,
        [ValidateSet('Auto', 'On', 'Off')][string]$DeveloperMode = 'Auto',
        [switch]$NoSettings,
        [switch]$AllowUnrestorable
    )
    $status = Get-DenwaMateWorkerStatus -InstallRoot $InstallRoot
    $manifest = $status.Manifest
    $Receipt.phone_package_name = $status.Wanted.Name
    if ($status.State -ne 'absent') { Set-DenwaMateReceiptValue $Receipt 'phone_worker_recovery' $null }
    if ($status.State -eq 'here') {
        Write-Host 'この導入の通話workerは登録済みです。' -ForegroundColor Green
        $Receipt.phone_worker_registered = $true
        return 'registered'
    }
    if ($status.State -eq 'current-elsewhere') {
        Write-Host "今回と同じ版の通話workerが別の場所に登録済みです。そのまま使います: $($status.Package.InstallLocation)" -ForegroundColor Green
        if ($status.OtherInstall) { Write-Host "  別の導入先のDenwaMateの登録です: $($status.OtherInstall)" }
        return 'current-elsewhere'
    }
    if ($status.State -eq 'newer') {
        Write-Host '今回より新しい版の通話workerが登録されています。古い版には入れ替えません。' -ForegroundColor Yellow
        Write-DenwaMateRegistration $status
        return 'newer'
    }
    if (!(Test-DenwaMateDeveloperMode $DeveloperMode)) {
        Write-Host '開発者モードがオフのため、通話workerは登録していません。' -ForegroundColor Yellow
        Write-Host '次の順に開発者モードをオンにしてから、もう一度「スマホ受付を有効にする」を選んでください(受付画面の準備(3/5)、またはタスクトレイのDenwaMateのメニューにあります)。'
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
    if ($status.State -eq 'outdated' -or $status.State -eq 'different') {
        $old = $status.Package
        $folders = @([string]$old.InstallLocation, $status.Folder) | Where-Object { $_ }
        if ($status.State -eq 'outdated') { Write-Host '古い版の通話workerが登録されています。' -ForegroundColor Yellow }
        else { Write-Host '同じ版番号で中身が違う通話workerが登録されています。' -ForegroundColor Yellow }
        Write-DenwaMateRegistration $status
        $restore = Get-DenwaMateRestoreManifest $old $status.Wanted
        if (!$restore) {
            # Files that are gone cannot be registered again by anyone.
            $broken = $old.IsDevelopmentMode -and !(Test-DenwaMateWorkerFiles $old.InstallLocation)
            if (!$AllowUnrestorable -or !$broken) {
                Write-Host '元の版に戻すための情報(元の場所のマニフェストと実行ファイル)がそろっていないため、入れ替えていません。' -ForegroundColor Yellow
                if ($broken) { Write-Host '入れ替えるには、スタートメニューの「スマホ受付を有効にする」を開いてください。' }
                return 'unrestorable'
            }
            Write-Host '元の版のファイルがそろっていないため、元の版には戻せません。今回の版の登録に失敗した場合は、通話workerが未登録になります。' -ForegroundColor Yellow
        }
        if (!(Test-DenwaMateWorkerStopped $folders)) { return 'running' }
        if ($restore) { Write-Host '古い登録を外して、今回の版を登録します。登録に失敗した場合は元の版を登録し直します。' }
        Write-Host 'スマホはWindowsの設定(Bluetooth)でペアリングし、Phone Link(スマホ連携)の通話機能はオフにしておいてください。'
        $answer = Read-DenwaMateAnswer '入れ替える場合は yes と入力してください'
        if ($answer -cne 'yes') {
            Write-Host '通話workerは入れ替えませんでした。'
            return 'declined'
        }
        # Reception may have started while the question was open.
        if (!(Test-DenwaMateWorkerStopped $folders)) { return 'running' }
        $result = Update-DenwaMatePhoneWorker $status $restore
        if ($result -eq 'registered') {
            $Receipt.phone_worker_registered = $true
            Set-DenwaMateReceiptValue $Receipt 'phone_worker_replaced_from' $status.OtherInstall
            Set-DenwaMateReceiptValue $Receipt 'phone_worker_replaced_manifest' $restore
        }
        if ($result -eq 'restore-failed') { Set-DenwaMateRecovery $Receipt $old }
        return $result
    }
    if ($Receipt.phone_worker_recovery) { return Repair-DenwaMatePhoneWorker $Receipt $status }
    Write-Host '通話worker(スマホ受付用)をこのユーザーに登録します。開発者モードが必要です。'
    Write-Host 'スマホはWindowsの設定(Bluetooth)でペアリングし、Phone Link(スマホ連携)の通話機能はオフにしておいてください。'
    $answer = Read-DenwaMateAnswer '登録する場合は yes と入力してください'
    if ($answer -cne 'yes') {
        Write-Host '通話workerは登録しませんでした。'
        return 'declined'
    }
    Install-DenwaMateWorkerFolder $status
    Add-AppxPackage -Register $manifest
    $Receipt.phone_worker_registered = $true
    return 'registered'
}
