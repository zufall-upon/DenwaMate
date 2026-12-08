# Desk check of the update launcher (tools/windows_update/DenwaMate.cmd). Its
# functions run against a temporary update folder with synthetic releases,
# installers and uninstallers; Get-AppxPackage is replaced by a function over a
# file. Nothing is downloaded, installed, registered or removed on this PC.
# Runs in Windows PowerShell 5.1. -Launcher checks another copy of the launcher.
# -UnattendedCase (internal): run one update in this process the way
# DenwaMate.exe does, with a standard input that stays open and is never answered.
param([string]$Launcher = (Join-Path $PSScriptRoot 'DenwaMate.cmd'), [string]$UnattendedCase)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$text = [IO.File]::ReadAllText([IO.Path]::GetFullPath($Launcher), [Text.Encoding]::UTF8).Replace("`r`n", "`n")
$from = $text.IndexOf("`n#>`n")
$to = $text.IndexOf('# ---- main ----')
if ($from -lt 0 -or $to -lt $from) { throw 'the launcher has no PowerShell part' }
$functions = $text.Substring($from + 4, $to - $from - 4)
$work = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-update-check-' + [guid]::NewGuid().ToString('N'))
$WorkerName = 'DenwaMate.NativeCallProbe.IncomingAO'

# One shared table, read by the replaced Get-AppxPackage.
$Fake = @{}
function Get-AppxPackage { [CmdletBinding()] param([string]$Name)
    $file = Join-Path $Fake.base 'registered.txt'
    if ($Name -eq $WorkerName -and (Test-Path -LiteralPath $file)) {
        [pscustomobject]@{ Name = $Name; InstallLocation = [IO.File]::ReadAllText($file).Trim() }
    }
}
if ((Get-Command Get-AppxPackage).CommandType -ne 'Function') { throw 'Get-AppxPackage is not replaced; refusing to run' }

function Write-Text([string]$path, [string]$content) {
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path)
    [IO.File]::WriteAllText($path, $content, (New-Object Text.UTF8Encoding $true))
}

# Uninstallers of an installed version. Each records how it was called.
$record = @'
$called = @($PSBoundParameters.Keys | ForEach-Object { '-' + $_ }) -join ' '
[IO.File]::WriteAllText((Join-Path $PSScriptRoot '..\uninstall-args.txt'), $called)
$registered = Join-Path $PSScriptRoot '..\..\registered.txt'
'@
# Before v0.2.10: removes its recorded files and its registration; the folder
# Windows made for that registration stays.
$oldUninstall = 'param([switch]$RemoveUserData)' + "`n" + $record + "`n" + @'
if ((Test-Path -LiteralPath $registered) -and [IO.File]::ReadAllText($registered).Trim() -eq (Join-Path $PSScriptRoot 'windows-phone')) { Remove-Item -LiteralPath $registered }
foreach ($name in 'install.json', 'DenwaMate.cmd', 'windows-phone\AppxManifest.xml', 'Uninstall.ps1') { Remove-Item -LiteralPath (Join-Path $PSScriptRoot $name) }
Write-Host 'synthetic: left what install.json does not record'
exit 0
'@
# v0.2.10 and later: keeps an outside registration when asked to.
$newUninstall = 'param([switch]$RemoveUserData, [switch]$KeepPhoneWorker)' + "`n" + $record + "`n" + @'
if (!$KeepPhoneWorker -and (Test-Path -LiteralPath $registered)) { Remove-Item -LiteralPath $registered }
Remove-Item -LiteralPath $PSScriptRoot -Recurse -Force
exit 0
'@
$failingUninstall = 'param([switch]$RemoveUserData)' + "`n" + $record + "`n" + @'
Write-Host 'synthetic: a call is in progress'
exit 1
'@

# The installer of the synthetic new release.
$installer = @'
param([string]$InstallRoot, [string]$Distro, [int]$Port, [switch]$NoShortcuts, [switch]$DisableHeadsetSwitch,
    [switch]$RegisterPhoneWorker, [string]$PhoneWorkerRemovedFrom)
