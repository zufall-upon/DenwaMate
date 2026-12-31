# One-time registration (and removal) of the headset hands-free switch used
# during DenwaMate phone standby. Asks for administrator approval once.
#
#   Register: powershell -NoProfile -ExecutionPolicy Bypass -File install_headset_switch.ps1
#   Remove:   powershell -NoProfile -ExecutionPolicy Bypass -File install_headset_switch.ps1 -Uninstall
#   List the headsets only (no approval, no change): ... -Detect
#   Renew the registered headsets: ... -Renew
#   Is a renewal needed (no approval, no change; exit 0 = yes, 2 = no): ... -DetectOutdated
#
# A headset paired again (or on another Bluetooth adapter) is a new device to
# Windows, so the registered one is gone and the switch misses it. -Renew
# replaces the list of headsets and the switch script: the tasks and the owner
# stay, a headset this switch disabled is re-enabled first, and a failure keeps
# the old files.
#
# -Owner <install id> is used by the Windows installer: registration then never
# overwrites an existing one (exit 4), and removal only removes its own.
# -Confirmed is used when the caller already asked: the approval is the only
# prompt and the elevated part runs without a console window.
#
# Registration records the headset Hands-Free AG devices present now (paired
# headsets such as Bose). The phone's Hands-Free HF device is excluded by
# design. Removal first re-enables any headset this switch disabled.
param([switch]$Uninstall, [string]$User, [switch]$Elevated, [switch]$Detect, [switch]$DetectOutdated, [switch]$Renew,
    [ValidatePattern('^[0-9a-f]{32}$|^$')][string]$Owner, [switch]$Confirmed, [string]$ResultFile)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:ProgramData 'DenwaMate\HeadsetSwitch'
$taskPath = '\DenwaMate\'
$tasks = @{ Off = 'HeadsetSwitch Off'; On = 'HeadsetSwitch On' }
$ownerPath = Join-Path $root 'owner.txt'

# Headset (remote Hands-Free, UUID 0x111E) with the Windows AG driver only.
function Find-Headsets([switch]$PresentOnly) {
    foreach ($d in Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'BTHENUM\{0000111E-*' }) {
        if ($PresentOnly -and !$d.Present) { continue }
        $inf = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Device_DriverInfPath' -ErrorAction SilentlyContinue).Data
        if ($inf -eq 'microsoft_bluetooth_hfp_ag.inf') { [ordered]@{ id = $d.InstanceId; name = $d.FriendlyName } }
    }
}
function Test-Registration {
    if (Test-Path -LiteralPath (Join-Path $root 'targets.json')) { return $true }
    foreach ($name in $tasks.Values) {
        if (Get-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue) { return $true }
    }
    return $false
}

# Windows still has the device; one that is only not connected counts as known.
function Test-DeviceKnown([string]$id) { return Test-Path -LiteralPath ('HKLM:\SYSTEM\CurrentControlSet\Enum\' + $id) }
function Read-Targets {
    # Windows PowerShell 5.1 passes a JSON array through a pipeline as one object.
    $list = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $root 'targets.json') | ConvertFrom-Json
    return @($list)
}
# A registered headset is gone and another one, not registered, is there now.
function Test-Outdated {
    $ids = @(Read-Targets | ForEach-Object { [string]$_.id })
    if (!@($ids | Where-Object { !(Test-DeviceKnown $_) }).Count) { return $false }
    return @(Find-Headsets -PresentOnly | Where-Object { $ids -notcontains $_.id }).Count -gt 0
}
function Restore-Headsets {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'switch.ps1') -Action On | Out-Null
    return $LASTEXITCODE
}
# Administrator only. Returns an exit code and a message; every path but the
# last one leaves the old registration in place.
function Update-Registration($Found) {
    $files = @((Join-Path $root 'switch.ps1'), (Join-Path $root 'targets.json'))
    if (Restore-Headsets) { return 1, 'ヘッドセットのハンズフリーを元に戻せなかったため、登録は変えていません。デバイスマネージャーで状態を確認してください。' }
    $mutex = New-Object System.Threading.Mutex($false, 'Global\DenwaMateHeadsetSwitch')
    if (!$mutex.WaitOne(60000)) { return 1, 'ヘッドセット切替が動作中のため、登録は変えていません。' }
    try {
        $statePath = Join-Path $root 'state.json'
        if ((Test-Path -LiteralPath $statePath) -and
            @((Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json).disabled | Where-Object { $_ }).Count) {
            return 1, 'ヘッドセット切替が動作中のため、登録は変えていません。'
        }
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'headset_switch.ps1') -Destination "$($files[0]).new" -Force
        [IO.File]::WriteAllText("$($files[1]).new", (ConvertTo-Json -InputObject @($Found) -Depth 3), (New-Object System.Text.UTF8Encoding($false)))
        $replaced = @()
        try {
            foreach ($file in $files) { [IO.File]::Replace("$file.new", $file, "$file.old"); $replaced += $file }
            if (@(Read-Targets | Where-Object { !(Test-DeviceKnown ([string]$_.id)) }).Count) { throw 'the new list was not confirmed' }
        } catch {
            foreach ($file in $replaced) { Copy-Item -LiteralPath "$file.old" -Destination $file -Force }
            throw
        }
    } catch {
        return 1, ('ヘッドホンを登録し直せませんでした。元の登録を残しています: ' + $_.Exception.Message)
    } finally {
        foreach ($file in $files) { Remove-Item -LiteralPath "$file.old", "$file.new" -Force -ErrorAction SilentlyContinue }
        $mutex.ReleaseMutex()
        $mutex.Dispose()
    }
    return 0, 'ヘッドホンを登録し直しました。DenwaMateの待受中だけ、上のヘッドセットのハンズフリーを自動でOFFにします。'
}

