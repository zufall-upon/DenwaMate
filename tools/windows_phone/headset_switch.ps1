# Elevated worker for DenwaMate phone standby. Registered once by
# install_headset_switch.ps1 as two fixed scheduled tasks (Off / On).
#
# Windows refuses to route a phone call to the PC while a headset is connected
# over Hands-Free (HFP AG). During standby, DenwaMate disables only the headset
# devices recorded at registration (targets.json) and later re-enables only the
# devices this script itself disabled (state.json). A device the user disabled
# is never touched. The phone's own Hands-Free HF device is never a target.
param([Parameter(Mandatory = $true)][ValidateSet('Off', 'On')][string]$Action)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$statePath = Join-Path $root 'state.json'
$mutex = New-Object System.Threading.Mutex($false, 'Global\DenwaMateHeadsetSwitch')
if (!$mutex.WaitOne(60000)) { exit 3 }
try {
    $serial = 0
    $owned = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $statePath) {
        $old = Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json
        $serial = [int]$old.serial
        foreach ($id in @($old.disabled)) { if ($id) { $owned.Add([string]$id) } }
    }
    $results = @()
    $ok = $true
    $errorText = $null
    function Get-Problem([string]$id) {
        $p = Get-PnpDeviceProperty -InstanceId $id -KeyName 'DEVPKEY_Device_ProblemCode' -ErrorAction SilentlyContinue
        if ($p) { return $p.Data }
        return $null
    }
    try {
        # Windows PowerShell 5.1 passes a JSON array through a pipeline as one object.
        $targets = Get-Content -Raw -LiteralPath (Join-Path $root 'targets.json') | ConvertFrom-Json
        $targets = @($targets)
        if ($Action -eq 'Off') {
            foreach ($t in $targets) {
                $id = [string]$t.id
                $name = [string]$t.name
                if ($owned.Contains($id)) { $results += @{ name = $name; state = 'already-off' }; continue }
                $device = Get-PnpDevice -InstanceId $id -ErrorAction SilentlyContinue
                if (!$device) { $results += @{ name = $name; state = 'missing' }; continue }
                if ((Get-Problem $id) -eq 22) { $results += @{ name = $name; state = 'user-disabled' }; continue }
                & pnputil.exe /disable-device $id | Out-Null
                if ((Get-Problem $id) -eq 22) {
                    $owned.Add($id)
                    $results += @{ name = $name; state = 'off' }
                } elseif (!$device.Present) {
                    # Not connected now. It can still connect later during standby.
                    $results += @{ name = $name; state = 'not-connected' }
                } else {
                    $ok = $false
                    $results += @{ name = $name; state = 'failed' }
                }
            }
        } else {
            foreach ($id in @($owned)) {
                $name = ($targets | Where-Object { $_.id -eq $id } | Select-Object -First 1).name
                & pnputil.exe /enable-device $id | Out-Null
                if ((Get-Problem $id) -ne 22) {
                    [void]$owned.Remove($id)
                    $results += @{ name = [string]$name; state = 'on' }
                } else {
                    $ok = $false
                    $results += @{ name = [string]$name; state = 'failed' }
                }
            }
        }
    } catch {
        $ok = $false
        $errorText = $_.Exception.GetType().Name
    }
    $state = [ordered]@{
        version  = 1
        serial   = $serial + 1
        disabled = @($owned)
        last     = [ordered]@{ action = $Action.ToLowerInvariant(); ok = $ok; error = $errorText; results = @($results) }
    }
    $temp = "$statePath.tmp"
    [IO.File]::WriteAllText($temp, ($state | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $temp -Destination $statePath -Force
    if (!$ok) { exit 1 }
} finally {
    $mutex.ReleaseMutex()
}