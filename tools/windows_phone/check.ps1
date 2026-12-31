# Desk checks for the Windows phone worker and WSL reception.
# No phone, registration, package activation, paid API or real device is used.
# Passing these checks is NOT evidence that a real call works; they only find
# protocol/lifecycle problems before a limited real-hardware test.
$ErrorActionPreference = 'Stop'
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$env:PATH = (Split-Path $locator) + ';' + $env:PATH
$install = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$install) { throw 'MSVC x64 build tools are required' }
$envScript = Join-Path $install 'VC\Auxiliary\Build\vcvars64.bat'
$outDir = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-phone-desk-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $outDir
$before = Get-Location
$passed = $false
try {
    Set-Location -LiteralPath $outDir
    foreach ($name in 'media_selftest', 'lifecycle_peer') {
        $src = Join-Path $PSScriptRoot "$name.cpp"
        & cmd.exe /d /c "call `"$envScript`" >nul && cl /nologo /std:c++17 /EHsc /W4 /WX /utf-8 /O2 /MT /DWIN32_LEAN_AND_MEAN /DNOMINMAX /I`"$PSScriptRoot`" `"$src`" /Fe:$name.exe /link /INCREMENTAL:NO windowsapp.lib OneCore.lib crypt32.lib setupapi.lib ksuser.lib user32.lib"
        if ($LASTEXITCODE) { throw "$name build failed" }
    }
    # The headset switch and installer scripts run under Windows PowerShell 5.1;
    # parse them there (Japanese text needs the files' byte order mark).
    foreach ($name in 'headset_switch.ps1', 'install_headset_switch.ps1', '..\..\installer\windows\PhoneWorker.ps1',
            '..\..\installer\windows\Enable-PhoneReception.ps1', '..\..\installer\windows\Install.ps1',
            '..\..\installer\windows\Uninstall.ps1', 'check_worker_update.ps1', '..\windows_update\check_update.ps1', '..\windows_tray\build_tray.ps1',
            '..\windows_tray\check_notice.ps1', '..\..\installer\windows\FixedLineNetwork.ps1', 'check_fixed_line_network.ps1',
            '..\..\installer\windows\Enable-FixedLine.ps1', 'check_install_unattended.ps1', 'check_headset_renewal.ps1') {
        $path = (Join-Path $PSScriptRoot $name).Replace("'", "''")
        & powershell.exe -NoProfile -NonInteractive -Command "`$e=`$null; [void][Management.Automation.Language.Parser]::ParseFile('$path',[ref]`$null,[ref]`$e); if (`$e) { `$e | ForEach-Object { `$_.Message }; exit 1 }"
        if ($LASTEXITCODE) { throw "$name does not parse in Windows PowerShell" }
    }
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'check_worker_update.ps1') | Select-String '^(ok|FAIL|PASS)' | ForEach-Object { $_.Line }
    if ($LASTEXITCODE) { throw 'worker update checks failed' }
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot '..\windows_update\check_update.ps1') | Select-String '^(ok|FAIL|PASS)' | ForEach-Object { $_.Line }
    if ($LASTEXITCODE) { throw 'update launcher checks failed' }
    # Fixed line: .wslconfig and firewall rules with a fake HOME and fake commands.
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'check_fixed_line_network.ps1') | Select-String '^(FAIL|PASS)' | ForEach-Object { $_.Line }
    if ($LASTEXITCODE) { throw 'fixed-line network checks failed' }
    # The installer never waits for an answer nobody can give (an update).
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'check_install_unattended.ps1') | Select-String '^(ok|FAIL|PASS)' | ForEach-Object { $_.Line }
    if ($LASTEXITCODE) { throw 'unattended install checks failed' }
    # Renewing an outdated headset registration with synthetic devices and folders.
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'check_headset_renewal.ps1') | Select-String '^(FAIL|PASS)' | ForEach-Object { $_.Line }
    if ($LASTEXITCODE) { throw 'headset renewal checks failed' }
    # The windowless programs: the tray application builds, and both it and the
    # phone worker are GUI subsystem images (no console window on start).
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot '..\windows_tray\build_tray.ps1') -OutputDirectory (Join-Path $outDir 'tray')
    if ($LASTEXITCODE) { throw 'tray application build failed' }
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build_package.ps1') -OutputDirectory (Join-Path $outDir 'worker') | Select-Object -Last 1
    if ($LASTEXITCODE) { throw 'phone worker build failed' }
    foreach ($image in 'tray\DenwaMate.exe', 'worker\inspect.exe') {
        $bytes = [IO.File]::ReadAllBytes((Join-Path $outDir $image))
        $subsystem = [BitConverter]::ToUInt16($bytes, [BitConverter]::ToInt32($bytes, 60) + 92)
        if ($subsystem -ne 2) { throw "$image is not a windowless program (subsystem $subsystem)" }
        Write-Output "ok    $image is a GUI subsystem program"
    }
    & '.\media_selftest.exe'
    if ($LASTEXITCODE) { throw 'media self-test failed' }
    # A failed reception never ends a call; only the played closing may.
    & '.\lifecycle_peer.exe' closing-desk
    if ($LASTEXITCODE) { throw 'closing desk check failed' }
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot '..\windows_tray\check_notice.ps1') -Tray (Join-Path $outDir 'tray\DenwaMate.exe')
    if ($LASTEXITCODE) { throw 'tray notification check failed' }
    # Prefer the test distribution; its installed runtime is only read, and every
    # run uses a new temporary private directory.
    $env:WSL_UTF8 = '1'
    $distros = @(& wsl.exe -l -q | ForEach-Object { ([string]$_).Trim([char]0, ' ') })
    if ($distros -contains 'DenwaMate-TestEnv') { $wsl = @('-d', 'DenwaMate-TestEnv', '--exec') }
    else { $wsl = @('-d', 'DenwaMate-Ubuntu-26.04', '-u', 'user', '--exec') }
    Write-Output "WSL for desk checks: $($wsl[1])"
    $srcDir = & wsl.exe @wsl wslpath -u ($PSScriptRoot.Replace('\','/'))
    if ($LASTEXITCODE -or !$srcDir) { throw 'check source path unavailable' }
    $binDir = & wsl.exe @wsl wslpath -u ($outDir.Replace('\','/'))
    if ($LASTEXITCODE -or !$binDir) { throw 'check executable path unavailable' }
    $script = @'
set -eu
umask 077
b=$HOME/_temp/DenwaMate
[ -d "$b/.sortie-env/runtime" ] || b=$HOME/.local/share/denwamate/private
[ -d "$b/.sortie-env/runtime" ] || { echo "no prepared runtime in this distribution" >&2; exit 1; }
mkdir -p "$HOME/_temp"
# Without a C compiler, use the installed bridge; poc_server accepts it only
# when it was built from this exact src/main.rs.
command -v cc >/dev/null || export DENWAMATE_BRIDGE="$HOME/.local/share/denwamate/app/.denwamate/bridge"
export DENWAMATE_RUNTIME="$b/.sortie-env/runtime" PYTHONPATH="$1/..:$1" PYTHONDONTWRITEBYTECODE=1
# Desk checks must never switch the real headset.
export DENWAMATE_HEADSET_SWITCH=0
py="$b/.sortie-env/python/bin/python"
exe="$2/lifecycle_peer.exe"
run() {
    t=$(mktemp -d "$HOME/_temp/phone-desk.XXXXXXXX"); mkdir "$t/runs" "$t/logs"
    if DENWAMATE_PRIVATE="$t" "$py" -B "$@" >"$t/out" 2>&1; then rc=0; else rc=$?; fi
    grep -v '"incoming-ready"' "$t/out" | tail -3
    if [ "$rc" -ne 0 ]; then
        echo "FAILED ($rc): $*; full log: $t/out" >&2
        exit "$rc"
    fi
    rm -rf -- "$t"
}
run "$1/check_headset_switch.py"
run "$1/check_peer.py"
run "$1/check_exchange.py" "$exe"
run "$1/check_clock_slew.py" "$exe"
run "$1/check_reception.py" "$exe" --selection --production --answer-wait=3
run "$1/check_reception.py" "$exe" --selection --production --answer-wait=3 --long
run "$1/check_reception.py" "$exe" --selection --production --answer-wait=3 --remote-end
run "$1/check_reception.py" "$exe" --selection --production --answer-wait=3 --remote-end --proxy --reconnect
run "$1/check_reception.py" "$exe" --selection --production --stop-unconfirmed
run "$1/check_reception.py" "$exe" --ai-error
echo 'PASS: desk checks (synthetic worker; not real-call evidence)'
'@
    # Run from a file: Windows PowerShell 5.1 loses the quotes of a script
    # passed as a native argument.
    [IO.File]::WriteAllText((Join-Path $outDir 'desk.sh'), $script.Replace("`r",'') + "`n")
    & wsl.exe @wsl bash ($binDir.Trim() + '/desk.sh') $srcDir.Trim() $binDir.Trim()
    if ($LASTEXITCODE) { throw 'desk checks failed' }
    $passed = $true
} finally {
    Set-Location -LiteralPath $before.Path
    if ($passed) {
        Remove-Item -LiteralPath $outDir -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        Write-Warning "Desk build artifacts retained: $outDir"
    }
}
