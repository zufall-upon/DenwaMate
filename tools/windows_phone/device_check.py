"""Read-only questions to Windows about paired Bluetooth devices.

Used only to explain a problem on the reception screen: how many phones the
phone worker could use, and whether the headset registration still names a
headset of this PC. Nothing is changed, and an unclear answer is None.
"""
import base64
import json
import os
from pathlib import Path
import subprocess

_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_START = "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'\n"
# The same selector as worker.cpp, which needs exactly one such device.
_PHONES = _START + r"""
$null=[Windows.Devices.Enumeration.DeviceInformation,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
$null=[Windows.ApplicationModel.Calls.PhoneLineTransportDevice,Windows.ApplicationModel.Calls,ContentType=WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$selector=[Windows.ApplicationModel.Calls.PhoneLineTransportDevice]::GetDeviceSelector([Windows.ApplicationModel.Calls.PhoneLineTransport]::Bluetooth)
$wait=[WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$task=$wait.MakeGenericMethod([Windows.Devices.Enumeration.DeviceInformationCollection]).Invoke($null,
    @([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($selector)))
if (!$task.Wait(8000)) {exit 1}
ConvertTo-Json -Compress @{phones=[int]$task.Result.Count}
"""
# Headsets (remote Hands-Free, UUID 0x111E, Windows' AG driver) as in
# install_headset_switch.ps1; the phone's Hands-Free HF is 0x111F. Read from the
# registry: Get-PnpDevice takes many seconds. "missing" counts registered
# devices Windows no longer knows; one that is only not connected is known.
_HEADSETS = _START + r"""
$ids=@(([Console]::In.ReadToEnd() | ConvertFrom-Json).ids)
$enum='HKLM:\SYSTEM\CurrentControlSet\Enum\'
$missing=@($ids | Where-Object { !(Test-Path -LiteralPath ($enum+$_)) }).Count
$new=0
if ($missing) {
    $cm=Add-Type -PassThru -Name Cm -Namespace DenwaMateCheck -MemberDefinition '[System.Runtime.InteropServices.DllImport("cfgmgr32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)] public static extern int CM_Locate_DevNodeW(out uint node, string id, uint flags);'
    foreach ($service in @(Get-ChildItem -LiteralPath ($enum+'BTHENUM') | Where-Object { $_.PSChildName -like '{0000111E-*' })) {
        foreach ($device in @(Get-ChildItem -LiteralPath $service.PSPath)) {
            $id='BTHENUM\'+$service.PSChildName+'\'+$device.PSChildName
            $driver=(Get-ItemProperty -LiteralPath $device.PSPath).Driver
            if (!$driver -or $ids -contains $id) {continue}
            $inf=(Get-ItemProperty -LiteralPath ('HKLM:\SYSTEM\CurrentControlSet\Control\Class\'+$driver)).InfPath
            $node=[uint32]0
            if ($inf -eq 'microsoft_bluetooth_hfp_ag.inf' -and $cm::CM_Locate_DevNodeW([ref]$node,$id,0) -eq 0) {$new++}
        }
    }
}
ConvertTo-Json -Compress @{missing=[int]$missing;new=[int]$new}
"""


def _ask(script, value=None, *, run=subprocess.run, timeout=20):
    """The script's JSON object, or None when Windows gave no clear answer."""
    ending = os.environ.get("DENWAMATE_SESSION_END")
    if ending and Path(ending).exists():
        return None  # Windows is shutting down and starts no program any more.
    try:
        result = run([_PS, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                      base64.b64encode(script.encode("utf-16le")).decode("ascii")],
                     input=json.dumps(value or {}).encode("ascii"), stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, timeout=timeout, check=True)
        answer = json.loads(result.stdout.decode("ascii"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return answer if isinstance(answer, dict) else None


def _count(answer, name):
    value = answer.get(name) if answer else None
    return value if type(value) is int and value >= 0 else None


def phone_candidates(**options):
    """How many paired phones the phone worker could use now, or None."""
    return _count(_ask(_PHONES, **options), "phones")


def headset_outdated(ids, **options):
    """True when a registered headset is gone and an unregistered one is there.

    False also covers a registered headset that is only not connected. None:
    Windows gave no clear answer.
    """
    if not ids or not all(isinstance(value, str) and value for value in ids):
        return None
    answer = _ask(_HEADSETS, {"ids": list(ids)}, **options)
    missing, new = _count(answer, "missing"), _count(answer, "new")
    return None if missing is None or new is None else bool(missing and new)