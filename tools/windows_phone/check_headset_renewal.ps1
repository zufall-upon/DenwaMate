# Desk check of renewing an outdated headset registration
# (install_headset_switch.ps1 -Renew, headset_switch.ps1 and the question in
# PhoneWorker.ps1). The scripts run as copies: devices, scheduled tasks, the
# device registry and the ProgramData folder are synthetic. No device, task or
# registration of this PC is read for changes or changed. Windows PowerShell 5.1.
# -SourceDirectory checks another copy of the two headset scripts.
param([string]$SourceDirectory = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
$work = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-headset-check-' + [guid]::NewGuid().ToString('N'))
$programData = $env:ProgramData
$localAppData = $env:LOCALAPPDATA
$gui = $env:DENWAMATE_GUI
$script:failures = 0
function Ok([bool]$condition, [string]$name) {
    if ($condition) { Write-Output "ok    $name" } else { Write-Output "FAIL  $name"; $script:failures++ }
}
$utf8 = New-Object Text.UTF8Encoding $false
$bom = New-Object Text.UTF8Encoding $true
$ag = 'BTHENUM\{0000111E-0000-1000-8000-00805F9B34FB}_X\'
$old = $ag + '1&OLD'; $new = $ag + '1&NEW'; $second = $ag + '1&SECOND'
$phone = 'BTHENUM\{0000111F-0000-1000-8000-00805F9B34FB}_X\1&PHONE'
$Fake = @{}

# Functions come before the real commands, also inside the copied scripts.
function Get-PnpDevice { [CmdletBinding()] param([string]$InstanceId)
    $Fake.devices | Where-Object { !$InstanceId -or $_.InstanceId -eq $InstanceId }
}
function Get-PnpDeviceProperty { [CmdletBinding()] param([string]$InstanceId, [string]$KeyName)
    $device = $Fake.devices | Where-Object { $_.InstanceId -eq $InstanceId }
    if (!$device) { return }
    [pscustomobject]@{ Data = $(if ($KeyName -like '*ProblemCode') { if ($Fake.disabled -contains $InstanceId) { 22 } else { 0 } } else { $device.Inf }) }
}
function pnputil.exe {
    $id = $args[1]
    $Fake.log += "$($args[0]) $id"
    if ($args[0] -eq '/disable-device') { $Fake.disabled = @($Fake.disabled) + $id }
    elseif (!$Fake.enableFails) { $Fake.disabled = @($Fake.disabled | Where-Object { $_ -ne $id }) }
}
function Get-ScheduledTask { [CmdletBinding()] param([string]$TaskPath, [string]$TaskName) if ($Fake.tasks -contains $TaskName) { [pscustomobject]@{ TaskName = $TaskName } } }
function Register-ScheduledTask { throw 'synthetic: no task may be registered' }
function Unregister-ScheduledTask { throw 'synthetic: no task may be removed' }
function Start-Process { throw 'synthetic: nothing may be started' }
function Read-Host { throw 'synthetic: nobody answers here' }
# The registered switch script, run in this process instead of a new one.
function powershell.exe {
    $Fake.log += 'switch ' + $args[-1]
    $global:LASTEXITCODE = 0
    & $args[$args.IndexOf('-File') + 1] -Action $args[-1]
}
foreach ($name in 'Get-PnpDevice', 'Get-PnpDeviceProperty', 'pnputil.exe', 'Get-ScheduledTask', 'Register-ScheduledTask', 'Start-Process', 'powershell.exe') {
    if ((Get-Command $name).CommandType -ne 'Function') { throw "$name is not replaced; refusing to run" }
}
function Replace-Once([string]$text, [string]$from, [string]$to) {
    if ($text.Split([string[]]@($from), 'None').Count -ne 2) { throw "the script no longer has exactly one: $from" }
    return $text.Replace($from, $to)
}
function New-Device([string]$id, [string]$name, [bool]$present = $true) {
    [pscustomobject]@{ InstanceId = $id; FriendlyName = $name; Present = $present
        Inf = $(if ($id -like '*{0000111F-*') { 'microsoft_bluetooth_hfp_hf.inf' } else { 'microsoft_bluetooth_hfp_ag.inf' }) }
}
function New-Case([object[]]$Devices, [string[]]$Registered) {
    $script:case++
    $base = Join-Path $work "case$($script:case)"
    $env:ProgramData = Join-Path $base 'ProgramData'
    $env:LOCALAPPDATA = Join-Path $base 'LocalAppData'
    $Fake.root = Join-Path $env:ProgramData 'DenwaMate\HeadsetSwitch'
    $Fake.enum = Join-Path $base 'Enum\'
    $Fake.app = Join-Path $base 'app'
    $null = New-Item -ItemType Directory -Force -Path $Fake.root, $Fake.enum, $Fake.app, $env:LOCALAPPDATA
    $Fake.devices = $Devices; $Fake.disabled = @(); $Fake.log = @(); $Fake.enableFails = $false
    $Fake.tasks = @('HeadsetSwitch Off', 'HeadsetSwitch On')
    foreach ($device in $Devices) { $null = New-Item -ItemType Directory -Force -Path ($Fake.enum + $device.InstanceId) }
    $mutex = 'Local\DenwaMateHeadsetCheck-' + [guid]::NewGuid().ToString('N')
    $switch = Replace-Once ([IO.File]::ReadAllText((Join-Path $SourceDirectory 'headset_switch.ps1'))) 'Global\DenwaMateHeadsetSwitch' $mutex
    [IO.File]::WriteAllText((Join-Path $Fake.app 'headset_switch.ps1'), $switch, $bom)
    [IO.File]::WriteAllText((Join-Path $Fake.root 'switch.ps1'), $switch + "`r`n# registered copy", $bom)
    $install = [IO.File]::ReadAllText((Join-Path $SourceDirectory 'install_headset_switch.ps1'))
    $install = Replace-Once $install 'Global\DenwaMateHeadsetSwitch' $mutex
    $install = Replace-Once $install 'HKLM:\SYSTEM\CurrentControlSet\Enum\' $Fake.enum
    $install = Replace-Once $install 'if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {' 'if ($false) {'
    [IO.File]::WriteAllText((Join-Path $Fake.app 'install_headset_switch.ps1'), $install, $bom)
    $targets = @($Registered | ForEach-Object { [ordered]@{ id = $_; name = 'registered ' + $_.Split('&')[-1] } })
    [IO.File]::WriteAllText((Join-Path $Fake.root 'targets.json'), (ConvertTo-Json -InputObject $targets -Depth 3), $utf8)
    [IO.File]::WriteAllText((Join-Path $Fake.root 'state.json'), '{"version":1,"serial":7,"disabled":[],"last":null}', $utf8)
}
function Read-Root([string]$name) { [IO.File]::ReadAllText((Join-Path $Fake.root $name)) }
function Get-TargetIds { $list = Read-Root 'targets.json' | ConvertFrom-Json; return @($list | ForEach-Object { $_.id }) }
function Invoke-Script([string[]]$Options) {
    $named = @{}; foreach ($option in $Options) { $named[$option] = $true }
    if ($named.Renew) { $named.Elevated = $true; $named.Confirmed = $true; $named.ResultFile = Join-Path $Fake.app 'result.txt' }
    & (Join-Path $Fake.app 'install_headset_switch.ps1') @named 6>$null | Out-Null
    $code = $LASTEXITCODE
    $result = Join-Path $Fake.app 'result.txt'
    $Fake.message = if ($named.Renew -and (Test-Path -LiteralPath $result)) { [IO.File]::ReadAllText($result) } else { '' }
    return $code
}
$script:case = 0
try {
    # When the registration is outdated.
    $cases = @(
        @('the headset was paired again under another name', @((New-Device $new 'LE-Headset'), (New-Device $phone 'Phone')), @($old), 0),
        @('the registered headset is in order', @((New-Device $old 'Headset'), (New-Device $phone 'Phone')), @($old), 2),
        @('the registered headset is only not connected', @((New-Device $old 'Headset' $false), (New-Device $new 'Another')), @($old), 2),
        @('no headset is there now', @((New-Device $phone 'Phone')), @($old), 2),
        @('the other headset is not there now', @((New-Device $new 'LE-Headset' $false)), @($old), 2))
    foreach ($item in $cases) {
        New-Case $item[1] $item[2]
        $before = Read-Root 'targets.json'
        $code = Invoke-Script 'DetectOutdated'
        Ok ($code -eq $item[3] -and (Read-Root 'targets.json') -eq $before -and !$Fake.log.Count) "outdated ($($item[3] -eq 0)): $($item[0]) (exit $code)"
    }

    New-Case @((New-Device $new 'LE-Headset'), (New-Device $phone 'Phone')) @($old)
    [IO.File]::WriteAllText((Join-Path $Fake.root 'owner.txt'), 'owner-id')
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 0 -and (@(Get-TargetIds) -join ',') -eq $new) "renewed: the list has the present headset, not the phone (exit $code) $($Fake.message)"
    Ok ((Read-Root 'owner.txt') -eq 'owner-id' -and !(Read-Root 'switch.ps1').Contains('# registered copy')) 'renewed: same owner, current switch script'
    Ok (!@(Get-ChildItem $Fake.root | Where-Object { $_.Name -match '\.(old|new)$' }).Count) 'renewed: no temporary file left'
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 4) "a registration in order is not changed (exit $code)"
    & (Join-Path $Fake.root 'switch.ps1') -Action Off
    Ok ($Fake.disabled -contains $new) 'the renewed switch turns the headset off'

    # What this switch turned off is turned on again before the list changes.
    New-Case @((New-Device $second 'Second'), (New-Device $new 'LE-Headset')) @($old, $second)
    $Fake.disabled = @($second)
    [IO.File]::WriteAllText((Join-Path $Fake.root 'state.json'), (@{ version = 1; serial = 7; disabled = @($second) } | ConvertTo-Json), $utf8)
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 0 -and $Fake.log -contains "/enable-device $second" -and !$Fake.disabled.Count) "a headset turned off by the switch is restored first (exit $code)"
    $ids = @(Get-TargetIds)
    Ok ($ids.Count -eq 2 -and $ids -contains $new -and $ids -contains $second) 'both present headsets are registered'
    & (Join-Path $Fake.root 'switch.ps1') -Action Off
    Ok ($Fake.disabled.Count -eq 2) 'the switch turns two registered headsets off'
    & (Join-Path $Fake.root 'switch.ps1') -Action On
    Ok (!$Fake.disabled.Count) 'and on again'

    # Failures keep the old registration.
    New-Case @((New-Device $second 'Second'), (New-Device $new 'LE-Headset')) @($old, $second)
    $Fake.disabled = @($second); $Fake.enableFails = $true
    [IO.File]::WriteAllText((Join-Path $Fake.root 'state.json'), (@{ version = 1; serial = 7; disabled = @($second) } | ConvertTo-Json), $utf8)
    $before = Read-Root 'targets.json'
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 1 -and (Read-Root 'targets.json') -eq $before -and (Read-Root 'switch.ps1').Contains('# registered copy')) "not restored: the registration stays (exit $code)"

    New-Case @((New-Device $new 'LE-Headset')) @($old)
    Remove-Item -LiteralPath ($Fake.enum + $new) -Recurse
    $before = Read-Root 'targets.json'
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 1 -and (Read-Root 'targets.json') -eq $before -and (Read-Root 'switch.ps1').Contains('# registered copy') -and
        !@(Get-ChildItem $Fake.root | Where-Object { $_.Name -match '\.(old|new)$' }).Count) "new list not confirmed: both old files are back (exit $code)"

    New-Case @((New-Device $new 'LE-Headset')) @($old)
    $Fake.tasks = @('HeadsetSwitch Off')
    $before = Read-Root 'targets.json'
    $code = Invoke-Script 'Renew'
    Ok ($code -eq 1 -and (Read-Root 'targets.json') -eq $before) "a partial registration is not changed (exit $code)"

    # The question of "スマホ受付を有効にする": one yes, then the approval.
    . (Join-Path $PSScriptRoot '..\..\installer\windows\PhoneWorker.ps1')
    $env:DENWAMATE_GUI = '1'
    function Get-DenwaMateHeadsetSwitchState { return 'present' }
    function Get-DenwaMateReceptionState { $Fake.asked++; return $(if ($Fake.asked -gt $Fake.freeFor) { 'standby' } else { 'stopped' }) }
    function Read-DenwaMateAnswer { $Fake.questions++; return $Fake.answer }
    function Invoke-DenwaMateHeadsetScript([string]$InstallRoot, [string[]]$Arguments) {
        $Fake.calls += $Arguments -join ' '
        return $(if ($Arguments -contains '-DetectOutdated') { $Fake.outdated } else { $Fake.renewCode })
    }
    foreach ($item in @(
            @('in order', 2, 'yes', 9, 0, 'reused', '-DetectOutdated', 0),
            @('unclear', 1, 'yes', 9, 0, 'reused', '-DetectOutdated', 0),
            @('yes', 0, 'yes', 9, 0, 'renewed', '-DetectOutdated,-Renew -Confirmed', 1),
            @('no', 0, '', 9, 0, 'declined', '-DetectOutdated', 1),
            @('approval refused or failed', 0, 'yes', 9, 1, 'failed', '-DetectOutdated,-Renew -Confirmed', 1),
            @('during a standby', 0, 'yes', 0, 0, 'standby', '-DetectOutdated', 0),
            @('a standby started meanwhile', 0, 'yes', 1, 0, 'standby', '-DetectOutdated', 1))) {
        New-Case @() @($old)
        $Fake.outdated = $item[1]; $Fake.answer = $item[2]; $Fake.freeFor = $item[3]; $Fake.renewCode = $item[4]
        $Fake.asked = 0; $Fake.questions = 0; $Fake.calls = @()
        $receipt = [pscustomobject]@{ headset_switch = $true; headset_switch_installed = $false; install_id = 'this'; port = 1 }
        $result = Add-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $Fake.app -SwitchRoot $Fake.root 6>$null
        Ok ($result -eq $item[5] -and ($Fake.calls -join ',') -eq $item[6] -and $Fake.questions -eq $item[7] -and !$receipt.headset_switch_installed) "question, $($item[0]): $result"
    }
    New-Case @() @($old)
    [IO.File]::WriteAllText((Join-Path $Fake.root 'owner.txt'), 'this')
    $Fake.outdated = 0; $Fake.answer = 'yes'; $Fake.freeFor = 9; $Fake.renewCode = 0; $Fake.asked = 0; $Fake.calls = @()
    $result = Add-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $Fake.app -SwitchRoot $Fake.root 6>$null
    Ok ($result -eq 'renewed' -and $receipt.headset_switch_installed -eq $true) 'an own registration stays recorded for the uninstaller'
} finally {
    $env:ProgramData = $programData; $env:LOCALAPPDATA = $localAppData; $env:DENWAMATE_GUI = $gui
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:failures) { Write-Output "FAIL: $script:failures headset renewal checks"; exit 1 }
Write-Output 'PASS: headset renewal checks (synthetic devices, tasks and folders)'
exit 0