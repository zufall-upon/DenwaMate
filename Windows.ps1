param(
    [Parameter(Mandatory=$true)][string]$Distribution,
    [Parameter(Mandatory=$true)][ValidateSet('install','start','uninstall')][string]$Action
)
$ErrorActionPreference = 'Stop'
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Error 'WSL is not available. Prepare an Ubuntu 26.04 amd64 WSL2 distribution first; no changes were made.'
    exit 1
}
$linuxRoot = & wsl.exe --distribution $Distribution --exec wslpath -a $PSScriptRoot
if ($LASTEXITCODE -ne 0 -or -not $linuxRoot) {
    Write-Error 'Cannot access this package from the selected WSL distribution.'
    exit 1
}
$linuxRoot = ($linuxRoot | Select-Object -Last 1).Trim()
& wsl.exe --distribution $Distribution --exec env DENWAMATE_REQUIRE_WSL2=1 sh "$linuxRoot/$Action.sh"
exit $LASTEXITCODE