$data = Split-Path -Parent $InstallRoot
[IO.File]::WriteAllText((Join-Path $data 'install-args.txt'), "removed-from=$PhoneWorkerRemovedFrom")
if (Test-Path -LiteralPath $InstallRoot) { Write-Host 'synthetic: the installation folder already exists'; exit 1 }
$null = New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'windows-phone')
foreach ($name in 'install.json', 'DenwaMate.cmd', 'Uninstall.ps1', 'windows-phone\AppxManifest.xml') {
    [IO.File]::WriteAllText((Join-Path $InstallRoot $name), 'new')
}
exit 0
'@

# A release whose installer asks a question unless told not to (v0.3.0 asked
# about the fixed-line network); during an update nobody can answer it.
$askingInstaller = @'
param([string]$InstallRoot, [string]$Distro, [int]$Port, [switch]$NoShortcuts, [switch]$DisableHeadsetSwitch,
    [switch]$RegisterPhoneWorker, [string]$PhoneWorkerRemovedFrom, [switch]$NoFixedLineNetwork)
if (Test-Path -LiteralPath $InstallRoot) { Write-Host 'synthetic: the installation folder already exists'; exit 1 }
$null = New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'windows-phone')
foreach ($name in 'install.json', 'DenwaMate.cmd', 'Uninstall.ps1', 'windows-phone\AppxManifest.xml') {
    [IO.File]::WriteAllText((Join-Path $InstallRoot $name), 'new')
}
if (!$NoFixedLineNetwork) { $answer = Read-Host 'synthetic: set the fixed-line network now? [y/N]' }
exit 0
'@
if ($UnattendedCase) { $installer = $askingInstaller }

