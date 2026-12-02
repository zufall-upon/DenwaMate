# One-time registration (and removal) of the headset hands-free switch used
# during DenwaMate phone standby. Asks for administrator approval once.
#
#   Register: powershell -NoProfile -ExecutionPolicy Bypass -File install_headset_switch.ps1
#   Remove:   powershell -NoProfile -ExecutionPolicy Bypass -File install_headset_switch.ps1 -Uninstall
#
# Registration records the headset Hands-Free AG devices present now (paired
# headsets such as Bose). The phone's Hands-Free HF device is excluded by
# design. Removal first re-enables any headset this switch disabled.
param([switch]$Uninstall, [string]$User, [switch]$Elevated)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:ProgramData 'DenwaMate\HeadsetSwitch'
$taskPath = '\DenwaMate\'
$tasks = @{ Off = 'HeadsetSwitch Off'; On = 'HeadsetSwitch On' }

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
    try {
        $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments -Wait -PassThru
        exit $p.ExitCode
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Finish([int]$code, [string]$message) {
    Write-Host $message
    if ($Elevated) { Read-Host 'Enterキーで閉じます' | Out-Null }
    exit $code
}

try {
    if ($Uninstall) {
        $switch = Join-Path $root 'switch.ps1'
        if (Test-Path -LiteralPath $switch) {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $switch -Action On
            if ($LASTEXITCODE) { Finish 1 'ヘッドセットのハンズフリーを元に戻せませんでした。登録は残しています。デバイスマネージャーで状態を確認してください。' }
        }
        foreach ($name in $tasks.Values) {
            Unregister-ScheduledTask -TaskPath $taskPath -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
        Finish 0 '登録を削除しました。ヘッドセットのハンズフリーは元の状態です。'
    }

    if (!$User) { $User = "$env:USERDOMAIN\$env:USERNAME" }
    # Headset (remote Hands-Free, UUID 0x111E) with the Windows AG driver only.
    $found = @()
    foreach ($d in Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'BTHENUM\{0000111E-*' }) {
        $inf = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Device_DriverInfPath' -ErrorAction SilentlyContinue).Data
        if ($inf -eq 'microsoft_bluetooth_hfp_ag.inf') {
            $found += [ordered]@{ id = $d.InstanceId; name = $d.FriendlyName }
        }
    }
    if ($found.Count -eq 0) { Finish 2 'ヘッドセットのハンズフリーが見つかりませんでした。ヘッドセットをペアリングしてから、もう一度実行してください。' }
    Write-Host '待受中にハンズフリーをOFFにするヘッドセット:'
    foreach ($f in $found) { Write-Host ('  - ' + $f.name) }
    Write-Host '（スマホのハンズフリーは対象外です）'
    if ((Read-Host 'この内容で登録しますか？ (y/N)') -notmatch '^[yY]$') { Finish 3 '登録を中止しました。' }

    New-Item -ItemType Directory -Path $root -Force | Out-Null
    # Administrators and SYSTEM may change the files; users may only read them.
    & icacls.exe $root /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE) { throw 'folder permission failed' }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'headset_switch.ps1') -Destination (Join-Path $root 'switch.ps1') -Force
    [IO.File]::WriteAllText((Join-Path $root 'targets.json'), (ConvertTo-Json -InputObject @($found) -Depth 3),
        (New-Object System.Text.UTF8Encoding($false)))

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
    Finish 1 ('登録または削除に失敗しました: ' + $_.Exception.Message)
}