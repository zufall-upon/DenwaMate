# Desk check of replacing an older phone worker registration. The Appx, process
# and WSL commands are replaced by functions over a synthetic state: nothing on
# this PC is registered, removed or stopped. Runs in Windows PowerShell 5.1.
# It is NOT evidence that a real registration or call works.
param([string]$InstallerDirectory = (Join-Path $PSScriptRoot '..\..\installer\windows'))
$ErrorActionPreference = 'Stop'
$installer = [IO.Path]::GetFullPath($InstallerDirectory)
$work = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-worker-update-' + [guid]::NewGuid().ToString('N'))
$workerFiles = 'AppxManifest.xml', 'inspect.exe', 'inspect.exe.manifest', 'NormalRelay.dll',
    'Assets\Logo150.png', 'Assets\Logo44.png', 'Assets\StoreLogo.png', 'Assets\reception-closing.wav'
$manifestText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'AppxManifest.xml'))

# One shared table: the entry script runs in its own script scope.
$Fake = @{}

function Get-AppxPackage { [CmdletBinding()] param([string]$Name)
    $Fake.packages | Where-Object { $_.Name -eq $Name }
}
function Remove-AppxPackage { [CmdletBinding()] param([string]$Package, [switch]$PreserveApplicationData)
    $found = @($Fake.packages | Where-Object { $_.PackageFullName -eq $Package })
    if ($found.Count -ne 1) { throw 'synthetic: no such package' }
    $Fake.log += 'remove ' + (Split-Path -Leaf $found[0].InstallLocation) + $(if ($PreserveApplicationData) { ' keep-data' })
    $Fake.packages = @($Fake.packages | Where-Object { $_.PackageFullName -ne $Package })
}
function Add-AppxPackage { [CmdletBinding()] param([switch]$Register, [Parameter(Position=0)][string]$Path)
    $location = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $location
    $Fake.log += 'add ' + $leaf
    if ($Fake.failAdd -contains $leaf) { throw 'synthetic registration failure' }
    $Fake.packages = @($Fake.packages) + (New-Package $location)
}
function Get-CimInstance { [CmdletBinding()] param([string]$ClassName, [string]$Filter)
    $Fake.processes
}
function wsl.exe {
    $global:LASTEXITCODE = 0
    if ($Fake.wslFails) { $global:LASTEXITCODE = 1; return }
    if ($args -contains '--running') { return $Fake.running }
    if ($args -contains '-l') { return 'Synthetic-A', 'Synthetic-B' }
    $Fake.probed += [string]$args[1]
    return $Fake.consoleLines
}
function Read-Host { param($Prompt)
    $Fake.questions++
    if ($Fake.startWhileAsked) { $Fake.consoleLines = 'python -B /x/app/tools/poc_server.py'; $Fake.running = 'Synthetic-A' }
    return $Fake.answer
}
function Start-Process { throw 'synthetic: nothing may be started' }

foreach ($name in 'Get-AppxPackage', 'Remove-AppxPackage', 'Add-AppxPackage', 'Get-CimInstance', 'wsl.exe', 'Read-Host') {
    if ((Get-Command $name).CommandType -ne 'Function') { throw "$name is not replaced; refusing to run" }
}

