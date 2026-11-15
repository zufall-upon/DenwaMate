param([Parameter(Mandatory=$true)][string]$Archive)
$ErrorActionPreference = 'Stop'
$destination = Join-Path $env:RUNNER_TEMP ('denwamate entrance ' + [guid]::NewGuid().ToString())
$global:Calls = [System.Collections.Generic.List[object]]::new()
$global:FailLookup = $false
function global:wsl.exe {
    $null = $global:Calls.Add([string[]]$args)
    if ($args[0] -ne '--distribution' -or $args[1] -ne 'Synthetic WSL name' -or $args[2] -ne '--exec') {
        throw 'Unexpected WSL arguments'
    }
    if ($args[3] -eq 'wslpath') {
        if ($global:FailLookup) { $global:LASTEXITCODE = 1; return }
        $global:LASTEXITCODE = 0
        return '/mnt/c/Package With Spaces/DenwaMate'
    }
    if ($args[3] -ne 'env' -or $args[4] -ne 'DENWAMATE_REQUIRE_WSL2=1' -or $args[5] -ne 'sh') {
        throw 'Unsafe or unexpected WSL invocation'
    }
    $global:LASTEXITCODE = 0
}
try {
    Expand-Archive -LiteralPath $Archive -DestinationPath $destination
    $package = Join-Path $destination 'DenwaMate'
    foreach ($action in @('install', 'start', 'uninstall')) {
        $global:Calls.Clear()
        $entry = $action.Substring(0,1).ToUpperInvariant() + $action.Substring(1) + '.ps1'
        & (Join-Path $package $entry) -Distribution 'Synthetic WSL name'
        if ($LASTEXITCODE -ne 0 -or $global:Calls.Count -ne 2 -or
            $global:Calls[1][6] -ne "/mnt/c/Package With Spaces/DenwaMate/$action.sh") {
            throw "Incorrect $action bridge"
        }
    }
    $global:Calls.Clear()
    $global:FailLookup = $true
    try {
        & (Join-Path $package 'Uninstall.ps1') -Distribution 'Synthetic WSL name'
        if ($LASTEXITCODE -eq 0) { throw 'Failed lookup returned success' }
    } catch {
        if ($global:Calls.Count -ne 1) { throw }
    }
    if ($global:Calls.Count -ne 1) { throw 'Failure launched an action' }
    # The expected failed lookup leaves LASTEXITCODE set for the CI shell.
    $global:LASTEXITCODE = 0
    Write-Host 'Windows PowerShell bridges: simulated WSL command only; real WSL2 is not tested.'
} finally {
    Remove-Item -LiteralPath $destination -Recurse -Force -ErrorAction SilentlyContinue
}