function New-Case {
    $script:case++
    $Fake.base = Join-Path $work "case$($script:case)"
    $null = New-Item -ItemType Directory -Force -Path $Fake.base
    $env:DENWAMATE_LAUNCHER = Join-Path $Fake.base 'DenwaMate.cmd'
    . ([ScriptBlock]::Create($functions))
    # The release and its asset, already downloaded and matching its digest.
    $bundle = Join-Path $Fake.base 'bundle-src\DenwaMate-v9.9.9-windows'
    Write-Text (Join-Path $bundle 'Install.ps1') $installer
    Write-Text (Join-Path $bundle 'manifest.json') '{}'
    $null = New-Item -ItemType Directory -Force -Path $DownloadDir
    $zip = Join-Path $DownloadDir 'DenwaMate-v9.9.9-windows.zip'
    [IO.Compression.ZipFile]::CreateFromDirectory((Split-Path -Parent $bundle), $zip)
    $script:release = [pscustomobject]@{ tag_name = 'v9.9.9' }
    $script:asset = [pscustomobject]@{ name = 'DenwaMate-v9.9.9-windows.zip'; size = (Get-Item -LiteralPath $zip).Length
        digest = 'sha256:' + (Get-Sha256 $zip); url = 'https://example.invalid/never-downloaded' }
}
# An installed version; -Registered registers its worker inside its folder the
# way versions before v0.2.10 did, which makes Windows add its hidden folder.
function New-Installed([string]$uninstall, [switch]$Registered, [string]$RegisteredAt) {
    foreach ($name in 'install.json', 'DenwaMate.cmd', 'windows-phone\AppxManifest.xml') { Write-Text (Join-Path $AppDir $name) 'old' }
    Write-Text (Join-Path $AppDir 'windows-phone\AppxManifest.xml') "<Package><Identity Name=`"$WorkerName`" /></Package>"
    Write-Text (Join-Path $AppDir 'Uninstall.ps1') $uninstall
    if ($Registered) {
        $metadata = Join-Path $AppDir 'windows-phone\microsoft.system.package.metadata'
        Write-Text (Join-Path $metadata 'S-1-5-21-0\data.bin') 'made by Windows'
        (Get-Item -LiteralPath $metadata -Force).Attributes = 'Hidden, Directory'
        $RegisteredAt = Join-Path $AppDir 'windows-phone'
    }
    if ($RegisteredAt) { [IO.File]::WriteAllText((Join-Path $Fake.base 'registered.txt'), $RegisteredAt) }
}
function Invoke-Update { Install-Release $script:release $script:asset *>&1 | Out-String -Width 4096 }
function Read-Data([string]$name) {
    $path = Join-Path $Data $name
    if (Test-Path -LiteralPath $path) { return [IO.File]::ReadAllText($path) }
    return $null
}
function Get-Leftovers { @(Get-ChildItem -LiteralPath (Join-Path $Data 'leftover') -Directory -ErrorAction SilentlyContinue) }
function Assert([bool]$condition, [string]$what) { if (!$condition) { throw $what } }
function Assert-NewInstalled {
    Assert ((Read-Data 'app\install.json') -eq 'new') 'the new version is not installed'
    $state = [IO.File]::ReadAllText($StatePath) | ConvertFrom-Json
    Assert ($state.tag -eq 'v9.9.9') "installed.json says $($state.tag)"
}
function Check([string]$title, [scriptblock]$body) {
    try {
        # In this scope, so the launcher's functions and paths are visible to the body.
        . New-Case
        . $body
        Write-Host "ok    $title"
    } catch {
        $script:failed += $title
        Write-Host "FAIL  $title : $($_.Exception.Message)"
    }
}

$script:case = 0
$script:failed = @()
if ($UnattendedCase) {
    $work = $UnattendedCase
    . New-Case
    New-Installed $newUninstall
    $null = Invoke-Update
    Assert-NewInstalled
    [IO.File]::WriteAllText((Join-Path $work 'done.txt'), 'installed')
    exit 0
}
try {
    Check 'an installer question never leaves the update waiting (open, unanswered input as in DenwaMate.exe)' {
        $dir = Join-Path $Fake.base 'unattended'
        $null = New-Item -ItemType Directory -Path $dir
        $info = New-Object Diagnostics.ProcessStartInfo((Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'),
            ('-NoProfile -ExecutionPolicy Bypass -File "{0}" -Launcher "{1}" -UnattendedCase "{2}"' -f $PSCommandPath, [IO.Path]::GetFullPath($Launcher), $dir))
        $info.UseShellExecute = $false; $info.CreateNoWindow = $true
        $info.RedirectStandardInput = $true; $info.RedirectStandardOutput = $true; $info.RedirectStandardError = $true
        $info.EnvironmentVariables['DENWAMATE_GUI'] = '1'
        $child = [Diagnostics.Process]::Start($info)
        $out = $child.StandardOutput.ReadToEndAsync(); $err = $child.StandardError.ReadToEndAsync()
        try {
            $ended = $child.WaitForExit(90000)
            if (!$ended) { & taskkill.exe /PID $child.Id /T /F 2>&1 | Out-Null; $null = $child.WaitForExit(10000) }
            Assert $ended 'the update was still waiting for an answer after 90 seconds'
            Assert ($child.ExitCode -eq 0 -and (Test-Path -LiteralPath (Join-Path $dir 'done.txt'))) "the update did not finish: exit $($child.ExitCode) $($err.Result)"
        } finally { $child.StandardInput.Close() }
    }
    Check 'an update stopped after the new version was installed is recorded at the next start, then updated normally' {
        New-Installed $newUninstall
        [IO.File]::WriteAllText((Join-Path $AppDir 'install.json'), '{"commit":"c0ffee"}')
        [IO.File]::WriteAllText($StatePath, '{"tag":"v1.0.0"}')
        Write-Text (Join-Path $BundleDir 'DenwaMate-v1.0.0-windows\manifest.json') '{"commit":"old"}'
        Write-Text (Join-Path $BundleDir 'DenwaMate-v1.0.0-windows\Install.ps1') $installer
        $stopped = Join-Path $NewBundleDir 'DenwaMate-v9.9.8-windows'
        Write-Text (Join-Path $stopped 'manifest.json') '{"commit":"c0ffee"}'
        Write-Text (Join-Path $stopped 'Install.ps1') $installer
        Assert (Complete-InterruptedUpdate) 'the installed new version was not recognized'
        $state = [IO.File]::ReadAllText($StatePath) | ConvertFrom-Json
        Assert ($state.tag -eq 'v9.9.8') "installed.json says $($state.tag)"
        Assert (!(Test-Path -LiteralPath $NewBundleDir) -and (Test-Path -LiteralPath (Join-Path $BundleDir 'DenwaMate-v9.9.8-windows\Install.ps1'))) 'the bundle was not kept as the installed one'
        Assert ((Read-Data 'app\install.json') -eq '{"commit":"c0ffee"}') 'the installed version was changed'
        Assert (!(Complete-InterruptedUpdate)) 'a second start changed it again'
        $null = Invoke-Update
        Assert-NewInstalled
    }
    Check 'a stopped update whose version is not the installed one is left to the normal update' {
        New-Installed $newUninstall
        [IO.File]::WriteAllText((Join-Path $AppDir 'install.json'), '{"commit":"aaa"}')
        [IO.File]::WriteAllText($StatePath, '{"tag":"v1.0.0"}')
        $stopped = Join-Path $NewBundleDir 'DenwaMate-v9.9.8-windows'
        Write-Text (Join-Path $stopped 'manifest.json') '{"commit":"bbb"}'
        Write-Text (Join-Path $stopped 'Install.ps1') $installer
        Assert (!(Complete-InterruptedUpdate)) 'a different version was recorded as installed'
        Assert (([IO.File]::ReadAllText($StatePath) | ConvertFrom-Json).tag -eq 'v1.0.0') 'installed.json was changed'
        $null = Invoke-Update
        Assert-NewInstalled
    }
    Check 'an older uninstaller leaving the folder Windows made for the phone worker does not stop the update' {
        New-Installed $oldUninstall -Registered
        $null = Invoke-Update
        Assert-NewInstalled
        $left = Get-Leftovers
        Assert ($left.Count -eq 1) "leftover folders: $($left.Count)"
        Assert (Test-Path -LiteralPath (Join-Path $left[0].FullName 'windows-phone\microsoft.system.package.metadata')) 'the leftover was not kept aside'
    }
    Check 'a folder left by a stopped update is moved aside at the next start and the new version installed' {
        $metadata = Join-Path $AppDir 'windows-phone\microsoft.system.package.metadata'
        Write-Text (Join-Path $metadata 'data.bin') 'made by Windows'
        (Get-Item -LiteralPath $metadata -Force).Attributes = 'Hidden, Directory'
        $null = Invoke-Update
        Assert-NewInstalled
        Assert ((Get-Leftovers).Count -eq 1) 'the stopped update was not moved aside'
    }
    Check 'an uninstaller that can keep the phone worker is asked to keep it' {
        $outside = Join-Path $Fake.base 'store\0.0.3.0-0123456789ab'
        New-Installed $newUninstall -RegisteredAt $outside
        $null = Invoke-Update
        Assert-NewInstalled
        Assert ((Read-Data 'uninstall-args.txt') -match '-KeepPhoneWorker') "uninstaller called with [$(Read-Data 'uninstall-args.txt')]"
        Assert ([IO.File]::ReadAllText((Join-Path $Fake.base 'registered.txt')) -eq $outside) 'the registration was removed'
        Assert ((Read-Data 'install-args.txt') -eq 'removed-from=') "installer called with [$(Read-Data 'install-args.txt')]"
        Assert (!(Get-Leftovers).Count) 'a complete removal left something'
    }
    Check 'a registration the older version removed is handed to the new version for the next start' {
        New-Installed $oldUninstall -Registered
        $null = Invoke-Update
        Assert-NewInstalled
        $expected = 'removed-from=' + (Join-Path $AppDir 'windows-phone')
        Assert ((Read-Data 'install-args.txt') -eq $expected) "installer called with [$(Read-Data 'install-args.txt')]"
        Assert ((Read-Data 'uninstall-args.txt') -eq '') "an older uninstaller was called with [$(Read-Data 'uninstall-args.txt')]"
    }
    Check 'a failed uninstall stops the update and keeps the installed version' {
        New-Installed $failingUninstall
        $message = $null
        try { $null = Invoke-Update } catch { $message = $_.Exception.Message }
        Assert ($message -match '入っている版を外せませんでした') "result: $message"
        Assert ((Read-Data 'app\install.json') -eq 'old') 'the installed version was changed'
        Assert (!(Get-Leftovers).Count) 'an installed version was moved aside'
    }
} finally {
    Remove-Item Env:DENWAMATE_LAUNCHER -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
}
if ($script:failed.Count) { Write-Host "FAIL  $($script:failed.Count) check(s)"; exit 1 }
Write-Host 'PASS  update launcher checks'
exit 0