function New-Package([string]$location, [string]$version = '0.0.1.0', [string]$publisher = 'CN=DenwaMate Local Probe') {
    [pscustomobject]@{ Name = 'DenwaMate.NativeCallProbe.IncomingAO'; Publisher = $publisher; Version = $version
        InstallLocation = $location; IsDevelopmentMode = $true; Status = 'Ok'
        PackageFullName = 'synthetic_' + (Split-Path -Leaf $location) }
}
function New-WorkerFolder([string]$path, [string]$content) {
    $null = New-Item -ItemType Directory -Force -Path (Join-Path $path 'Assets')
    foreach ($file in $workerFiles) { [IO.File]::WriteAllText((Join-Path $path $file), "$content $file") }
    [IO.File]::WriteAllText((Join-Path $path 'AppxManifest.xml'), $manifestText)
}
# A fresh installation folder and an older registration elsewhere.
function Reset-State {
    $script:case++
    $base = Join-Path $work "case$($script:case)"
    $Fake.root = Join-Path $base 'app'
    $Fake.newFolder = Join-Path $Fake.root 'windows-phone'
    $Fake.oldFolder = Join-Path $base 'normal-old'
    New-WorkerFolder $Fake.newFolder 'new'
    New-WorkerFolder $Fake.oldFolder 'old'
    $Fake.packages = @(New-Package $Fake.oldFolder)
    $Fake.log = @(); $Fake.probed = @(); $Fake.processes = @(); $Fake.running = @(); $Fake.consoleLines = @()
    $Fake.failAdd = @(); $Fake.wslFails = $false; $Fake.startWhileAsked = $false
    $Fake.questions = 0; $Fake.answer = 'yes'
    $Fake.receipt = [pscustomobject]@{ phone_worker_registered = $false; phone_package_name = $null }
}
function Invoke-Register {
    Register-DenwaMatePhoneWorker -Receipt $Fake.receipt -InstallRoot $Fake.root -DeveloperMode On -NoSettings
}
function Assert([bool]$condition, [string]$what) { if (!$condition) { throw $what } }
function Assert-Log([string[]]$expected) {
    Assert (($Fake.log -join ', ') -ceq ($expected -join ', ')) "commands were [$($Fake.log -join ', ')], expected [$($expected -join ', ')]"
}
function Assert-Registered([string]$folder) {
    Assert ($Fake.packages.Count -eq 1 -and $Fake.packages[0].InstallLocation -eq $folder) "registration is not at $folder"
}
function Check([string]$title, [scriptblock]$body) {
    try {
        Reset-State
        . $body
        Write-Host "ok    $title"
    } catch {
        $script:failed += $title
        Write-Host "FAIL  $title : $($_.Exception.Message)"
    }
}