if ($DetectOutdated) {
    if (!(Test-Outdated)) { exit 2 }
    foreach ($f in @(Find-Headsets)) { Write-Host ('  - ' + $f.name) }
    exit 0
}
if ($Detect) {
    $headsets = @(Find-Headsets)
    foreach ($f in $headsets) { Write-Host ('  - ' + $f.name) }
    if ($headsets.Count -eq 0) { exit 2 }
    exit 0
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    # Stage both scripts locally; an elevated process may not read the WSL share.
    $stage = Join-Path $env:TEMP ('DenwaMateHeadsetSwitch-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage | Out-Null
    Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $stage 'install_headset_switch.ps1')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'headset_switch.ps1') -Destination (Join-Path $stage 'headset_switch.ps1')
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $stage 'install_headset_switch.ps1')`"",
        '-Elevated', '-User', "`"$env:USERDOMAIN\$env:USERNAME`"")
    if ($Uninstall) { $arguments += '-Uninstall' }
    if ($Renew) { $arguments += '-Renew' }
    if ($Owner) { $arguments += @('-Owner', $Owner) }
    $window = 'Normal'
    $result = Join-Path $stage 'result.txt'
    if ($Confirmed) {
        $window = 'Hidden'
        $arguments = @('-WindowStyle', 'Hidden') + $arguments + @('-Confirmed', '-ResultFile', "`"$result`"")
    }
    try {
        $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle $window -ArgumentList $arguments -Wait -PassThru
        if ($Confirmed -and (Test-Path -LiteralPath $result)) { Write-Host ([IO.File]::ReadAllText($result, [Text.Encoding]::UTF8)) }
        exit $p.ExitCode
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Finish([int]$code, [string]$message) {
    Write-Host $message
    if ($ResultFile) { [IO.File]::WriteAllText($ResultFile, $message, (New-Object System.Text.UTF8Encoding($false))) }
    if ($Elevated -and !$Confirmed) { Read-Host 'Enterキーで閉じます' | Out-Null }
    exit $code
}

$created = $false
try {
    if ($Uninstall) {
        if ($Owner -and (!(Test-Path -LiteralPath $ownerPath) -or
                ([IO.File]::ReadAllText($ownerPath)).Trim() -ne $Owner)) {
            Finish 4 'この導入が登録したものではないため、ヘッドセット切替の登録は残します。'
        }
        $switch = Join-Path $root 'switch.ps1'
        if (Test-Path -LiteralPath $switch) {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $switch -Action On
            if ($LASTEXITCODE) { Finish 1 'ヘッドセットのハンズフリーを元に戻せませんでした。登録は残しています。デバイスマネージャーで状態を確認してください。' }
        }
        foreach ($name in $tasks.Values) {
            Unregister-ScheduledTask -TaskPath $taskPath -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        }
        foreach ($name in $tasks.Values) {
            if (Get-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue) {
                Finish 1 ('タスク ' + $taskPath + $name + ' を削除できませんでした。登録は残しています。')
            }
        }
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
        Finish 0 '登録を削除しました。ヘッドセットのハンズフリーは元の状態です。'
    }

    if ($Renew) {
        foreach ($file in 'targets.json', 'switch.ps1') {
            if (!(Test-Path -LiteralPath (Join-Path $root $file))) { Finish 1 'ヘッドセット切替が登録されていないため、登録し直せません。' }
        }
        foreach ($name in $tasks.Values) {
            if (!(Get-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue)) {
                Finish 1 'ヘッドセット切替の登録が一部だけ残っているため、変更していません。'
            }
        }
        if (!(Test-Outdated)) { Finish 4 'ヘッドホンの登録は今の機器と合っているため、変更していません。' }
        $found = @(Find-Headsets)
        Write-Host '待受中にハンズフリーをOFFにするヘッドセット:'
        foreach ($f in $found) { Write-Host ('  - ' + $f.name) }
        Write-Host '（スマホのハンズフリーは対象外です）'
        if (!$Confirmed -and (Read-Host 'この内容で登録し直しますか？ (y/N)') -notmatch '^[yY]$') { Finish 3 '登録し直しを中止しました。元の登録を残しています。' }
        $code, $text = Update-Registration $found
        Finish $code $text
    }

    if (!$User) { $User = "$env:USERDOMAIN\$env:USERNAME" }
    if ($Owner -and (Test-Registration)) { Finish 4 'ヘッドセット切替は登録済みです。既存の登録は変更しません。' }
    $found = @(Find-Headsets)
    if ($found.Count -eq 0) { Finish 2 'ヘッドセットのハンズフリーが見つかりませんでした。ヘッドセットをペアリングしてから、もう一度実行してください。' }
    Write-Host '待受中にハンズフリーをOFFにするヘッドセット:'
    foreach ($f in $found) { Write-Host ('  - ' + $f.name) }
    Write-Host '（スマホのハンズフリーは対象外です）'
    if (!$Confirmed -and (Read-Host 'この内容で登録しますか？ (y/N)') -notmatch '^[yY]$') { Finish 3 '登録を中止しました。' }

    $created = [bool]$Owner
    $rootExisted = Test-Path -LiteralPath $root
    New-Item -ItemType Directory -Path $root -Force | Out-Null
    # Administrators and SYSTEM may change the files; users may only read them.
    & icacls.exe $root /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE) { throw 'folder permission failed' }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'headset_switch.ps1') -Destination (Join-Path $root 'switch.ps1') -Force
    [IO.File]::WriteAllText((Join-Path $root 'targets.json'), (ConvertTo-Json -InputObject @($found) -Depth 3),
        (New-Object System.Text.UTF8Encoding($false)))
    if ($Owner) { [IO.File]::WriteAllText($ownerPath, $Owner) }
    # A registration made by hand belongs to no installation.
    elseif (Test-Path -LiteralPath $ownerPath) { Remove-Item -LiteralPath $ownerPath -Force }

    $taskPrincipal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances Queue
    foreach ($entry in $tasks.GetEnumerator()) {
        $argument = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $root 'switch.ps1')`" -Action $($entry.Key)"
        $taskAction = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argument
        Register-ScheduledTask -TaskPath $taskPath -TaskName $entry.Value -Action $taskAction -Principal $taskPrincipal `
            -Settings $settings -Force | Out-Null
    }
    Finish 0 '登録しました。DenwaMateの待受中だけ、上のヘッドセットのハンズフリーを自動でOFFにします。'
} catch {
    $message = $_.Exception.Message
    # Only what this run created from nothing is taken back.
    if ($created) {
        foreach ($name in $tasks.Values) {
            Unregister-ScheduledTask -TaskPath $taskPath -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        }
        # A folder that was already there can hold the switch state: keep it.
        if (!$rootExisted) { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
        else {
            foreach ($file in 'targets.json', 'switch.ps1', 'owner.txt') {
                Remove-Item -LiteralPath (Join-Path $root $file) -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Finish 1 ('登録または削除に失敗しました: ' + $message)
}