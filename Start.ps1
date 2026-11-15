param([Parameter(Mandatory=$true)][string]$Distribution)
& "$PSScriptRoot\Windows.ps1" -Distribution $Distribution -Action start
exit $LASTEXITCODE
