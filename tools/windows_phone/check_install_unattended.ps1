# Desk check: Install.ps1 never waits for an answer when nobody can give one
# (an update started by DenwaMate.exe, or a redirected, unanswered input).
# A synthetic bundle, a fake wsl.exe and a temporary HOME/LOCALAPPDATA only:
# nothing is installed in WSL, and this PC's .wslconfig and firewall are not read
# for changes or changed. -InstallerDir checks another copy (e.g. an older one).
param([string]$InstallerDir = (Join-Path $PSScriptRoot '..\..\installer\windows'), [int]$TimeoutSeconds = 120)
$ErrorActionPreference = 'Stop'
$InstallerDir = [IO.Path]::GetFullPath($InstallerDir)
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$root = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-install-desk-' + [guid]::NewGuid().ToString('N'))
$script:failures = 0
function Ok([bool]$condition, [string]$name) {
    if ($condition) { Write-Output "ok    $name" } else { Write-Output "FAIL  $name"; $script:failures++ }
}
function Hash([string]$path) {
    $stream = [IO.File]::OpenRead($path)
    try { $sha = [Security.Cryptography.SHA256]::Create(); try { -join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') }) } finally { $sha.Dispose() } }
    finally { $stream.Dispose() }
}
try {
    # A fake wsl.exe: lists one distribution, keeps paths as they are and
    # answers the WSL-side setup with its result file. It runs nothing in WSL.
    $bin = Join-Path $root 'bin'
    $null = New-Item -ItemType Directory -Path $bin
    $source = Join-Path $root 'wsl.cs'
    [IO.File]::WriteAllText($source, @'
using System; using System.IO;
class FakeWsl { static int Main(string[] a) {
  string log = Environment.GetEnvironmentVariable("FAKE_WSL_LOG");
  if (log != null) File.AppendAllText(log, string.Join(" ", a) + "\n");
  if (a.Length > 0 && a[0] == "-l") { Console.WriteLine("FakeDistro"); return 0; }
  int e = Array.IndexOf(a, "-e");
  if (e >= 0 && e + 1 < a.Length && a[e + 1] == "wslpath") { Console.WriteLine(a[a.Length - 1]); return 0; }
  int r = Array.IndexOf(a, "--result");
  if (r >= 0 && r + 1 < a.Length) File.WriteAllText(a[r + 1], "APP=/fake/app\nPRIVATE=/fake/private\n");
  return 0; } }
'@)
    $csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    & $csc /nologo /target:exe ("/out:" + (Join-Path $bin 'wsl.exe')) $source | Out-Null
    if ($LASTEXITCODE) { throw 'fake wsl.exe build failed' }

    # The synthetic bundle: this installer's scripts and small payload files.
    $bundle = Join-Path $root 'bundle'
    $payload = Join-Path $bundle 'payload'
    foreach ($dir in 'phone-entry', 'wsl', 'windows-phone', 'tray') { $null = New-Item -ItemType Directory -Force -Path (Join-Path $payload $dir) }
    foreach ($name in 'Install.ps1', 'Uninstall.ps1', 'Uninstall.cmd') { Copy-Item -LiteralPath (Join-Path $InstallerDir $name) -Destination $bundle }
    foreach ($file in Get-ChildItem -LiteralPath $InstallerDir -File | Where-Object { $_.Extension -in '.ps1', '.cmd' -and $_.Name -notmatch '^(Install|Uninstall|Build-WindowsInstaller)\.' }) {
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $payload 'phone-entry')
    }
    foreach ($name in 'install_headset_switch.ps1', 'headset_switch.ps1') {
        Copy-Item -LiteralPath (Join-Path $repo "tools\windows_phone\$name") -Destination (Join-Path $payload 'phone-entry')
    }
    foreach ($name in 'wsl-setup.sh', 'wsl-stop.sh', 'wsl-uninstall.sh') { Copy-Item -LiteralPath (Join-Path $InstallerDir $name) -Destination (Join-Path $payload 'wsl') }
    [IO.File]::WriteAllText((Join-Path $payload 'windows-phone\AppxManifest.xml'),
        '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"><Identity Name="DenwaMate.DeskCheck.NotRegistered" Publisher="CN=DeskCheck" Version="0.0.0.1" /></Package>')
    [IO.File]::WriteAllText((Join-Path $payload 'tray\DenwaMate.exe'), 'synthetic')
    $files = [ordered]@{}
    foreach ($file in Get-ChildItem -LiteralPath $payload -Recurse -File) {
        $files['payload/' + $file.FullName.Substring($payload.Length + 1).Replace('\', '/')] = Hash $file.FullName
    }
    [IO.File]::WriteAllText((Join-Path $bundle 'manifest.json'), ([ordered]@{ product = 'DenwaMate'; format = 1; commit = 'desk-check'; files = $files } | ConvertTo-Json -Depth 4))

    foreach ($case in @(@{ Name = 'an update started by DenwaMate.exe (DENWAMATE_GUI=1)'; Gui = '1' },
                        @{ Name = 'a run whose input is redirected and never answered'; Gui = $null })) {
        $dir = Join-Path $root ([guid]::NewGuid().ToString('N'))
        # Windows resolves the known folders (LocalApplicationData, Programs) from
        # USERPROFILE; a missing one makes PowerShell write its module cache to
        # the working directory. Create them, and run in the temporary folder.
        $home_ = Join-Path $dir 'home'; $local = Join-Path $home_ 'AppData\Local'
        $null = New-Item -ItemType Directory -Path $local, (Join-Path $home_ 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs')
        $info = New-Object Diagnostics.ProcessStartInfo((Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'),
            ('-NoProfile -ExecutionPolicy Bypass -File "{0}" -InstallRoot "{1}" -Distro FakeDistro -Port 18775 -NoShortcuts -ShortcutDirectory "{2}"' -f (Join-Path $bundle 'Install.ps1'), (Join-Path $dir 'app'), (Join-Path $dir 'shortcuts')))
        $info.UseShellExecute = $false; $info.CreateNoWindow = $true; $info.WorkingDirectory = $dir
        $info.RedirectStandardInput = $true; $info.RedirectStandardOutput = $true; $info.RedirectStandardError = $true
        $info.StandardOutputEncoding = New-Object Text.UTF8Encoding $false
        $info.EnvironmentVariables['PATH'] = $bin + ';' + $env:PATH
        $info.EnvironmentVariables['USERPROFILE'] = $home_
        $info.EnvironmentVariables['LOCALAPPDATA'] = $local
        $info.EnvironmentVariables['FAKE_WSL_LOG'] = Join-Path $dir 'wsl.log'
        $info.EnvironmentVariables.Remove('PSModulePath')
        if ($case.Gui) { $info.EnvironmentVariables['DENWAMATE_GUI'] = $case.Gui } else { $info.EnvironmentVariables.Remove('DENWAMATE_GUI') }
        $started = Get-Date
        $child = [Diagnostics.Process]::Start($info)
        $out = $child.StandardOutput.ReadToEndAsync(); $err = $child.StandardError.ReadToEndAsync()
        $ended = $child.WaitForExit($TimeoutSeconds * 1000)
        if (!$ended) { & taskkill.exe /PID $child.Id /T /F 2>&1 | Out-Null; $null = $child.WaitForExit(10000) }
        $child.StandardInput.Close()
        $seconds = [int]((Get-Date) - $started).TotalSeconds
        Ok $ended "$($case.Name): the installer finished without waiting ($seconds s, limit $TimeoutSeconds s)"
        if ($ended) {
            Ok ($child.ExitCode -eq 0 -and (Test-Path -LiteralPath (Join-Path $dir 'app\install.json'))) ("$($case.Name): installed (exit $($child.ExitCode))" + $(if ($child.ExitCode) { "`n" + (($out.Result + $err.Result) -split "`n" | Select-Object -Last 6) -join "`n" } else { "" }))
            # ASCII markers only: the child's console code page decides how its Japanese text is encoded.
            Ok ($out.Result.Length -gt 0 -and $out.Result -notmatch '@@ASK' -and $out.Result -notmatch '\[y/N\]') "$($case.Name): no question was asked"
        }
        $log = if (Test-Path -LiteralPath (Join-Path $dir 'wsl.log')) { [IO.File]::ReadAllText((Join-Path $dir 'wsl.log')) } else { '' }
        Ok (!(Test-Path -LiteralPath (Join-Path $home_ '.wslconfig')) -and $log -notmatch '--shutdown' -and
            !(Test-Path -LiteralPath (Join-Path $local 'DenwaMate\fixed-line-network.json'))) "$($case.Name): nothing of the network was changed"
    }
    Ok (!(Test-Path -LiteralPath (Join-Path $repo 'Microsoft')) -and !(Test-Path -LiteralPath (Join-Path (Get-Location).Path 'Microsoft\Windows\PowerShell'))) 'nothing was written into the repository or the current folder'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:failures) { Write-Output "FAIL: $script:failures unattended install checks"; exit 1 }
Write-Output 'PASS: unattended install checks (fake wsl.exe and HOME)'
exit 0