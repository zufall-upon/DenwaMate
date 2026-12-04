# Desk check of the tray's "call still connected" notification: the built
# DenwaMate.exe is only loaded; no window, notification or process is started.
param([Parameter(Mandatory=$true)][string]$Tray)
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFile((Resolve-Path -LiteralPath $Tray).Path)
$hidden = [Reflection.BindingFlags]'Instance,Static,NonPublic,Public'
$statusType = $assembly.GetType('DenwaMate.ReceptionStatus', $true)
$noticeType = $assembly.GetType('DenwaMate.LeftCallNotice', $true)
$parse = $statusType.GetMethod('Parse', $hidden)
$take = $noticeType.GetMethod('Take', $hidden)
$title = $noticeType.GetField('Title', $hidden)
$notice = [Activator]::CreateInstance($noticeType, $true)
$cases = @(
    @('{"state": "standby", "left_call": null}', $null),
    @('{"state": "stopped", "left_call": {"id": "a1", "result": "left-connected"}}', '通話がつながったままです'),
    @('{"state": "stopped", "left_call": {"id": "a1", "result": "left-connected"}}', $null),
    @('{"state": "call", "left_call": {"id": "b2", "result": "state-unknown"}}', '通話がつながったままの可能性があります'),
    @('{"state": "standby"}', $null)
)
foreach ($case in $cases) {
    $status = $parse.Invoke($null, [object[]]@([string]$case[0]))
    $shown = $take.Invoke($notice, [object[]]@($status))
    $got = if ($shown) { [string]$title.GetValue($notice) } else { $null }
    if ($got -cne $case[1]) { throw "tray notice mismatch for $($case[0]): $got" }
}
Write-Output 'ok    tray notifies once for each failed reception that left its call'
