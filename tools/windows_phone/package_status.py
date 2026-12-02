"""Read-only Windows inventory. An identity match is not launch permission."""
import base64
import json
import math
import os
from pathlib import Path
import select
import subprocess
import xml.etree.ElementTree as ET


_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
# A proxy failure is not evidence that the native worker never started or that
# its resources were recovered.
PROXY_FAILURE_EXIT = 66
PROXY_VALIDATION_EXIT = 67
PROXY_OS_START_EXIT = 68
PROXY_FAILURE_EXITS = (PROXY_FAILURE_EXIT, PROXY_VALIDATION_EXIT, PROXY_OS_START_EXIT)
_STANDBY_PREAMBLE = "$script:denwamateStandby=$true\n"
# Pinned outside the candidate directory. A new release must be independently
# built and reviewed before replacing these pins; never learn them at startup.
_CHECK_FILES = (Path(__file__).with_name("normal_parent.ps1").read_text(encoding="utf-8").split(
    "# Normal activation entry", 1)[0] + r"""
function Test-PhoneFiles([string]$root,$lease=$null) {
    $pins=@{
        'AppxManifest.xml'='8daf778237af123c130c3d5f78dbeacbdb7bd8afda71fc4f00506d02ca04a13c'
        'inspect.exe'='c3590f8f191fcc4463685451fc757bd16ad7770980f9416d331dee3767af3ebd'
        'inspect.exe.manifest'='a148bb733a7a6233501d6e615bcd37bedb995c29670798088e6c9c325b4429c8'
        'Assets\Logo150.png'='f92c8c869a6d4a4d6fcc3ae5c5347522b90caa27c7bca25b452173fd0c44dfcc'
        'Assets\Logo44.png'='38e3cd3448e8c962b5434370f855192c0d4da5f9e8aea7bd7b1f779cdeef6e5e'
        'Assets\reception-closing.wav'='8e8d55bfc74ab88d1872ecc946c0d060febb78fbfbcc81201ff99e3e4eafa6b4'
        'Assets\StoreLogo.png'='47cb55011e4958adfc1d559f0dc368c2c45c48e458d9d4c8d342e2b5da510cbb'
    }
    return Test-PhoneFileSet $root $lease $pins
}
""")
_PROBE = r"""
function Test-WorkerContext([string]$root,$aliasLease=$null,[string]$aliasPath='') {
    # Never resolve an executable on PATH. The registered probe supplies the
    # held exact link; the offline unpackaged negative test uses the image.
    $lease=[Collections.Generic.List[IO.FileStream]]::new()
    try {
        if (!(Test-PhoneFiles $root $lease)) {return $false}
        $s=[Diagnostics.ProcessStartInfo]::new()
        if ($null -ne $aliasLease) {
            if ($aliasLease.IsClosed -or $aliasLease.IsInvalid) {return $false}
            $s.FileName=$aliasPath
        } else {$s.FileName=[IO.Path]::Combine($root,'inspect.exe')}
        $s.WorkingDirectory=[Environment]::SystemDirectory
        $s.UseShellExecute=$false
        $s.CreateNoWindow=$true
        $s.RedirectStandardInput=$s.RedirectStandardOutput=$true
        $s.Arguments='--check-package'
        $proc=[Diagnostics.Process]::Start($s)
        try {
            $proc.StandardInput.Close()
            if (!$proc.WaitForExit(5000)) {return $false}
            return ($proc.ExitCode -eq 0 -and $proc.StandardOutput.ReadToEnd().Trim() -ceq 'package-context-ok')
        } finally {$proc.Dispose()}
    } finally {foreach ($stream in $lease) {$stream.Dispose()}}
}
"""
_RUN = r"""
function Invoke-PipeWorker([string]$exe,[string]$arguments) {
    $s=[Diagnostics.ProcessStartInfo]::new()
    $s.FileName=$exe
    $s.Arguments=$arguments
    $s.WorkingDirectory=[Environment]::SystemDirectory
    $s.UseShellExecute=$false
    # The caller exclusively owns stdin/stdout. Do not proxy binary PCM
    # through a PowerShell text pipeline or print diagnostics on these pipes.
    $script:proxyFailureExit=__PROXY_FAILURE_EXIT__
    try {$proc=[Diagnostics.Process]::Start($s)}
    catch {
        if ($_.Exception.GetBaseException() -is [ComponentModel.Win32Exception]) {
            exit __PROXY_OS_START_EXIT__
        }
        exit __PROXY_FAILURE_EXIT__
    }
    try {$proc.WaitForExit();return $proc.ExitCode} finally {$proc.Dispose()}
}
"""
_LOOKUP = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$q=$null
$script:proxyFailureExit=__PROXY_VALIDATION_EXIT__
function Complete-Query([string]$status) {
    if ($script:denwamateStandby -eq $true -or
        ($null -ne $q -and $q.standby -eq $true)) {exit $script:proxyFailureExit}
    $status
    exit 0
}
try {
    $q=([Console]::In.ReadLine() | ConvertFrom-Json)
    $dir=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Microsoft\WindowsApps'
    # Enumerate rather than Test-Path: an inaccessible parent is not "absent".
    $aliasCount=@([IO.Directory]::EnumerateFileSystemEntries($dir,$q.alias)).Count
    $pk=@(Get-AppxPackage -Name $q.name -ErrorAction Stop)
    if (!$pk.Count -and !$aliasCount) { Complete-Query 'absent' }
    if ($pk.Count -ne 1 -or $aliasCount -ne 1 -or $pk[0].Name -cne $q.name -or
        $pk[0].Publisher -cne $q.publisher -or $pk[0].Status -ne 'Ok') { Complete-Query 'conflict' }
    $m=Get-AppxPackageManifest -Package $pk[0].PackageFullName -ErrorAction Stop
    $apps=@($m.SelectNodes("//*[local-name()='Application']"))
    if ($apps.Count -ne 1 -or $apps[0].Id -cne $q.app -or $apps[0].Executable -cne $q.exe) { Complete-Query 'conflict' }
    $aliases=@($apps[0].SelectNodes(".//*[local-name()='ExecutionAlias']"))
    if ($aliases.Count -ne 1 -or $aliases[0].Alias -cne $q.alias) { Complete-Query 'conflict' }
""".replace("__PROXY_VALIDATION_EXIT__", str(PROXY_VALIDATION_EXIT))
_INVENTORY = _CHECK_FILES + _LOOKUP + r"""
    if ($pk[0].IsDevelopmentMode -and (Test-PhoneFiles $pk[0].InstallLocation)) { Complete-Query 'build-match' }
    Complete-Query 'identity-only'
} catch { Complete-Query 'unconfirmed' }
"""
_QUERY = (_CHECK_FILES + _PROBE + _RUN + _LOOKUP + r"""
    if ($pk[0].IsDevelopmentMode -and (Test-PhoneFiles $pk[0].InstallLocation)) {
        if (!$q.check) { Complete-Query 'build-match' }
        else {
            Add-Type -TypeDefinition $q.validator -ErrorAction Stop
            $link=Join-Path $dir $q.alias
            $image=Join-Path $pk[0].InstallLocation $q.exe
            try {$held=[WorkerAlias]::OpenExact($link,$pk[0].PackageFamilyName,$q.app,$image)}
            catch {
                $reason=$_.Exception.GetBaseException().Message
                if ($reason -cin @('alias-read','alias-format','alias-family','alias-app','alias-image','alias-extension')) {
                    Complete-Query $reason
                } else {Complete-Query 'alias-unavailable'}
            }
            try {
                if ($q.standby) {
                    if (($q.seconds -isnot [int] -and $q.seconds -isnot [long]) -or
                        $q.seconds -lt 1 -or $q.seconds -gt 60) {exit 64}
                    if (($q.stream_ms -isnot [int] -and $q.stream_ms -isnot [long]) -or
                        $q.stream_ms -lt 1 -or $q.stream_ms -gt 515000) {exit 64}
                    $files=[Collections.Generic.List[IO.FileStream]]::new()
                    try {
                        if (!(Test-PhoneFiles $pk[0].InstallLocation $files)) {exit 65}
                        $code=Invoke-PipeWorker $link ('--standby '+$q.seconds+' '+$q.stream_ms)
                        exit $code
                    } finally {foreach ($file in $files) {$file.Dispose()}}
                } elseif (Test-WorkerContext $pk[0].InstallLocation $held $link) { 'context-ok' }
                else { 'context-unconfirmed' }
            } finally {$held.Dispose()}
        }
    }
    else { Complete-Query 'identity-only' }
} catch { Complete-Query 'unconfirmed' }
""").replace("__PROXY_FAILURE_EXIT__", str(PROXY_FAILURE_EXIT)).replace(
    "__PROXY_VALIDATION_EXIT__", str(PROXY_VALIDATION_EXIT)).replace(
    "__PROXY_OS_START_EXIT__", str(PROXY_OS_START_EXIT))


def inventory():
    return _inspect(False)


def check_registered_context():
    """Explicit installation acceptance check only. Never called by inventory."""
    return _inspect(True) == "context-ok"


def _request(check):
    root = ET.parse(Path(__file__).with_name("AppxManifest.xml")).getroot()
    identity = root.find("{*}Identity")
    app, = root.findall(".//{*}Application")
    alias, = app.findall(".//{*}ExecutionAlias")
    query = dict(check=check, name=identity.attrib["Name"], publisher=identity.attrib["Publisher"],
                 app=app.attrib["Id"], exe=app.attrib["Executable"], alias=alias.attrib["Alias"])
    if check:
        query["validator"] = Path(__file__).with_name("WorkerAlias.cs").read_text(encoding="utf-8")
    if any(c in query[k] for k in ("name","alias") for c in "\\/:*?[]"):
        raise ValueError("invalid manifest")
    return query


def _inspect(check):
    try:
        query = _request(check)
        cmd = base64.b64encode(_QUERY.encode("utf-16le")).decode("ascii")
        result = subprocess.run([_PS, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", cmd],
                                input=json.dumps(query).encode("ascii"), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=12 if check else 7, check=True)
        state = result.stdout.strip().decode("ascii")
        if check and state in {"context-ok","context-unconfirmed","alias-unavailable","alias-read",
                               "alias-format","alias-family","alias-app","alias-image","alias-extension"}:
            return state
        return state if state in {"absent","conflict","identity-only","build-match"} else "unconfirmed"
    except (OSError, ValueError, KeyError, AttributeError, ET.ParseError, subprocess.SubprocessError):
        return "unconfirmed"


class RegisteredWorker:
    """Source-configured factory only; the UI never supplies a path or a command."""
    def launch(self, seconds, call_seconds):
        if type(seconds) not in (int,float) or not 1 <= seconds <= 60 or int(seconds)!=seconds:
            raise ValueError("unsupported unanswered interval")
        if type(call_seconds) not in (int,float) or not 0 < call_seconds <= 515:
            raise ValueError("unsupported phone media duration")
        query = dict(_request(True), standby=True, seconds=int(seconds),stream_ms=math.ceil(call_seconds*1000))
        return launch_query(_QUERY, query)


def launch_query(script, query):
    """Only trusted local capabilities supply script and query; never a UI path."""
    packet = json.dumps(query).encode("ascii") + b"\n"
    if len(packet) > select.PIPE_BUF:
        raise ValueError("worker request exceeds atomic pipe size")
    if query.get("standby") is True:
        # Preserve the binary-pipe contract even when request parsing itself
        # fails before the script can observe the standby flag in JSON.
        script = _STANDBY_PREAMBLE + script
    cmd = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    child = subprocess.Popen([_PS, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", cmd],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        fd = child.stdin.fileno()
        os.set_blocking(fd, False)
        if os.write(fd, packet) != len(packet):
            raise OSError("incomplete worker request")
    except BaseException:
        child.stdin.close()
        child.stdout.close()
        child.wait(timeout=12)
        raise
    return child