$script:case = 0
$script:failed = @()
try {
    . (Join-Path $installer 'PhoneWorker.ps1')

    Check 'a: older files with the same version are detected and replaced after one yes' {
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert ($Fake.questions -eq 1) "questions $($Fake.questions)"
        Assert $Fake.receipt.phone_worker_registered 'receipt not recorded'
        Assert-Registered $Fake.newFolder
    }
    Check 'a: another version alone is detected' {
        New-WorkerFolder $Fake.oldFolder 'new'
        $Fake.packages = @(New-Package $Fake.oldFolder '0.0.0.9')
        [IO.File]::WriteAllText((Join-Path $Fake.oldFolder 'AppxManifest.xml'), $manifestText.Replace('Version="0.0.1.0"', 'Version="0.0.0.9"'))
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert-Registered $Fake.newFolder
    }
    Check 'b: the old registration is removed (keeping its data), then the new one added' {
        $null = Invoke-Register
        Assert-Log 'remove normal-old keep-data', 'add windows-phone'
    }
    Check 'c: a failed registration registers the old manifest again' {
        $Fake.failAdd = @('windows-phone')
        $result = Invoke-Register
        Assert-Log 'remove normal-old keep-data', 'add windows-phone', 'add normal-old'
        Assert ($result -eq 'restored') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim the worker'
        Assert-Registered $Fake.oldFolder
    }
    Check 'c: a failed restore is reported as such' {
        $Fake.failAdd = @('windows-phone', 'normal-old')
        $result = Invoke-Register
        Assert ($result -eq 'restore-failed') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim the worker'
    }
    Check 'd: a running phone worker prevents the replacement' {
        $Fake.processes = @([pscustomobject]@{ ProcessId = 1; ExecutablePath = (Join-Path $Fake.oldFolder 'inspect.exe') })
        $result = Invoke-Register
        Assert ($result -eq 'running') "result $result"
        Assert ($Fake.questions -eq 0) 'asked while running'
        Assert-Log @()
    }
    Check 'd: a running DenwaMate console prevents the replacement' {
        $Fake.running = 'Synthetic-B'
        $Fake.consoleLines = 'ps -eo args', '/p/python -B /home/u/app/tools/windows_launcher.py --port 8775'
        $result = Invoke-Register
        Assert ($result -eq 'running') "result $result"
        Assert (($Fake.probed -join ',') -eq 'Synthetic-B') "probed $($Fake.probed -join ',')"
        Assert-Log @()
    }
    Check 'd: reception started while the question was open prevents the replacement' {
        $Fake.startWhileAsked = $true
        $result = Invoke-Register
        Assert ($result -eq 'running') "result $result"
        Assert-Log @()
    }
    Check 'd: a state that cannot be checked prevents the replacement' {
        $Fake.wslFails = $true
        $result = Invoke-Register
        Assert ($result -eq 'running') "result $result"
        Assert-Log @()
    }
    Check 'unrelated processes do not block; stopped distributions are not probed' {
        $Fake.processes = @([pscustomobject]@{ ProcessId = 2; ExecutablePath = 'C:\other\inspect.exe' })
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert (!$Fake.probed.Count) 'probed a stopped distribution'
    }
    Check 'nothing is removed when the old manifest is gone' {
        Remove-Item -LiteralPath (Join-Path $Fake.oldFolder 'AppxManifest.xml')
        $result = Invoke-Register
        Assert ($result -eq 'unrestorable') "result $result"
        Assert-Log @()
    }
    Check 'nothing is removed when the old executable is gone' {
        Remove-Item -LiteralPath (Join-Path $Fake.oldFolder 'inspect.exe')
        $result = Invoke-Register
        Assert ($result -eq 'unrestorable') "result $result"
        Assert-Log @()
    }
    Check 'an answer other than yes changes nothing' {
        $Fake.answer = 'y'
        $result = Invoke-Register
        Assert ($result -eq 'declined') "result $result"
        Assert-Log @()
    }
    Check 'an identical worker elsewhere is used as it is' {
        New-WorkerFolder $Fake.oldFolder 'new'
        $result = Invoke-Register
        Assert ($result -eq 'current-elsewhere') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim another folder'
        Assert-Log @()
    }
    Check 'another publisher is left alone' {
        $Fake.packages = @(New-Package $Fake.oldFolder '0.0.1.0' 'CN=Someone Else')
        $result = Invoke-Register
        Assert ($result -eq 'elsewhere') "result $result"
        Assert-Log @()
    }
    Check 'a first registration only adds' {
        $Fake.packages = @()
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert-Log 'add windows-phone'
    }

    function Initialize-Entry {
        foreach ($name in 'PhoneWorker.ps1', 'Enable-PhoneReception.ps1') { Copy-Item -LiteralPath (Join-Path $installer $name) -Destination $Fake.root }
        $record = @{ product = 'DenwaMate'; format = 1; install_id = 'synthetic'; install_root = $Fake.root
            headset_switch = $false; headset_switch_installed = $false; phone_worker_registered = $false; phone_package_name = $null }
        [IO.File]::WriteAllText((Join-Path $Fake.root 'install.json'), ($record | ConvertTo-Json))
    }
    function Invoke-StartCheck {
        $global:LASTEXITCODE = 0
        & (Join-Path $Fake.root 'Enable-PhoneReception.ps1') -OnlyIfOutdated -DeveloperMode On -NoSettings | Out-Null
        return $global:LASTEXITCODE
    }
    Check 'start check: without an older worker nothing is asked or registered' {
        Initialize-Entry
        $Fake.packages = @()
        $code = Invoke-StartCheck
        Assert ($code -eq 0) "exit $code"
        Assert ($Fake.questions -eq 0) 'asked'
        Assert-Log @()
    }
    Check 'start check: an older worker is replaced and recorded for the uninstaller' {
        Initialize-Entry
        $code = Invoke-StartCheck
        Assert ($code -eq 0) "exit $code"
        Assert-Log 'remove normal-old keep-data', 'add windows-phone'
        $record = Get-Content -LiteralPath (Join-Path $Fake.root 'install.json') -Raw | ConvertFrom-Json
        Assert ([bool]$record.phone_worker_registered) 'install.json not updated'
    }
    Check 'start check: a failed replacement ends with exit 5 and the old worker' {
        Initialize-Entry
        $Fake.failAdd = @('windows-phone')
        $code = Invoke-StartCheck
        Assert ($code -eq 5) "exit $code"
        Assert-Registered $Fake.oldFolder
    }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:failed.Count) { Write-Host "FAILED: $($script:failed.Count) of $($script:case) checks"; exit 1 }
Write-Host "PASS: $($script:case) worker update checks (synthetic registration; not real-registration evidence)"
exit 0
