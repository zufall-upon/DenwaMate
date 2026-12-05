# Desk check of replacing an older phone worker registration. The Appx, process
# and WSL commands are replaced by functions over a synthetic state: nothing on
# this PC is registered, removed or stopped. Runs in Windows PowerShell 5.1.
# It is NOT evidence that a real registration or call works.
param([string]$InstallerDirectory = (Join-Path $PSScriptRoot '..\..\installer\windows'))
$ErrorActionPreference = 'Stop'
$installer = [IO.Path]::GetFullPath($InstallerDirectory)
$work = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-worker-update-' + [guid]::NewGuid().ToString('N'))
# The registration folders (under %LOCALAPPDATA%\DenwaMate\PhoneWorker) go to the work folder.
$localAppData = $env:LOCALAPPDATA
$env:LOCALAPPDATA = Join-Path $work 'LocalAppData'
$workerFiles = 'AppxManifest.xml', 'inspect.exe', 'inspect.exe.manifest', 'NormalRelay.dll',
    'Assets\Logo150.png', 'Assets\Logo44.png', 'Assets\StoreLogo.png', 'Assets\reception-closing.wav'
$manifestText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'AppxManifest.xml'))
$currentVersion = ([xml]$manifestText).Package.Identity.Version
$oldVersion = '0.0.0.9'
$env:DENWAMATE_GUI = $null
function Get-ManifestText([string]$version) { $manifestText.Replace("Version=`"$currentVersion`"", "Version=`"$version`"") }

# One shared table: the entry script runs in its own script scope.
$Fake = @{}

function Get-AppxPackage { [CmdletBinding()] param([string]$Name)
    $Fake.packages | Where-Object { $_.Name -eq $Name }
}
# 'store' is this version's registration folder; other folders by their name.
function Get-Label([string]$location) {
    if ($Fake.newFolder -and $location -and [IO.Path]::GetFullPath($location).TrimEnd('\') -eq [IO.Path]::GetFullPath($Fake.newFolder).TrimEnd('\')) { return 'store' }
    return (Split-Path -Leaf $location)
}
function Remove-AppxPackage { [CmdletBinding()] param([string]$Package, [switch]$PreserveApplicationData)
    $found = @($Fake.packages | Where-Object { $_.PackageFullName -eq $Package })
    if ($found.Count -ne 1) { throw 'synthetic: no such package' }
    $Fake.log += 'remove ' + (Get-Label $found[0].InstallLocation) + $(if ($PreserveApplicationData) { ' keep-data' })
    $Fake.packages = @($Fake.packages | Where-Object { $_.PackageFullName -ne $Package })
}
function Add-AppxPackage { [CmdletBinding()] param([switch]$Register, [Parameter(Position=0)][string]$Path)
    $location = Split-Path -Parent $Path
    $leaf = Get-Label $location
    $Fake.log += 'add ' + $leaf
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { throw "synthetic: no manifest to register at $Path" }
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

function New-Package([string]$location, [string]$version, [string]$publisher = 'CN=DenwaMate Local Probe') {
    if (!$version) {
        $path = Join-Path $location 'AppxManifest.xml'
        $version = if (Test-Path -LiteralPath $path) { ([xml][IO.File]::ReadAllText($path)).Package.Identity.Version } else { $currentVersion }
    }
    [pscustomobject]@{ Name = 'DenwaMate.NativeCallProbe.IncomingAO'; Publisher = $publisher; Version = $version
        InstallLocation = $location; IsDevelopmentMode = $true; Status = 'Ok'
        PackageFullName = 'synthetic_' + (Split-Path -Leaf $location) }
}
function New-WorkerFolder([string]$path, [string]$content, [string]$version = $currentVersion) {
    $null = New-Item -ItemType Directory -Force -Path (Join-Path $path 'Assets')
    foreach ($file in $workerFiles) { [IO.File]::WriteAllText((Join-Path $path $file), "$content $file") }
    [IO.File]::WriteAllText((Join-Path $path 'AppxManifest.xml'), (Get-ManifestText $version))
}
# A fresh installation folder and an older registration elsewhere.
function Reset-State {
    $script:case++
    $base = Join-Path $work "case$($script:case)"
    $Fake.root = Join-Path $base 'app'
    $Fake.source = Join-Path $Fake.root 'windows-phone'
    $Fake.oldFolder = Join-Path $base 'normal-old'
    New-WorkerFolder $Fake.source 'new'
    # Installers before v0.2.10 (checked with -InstallerDirectory) register the installation's own folder.
    $Fake.newFolder = $Fake.source
    if (Get-Command Get-DenwaMateWorkerFolder -ErrorAction SilentlyContinue) {
        $Fake.newFolder = Get-DenwaMateWorkerFolder $Fake.root
        if (Test-Path -LiteralPath $Fake.newFolder) { Remove-Item -LiteralPath $Fake.newFolder -Recurse -Force }
    }
    New-WorkerFolder $Fake.oldFolder 'old' $oldVersion
    $Fake.packages = @(New-Package $Fake.oldFolder)
    $Fake.log = @(); $Fake.probed = @(); $Fake.processes = @(); $Fake.running = @(); $Fake.consoleLines = @()
    $Fake.failAdd = @(); $Fake.wslFails = $false; $Fake.startWhileAsked = $false
    $Fake.questions = 0; $Fake.answer = 'yes'
    # The answer to the first registration offer is kept per user (LOCALAPPDATA).
    Remove-Item -LiteralPath (Join-Path $env:LOCALAPPDATA 'DenwaMate\phone-worker-offer.json') -Force -ErrorAction SilentlyContinue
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

    Check 'a: an older version is detected and replaced after one yes' {
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert ($Fake.questions -eq 1) "questions $($Fake.questions)"
        Assert $Fake.receipt.phone_worker_registered 'receipt not recorded'
        Assert-Registered $Fake.newFolder
    }
    Check 'a: another version alone is detected' {
        New-WorkerFolder $Fake.oldFolder 'new' $oldVersion
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert-Registered $Fake.newFolder
    }
    Check 'b: the old registration is removed (keeping its data), then the new one added' {
        $null = Invoke-Register
        Assert-Log 'remove normal-old keep-data', 'add store'
    }
    Check 'c: a failed registration registers the old manifest again' {
        $Fake.failAdd = @('store')
        $result = Invoke-Register
        Assert-Log 'remove normal-old keep-data', 'add store', 'add normal-old'
        Assert ($result -eq 'restored') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim the worker'
        Assert-Registered $Fake.oldFolder
    }
    Check 'c: a failed restore is reported as such' {
        $Fake.failAdd = @('store', 'normal-old')
        $result = Invoke-Register
        Assert ($result -eq 'restore-failed') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim the worker'
        Assert ($Fake.receipt.phone_worker_recovery.old_location -eq $Fake.oldFolder) 'recovery not recorded'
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
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $result = Invoke-Register
        Assert ($result -eq 'current-elsewhere') "result $result"
        Assert (!$Fake.receipt.phone_worker_registered) 'receipt must not claim another folder'
        Assert-Log @()
    }
    Check 'another publisher is left alone' {
        $Fake.packages = @(New-Package $Fake.oldFolder $oldVersion 'CN=Someone Else')
        $result = Invoke-Register
        Assert ($result -eq 'elsewhere') "result $result"
        Assert-Log @()
    }
    Check 'a first registration only adds' {
        $Fake.packages = @()
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert-Log 'add store'
    }

    Check 'a newer registration is never replaced by an older version' {
        New-WorkerFolder $Fake.oldFolder 'newer' '9.0.0.0'
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $text = (Invoke-Register *>&1 | Out-String -Width 4096)
        Assert ($text -match 'newer' -and $text -match '新しい版') "output $text"
        Assert ($Fake.questions -eq 0) 'asked'
        Assert-Log @()
    }
    Check 'the same version with other files is named as such and still needs one yes' {
        New-WorkerFolder $Fake.oldFolder 'other'
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $Fake.answer = 'no'
        $text = (Invoke-Register *>&1 | Out-String -Width 4096)
        Assert ($text -match '同じ版番号で中身が違う' -and $text -match 'declined') "output $text"
        Assert-Log @()
    }
    Check 'a registration of another installation is named' {
        $other = Join-Path (Split-Path -Parent $Fake.root) 'other-app'
        $Fake.oldFolder = Join-Path $other 'windows-phone'
        New-WorkerFolder $Fake.oldFolder 'old' $oldVersion
        [IO.File]::WriteAllText((Join-Path $other 'install.json'), '{"product":"DenwaMate"}')
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $Fake.answer = 'no'
        $text = (Invoke-Register *>&1 | Out-String -Width 4096)
        Assert ($text -match '別の導入先' -and $text.Contains($other)) "output $text"
        Assert-Log @()
    }
    Check 'a missing asset also makes the old worker unrestorable' {
        Remove-Item -LiteralPath (Join-Path $Fake.oldFolder 'Assets\Logo44.png')
        $result = Invoke-Register
        Assert ($result -eq 'unrestorable') "result $result"
        Assert-Log @()
    }
    Check 'the entry a person opens can replace a worker whose files are gone' {
        Remove-Item -LiteralPath (Join-Path $Fake.oldFolder 'inspect.exe')
        $result = Register-DenwaMatePhoneWorker -Receipt $Fake.receipt -InstallRoot $Fake.root -DeveloperMode On -NoSettings -AllowUnrestorable
        Assert ($result -eq 'registered') "result $result"
        Assert ($Fake.questions -eq 1) "questions $($Fake.questions)"
        Assert-Registered $Fake.newFolder
    }
    Check 'a reception started by a relative path also blocks the replacement' {
        $Fake.running = 'Synthetic-A'
        $Fake.consoleLines = 'python3 poc_server.py --port 8775'
        $result = Invoke-Register
        Assert ($result -eq 'running') "result $result"
        Assert-Log @()
    }

    function Initialize-Entry {
        foreach ($name in 'PhoneWorker.ps1', 'Enable-PhoneReception.ps1') { Copy-Item -LiteralPath (Join-Path $installer $name) -Destination $Fake.root }
        $record = @{ product = 'DenwaMate'; format = 1; install_id = 'synthetic'; install_root = $Fake.root
            headset_switch = $false; headset_switch_installed = $false; phone_worker_registered = $false; phone_package_name = $null }
        [IO.File]::WriteAllText((Join-Path $Fake.root 'install.json'), ($record | ConvertTo-Json))
    }
    function Invoke-StartCheck([string]$DeveloperMode = 'On') {
        $global:LASTEXITCODE = 0
        & (Join-Path $Fake.root 'Enable-PhoneReception.ps1') -OnlyIfOutdated -DeveloperMode $DeveloperMode -NoSettings | Out-Null
        return $global:LASTEXITCODE
    }
    function Invoke-Entry {
        $global:LASTEXITCODE = 0
        & (Join-Path $Fake.root 'Enable-PhoneReception.ps1') -DeveloperMode On -NoSettings | Out-Null
        return $global:LASTEXITCODE
    }
    function Read-Record { Get-Content -LiteralPath (Join-Path $Fake.root 'install.json') -Raw -Encoding UTF8 | ConvertFrom-Json }
    function Read-Offer {
        $path = Join-Path $env:LOCALAPPDATA 'DenwaMate\phone-worker-offer.json'
        if (!(Test-Path -LiteralPath $path)) { return $null }
        return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json).answer
    }
    Check 'start check: with no worker on this PC the first start offers it, and one yes registers it' {
        Initialize-Entry
        $Fake.packages = @()
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "exit $code questions $($Fake.questions)"
        Assert-Log 'add store'
        Assert-Registered $Fake.newFolder
        Assert ((Read-Record).phone_worker_registered) 'not recorded for the uninstaller'
        Assert ($null -eq (Read-Offer)) 'an answer was kept after registering'
    }
    Check 'start check: a declined offer starts DenwaMate and is not asked again, also after an update' {
        Initialize-Entry
        $Fake.packages = @()
        $Fake.answer = ''
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "exit $code questions $($Fake.questions)"
        Assert-Log @()
        Assert ((Read-Offer) -eq 'declined') "answer kept: $(Read-Offer)"
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "second start: exit $code questions $($Fake.questions)"
        # An update makes a new installation folder and install.json.
        $Fake.root = Join-Path (Split-Path -Parent $Fake.root) 'app-next'
        New-WorkerFolder (Join-Path $Fake.root 'windows-phone') 'new'
        Initialize-Entry
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "after an update: exit $code questions $($Fake.questions)"
        Assert-Log @()
        # The entry a person opens later still registers after one yes.
        $Fake.answer = 'yes'
        $code = Invoke-Entry
        Assert ($code -eq 0 -and $Fake.questions -eq 2) "entry: exit $code questions $($Fake.questions)"
        Assert-Log 'add store'
        Assert ($null -eq (Read-Offer)) 'the declined answer stayed after registering'
    }
    Check 'start check: developer mode off is guided once, and the offer returns once it is on' {
        Initialize-Entry
        $Fake.packages = @()
        $code = Invoke-StartCheck 'Off'
        Assert ($code -eq 2 -and $Fake.questions -eq 0) "exit $code questions $($Fake.questions)"
        Assert ((Read-Offer) -eq 'developer-mode-off') "answer kept: $(Read-Offer)"
        $code = Invoke-StartCheck 'Off'
        Assert ($code -eq 0 -and $Fake.questions -eq 0) "second start: exit $code questions $($Fake.questions)"
        $code = Invoke-StartCheck 'On'
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "developer mode on: exit $code questions $($Fake.questions)"
        Assert-Log 'add store'
    }
    Check 'start check: an older worker is replaced and recorded for the uninstaller' {
        Initialize-Entry
        $code = Invoke-StartCheck
        Assert ($code -eq 0) "exit $code"
        Assert-Log 'remove normal-old keep-data', 'add store'
        $record = Get-Content -LiteralPath (Join-Path $Fake.root 'install.json') -Raw | ConvertFrom-Json
        Assert ([bool]$record.phone_worker_registered) 'install.json not updated'
    }
    Check 'start check: a failed replacement ends with exit 5 and the old worker' {
        Initialize-Entry
        $Fake.failAdd = @('store')
        $code = Invoke-StartCheck
        Assert ($code -eq 5) "exit $code"
        Assert-Registered $Fake.oldFolder
    }
    function Read-Record { Get-Content -LiteralPath (Join-Path $Fake.root 'install.json') -Raw -Encoding UTF8 | ConvertFrom-Json }
    Check 'start check: no worker left stops with exit 6 and the next start guides again' {
        Initialize-Entry
        $Fake.failAdd = @('store', 'normal-old')
        $code = Invoke-StartCheck
        Assert ($code -eq 6) "exit $code"
        Assert ($Fake.packages.Count -eq 0) 'a worker is still registered'
        Assert ((Read-Record).phone_worker_recovery.old_location -eq $Fake.oldFolder) 'recovery not saved'
        # Next start, still failing: stop again.
        $Fake.log = @()
        $code = Invoke-StartCheck
        Assert ($code -eq 6) "second exit $code"
        # Declined: start, and ask again later.
        $Fake.answer = 'no'; $Fake.questions = 0
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "declined exit $code"
        Assert ($null -ne (Read-Record).phone_worker_recovery) 'recovery forgotten'
        # Registration works again.
        $Fake.answer = 'yes'; $Fake.failAdd = @()
        $code = Invoke-StartCheck
        Assert ($code -eq 0) "recovered exit $code"
        Assert-Registered $Fake.newFolder
        $record = Read-Record
        Assert ($null -eq $record.phone_worker_recovery -and $record.phone_worker_registered) 'record not updated'
    }
    Check 'start check: the same version with other files is reported, never offered' {
        Initialize-Entry
        New-WorkerFolder $Fake.oldFolder 'other'
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 0) "exit $code questions $($Fake.questions)"
        Assert-Log @()
    }
    Check 'start check: a newer registration is never offered' {
        Initialize-Entry
        New-WorkerFolder $Fake.oldFolder 'newer' '9.0.0.0'
        $Fake.packages = @(New-Package $Fake.oldFolder)
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 0) "exit $code questions $($Fake.questions)"
        Assert-Log @()
    }
    Check 'uninstall: a registration without a location is skipped, another place is left' {
        foreach ($name in 'PhoneWorker.ps1', 'Uninstall.ps1') { Copy-Item -LiteralPath (Join-Path $installer $name) -Destination $Fake.root }
        $record = @{ product = 'DenwaMate'; format = 1; install_id = 'synthetic'; install_root = $Fake.root; port = 1
            distro = 'Synthetic-A'; wsl_app = '/x/app'; wsl_private = '/x/private'; wsl_scripts = '/x/wsl'
            headset_switch_installed = $false; phone_worker_registered = $true; phone_package_name = 'DenwaMate.NativeCallProbe.IncomingAO'
            files = @((Join-Path $Fake.root 'PhoneWorker.ps1'), (Join-Path $Fake.root 'Uninstall.ps1'), (Join-Path $Fake.root 'install.json'))
            shortcuts = @(); shortcut_directory = $null }
        [IO.File]::WriteAllText((Join-Path $Fake.root 'install.json'), ($record | ConvertTo-Json))
        $null = New-Item -ItemType Directory -Path (Join-Path $Fake.root 'logs')
        [IO.File]::WriteAllText((Join-Path $Fake.root 'logs\denwamate.log'), 'x')
        $blank = New-Package $Fake.oldFolder; $blank.InstallLocation = ''; $blank.PackageFullName = 'synthetic_blank'
        $Fake.packages = @($blank, (New-Package $Fake.oldFolder), (New-Package $Fake.newFolder))
        $global:LASTEXITCODE = 0
        & (Join-Path $Fake.root 'Uninstall.ps1') | Out-Null
        Assert ($global:LASTEXITCODE -eq 0) "exit $($global:LASTEXITCODE)"
        Assert-Log 'remove store keep-data'
        Assert (!(Test-Path -LiteralPath (Join-Path $Fake.root 'logs'))) 'logs left'
    }
    # Updates (v0.2.10): the registration folder is outside the installation.
    function Initialize-Removable([string]$root, [string[]]$extraFiles = @()) {
        foreach ($name in 'PhoneWorker.ps1', 'Uninstall.ps1') { Copy-Item -LiteralPath (Join-Path $installer $name) -Destination $root }
        $record = @{ product = 'DenwaMate'; format = 1; install_id = 'synthetic'; install_root = $root; port = 1
            distro = 'Synthetic-A'; wsl_app = '/x/app'; wsl_private = '/x/private'; wsl_scripts = '/x/wsl'
            headset_switch_installed = $false; phone_worker_registered = $true; phone_package_name = 'DenwaMate.NativeCallProbe.IncomingAO'
            files = @((Join-Path $root 'PhoneWorker.ps1'), (Join-Path $root 'Uninstall.ps1'), (Join-Path $root 'install.json')) + $extraFiles
            shortcuts = @(); shortcut_directory = $null }
        [IO.File]::WriteAllText((Join-Path $root 'install.json'), ($record | ConvertTo-Json))
    }
    function Invoke-Uninstall([string]$root, [switch]$KeepPhoneWorker) {
        $global:LASTEXITCODE = 0
        & (Join-Path $root 'Uninstall.ps1') -KeepPhoneWorker:$KeepPhoneWorker | Out-Null
        return $global:LASTEXITCODE
    }
    Check 'registration copies the worker outside the installation and registers it from there' {
        $Fake.packages = @()
        $result = Invoke-Register
        Assert ($result -eq 'registered') "result $result"
        Assert-Registered $Fake.newFolder
        Assert (!$Fake.newFolder.StartsWith($Fake.root, [StringComparison]::OrdinalIgnoreCase)) "registered inside the installation: $($Fake.newFolder)"
        Assert ((Split-Path -Leaf $Fake.newFolder) -like "$currentVersion-*") "folder $($Fake.newFolder)"
    }
    Check 'update: the same worker stays registered through the removal and the next start' {
        $Fake.packages = @()
        $null = Invoke-Register
        Initialize-Removable $Fake.root
        $code = Invoke-Uninstall $Fake.root -KeepPhoneWorker
        Assert ($code -eq 0) "uninstall exit $code"
        Assert-Registered $Fake.newFolder
        Assert (Test-Path -LiteralPath (Join-Path $Fake.newFolder 'inspect.exe')) 'the registered files were removed'
        # The next version, with the same worker files, in a new installation folder.
        $next = Join-Path (Split-Path -Parent $Fake.root) 'app-next'
        New-WorkerFolder (Join-Path $next 'windows-phone') 'new'
        Assert ((Get-DenwaMateWorkerStatus -InstallRoot $next).State -eq 'here') 'the next version does not find its registration'
        $Fake.root = $next
        Initialize-Entry
        $Fake.log = @(); $Fake.questions = 0
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 0) "start exit $code questions $($Fake.questions)"
        Assert-Log @()
        Assert-Registered $Fake.newFolder
    }
    Check 'update: a changed worker is replaced after one yes, and the unused old folder removed' {
        $older = Join-Path (Split-Path -Parent $Fake.root) 'app-older'
        New-WorkerFolder (Join-Path $older 'windows-phone') 'old' $oldVersion
        $olderStatus = Get-DenwaMateWorkerStatus -InstallRoot $older
        Install-DenwaMateWorkerFolder $olderStatus
        $Fake.packages = @(New-Package $olderStatus.Folder)
        Initialize-Entry
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "exit $code questions $($Fake.questions)"
        Assert-Log ('remove ' + (Split-Path -Leaf $olderStatus.Folder) + ' keep-data'), 'add store'
        Assert-Registered $Fake.newFolder
        Assert (!(Test-Path -LiteralPath $olderStatus.Folder)) 'the unused old registration folder was kept'
    }
    Check 'uninstall: the folder Windows made for a worker registered inside the installation does not stay' {
        # How versions before v0.2.10 registered: from the installation's own folder.
        $inside = $Fake.source
        $metadata = Join-Path $inside 'microsoft.system.package.metadata'
        $null = New-Item -ItemType Directory -Path (Join-Path $metadata 'S-1-5-21-0')
        [IO.File]::WriteAllText((Join-Path $metadata 'S-1-5-21-0\data.bin'), 'made by Windows')
        (Get-Item -LiteralPath $metadata -Force).Attributes = 'Hidden, Directory'
        Initialize-Removable $Fake.root @($workerFiles | ForEach-Object { Join-Path $inside $_ })
        $Fake.packages = @(New-Package $inside)
        $code = Invoke-Uninstall $Fake.root -KeepPhoneWorker
        Assert ($code -eq 0) "exit $code"
        Assert-Log ('remove ' + (Get-Label $inside) + ' keep-data')
        Assert (!(Test-Path -LiteralPath $Fake.root)) 'the installation folder was left'
    }
    Check 'start check: a registration an update removed is offered again once' {
        Initialize-Entry
        $record = Read-Record
        $record | Add-Member -NotePropertyName phone_worker_recovery -NotePropertyValue ([pscustomobject]@{
            old_location = (Join-Path $Fake.root 'old-app\windows-phone'); old_manifest = $null; at = 'synthetic'; reason = 'update' }) -Force
        [IO.File]::WriteAllText((Join-Path $Fake.root 'install.json'), ($record | ConvertTo-Json -Depth 4))
        $Fake.packages = @()
        $code = Invoke-StartCheck
        Assert ($code -eq 0 -and $Fake.questions -eq 1) "exit $code questions $($Fake.questions)"
        Assert-Log 'add store'
        $record = Read-Record
        Assert ($null -eq $record.phone_worker_recovery -and $record.phone_worker_registered) 'record not updated'
    }
    Check 'without a console the question is written out and answered on standard input' {
        $script = Join-Path $work 'ask.ps1'
        [IO.File]::WriteAllText($script, ". '$(Join-Path $installer 'PhoneWorker.ps1')'; if ((Read-DenwaMateAnswer 'question') -ceq 'yes') { exit 0 }; exit 1")
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = 'powershell.exe'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
        $start.UseShellExecute = $false; $start.CreateNoWindow = $true
        $start.RedirectStandardInput = $true; $start.RedirectStandardOutput = $true
        $start.EnvironmentVariables.Remove('PSModulePath')
        $start.EnvironmentVariables['DENWAMATE_GUI'] = '1'
        $process = [Diagnostics.Process]::Start($start)
        $line = $process.StandardOutput.ReadLine()
        $process.StandardInput.WriteLine('yes')
        Assert $process.WaitForExit(30000) 'no exit'
        Assert ($line -match '@@ASK:question$' -and $process.ExitCode -eq 0) "line $line exit $($process.ExitCode)"
    }
} finally {
    $env:LOCALAPPDATA = $localAppData
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:failed.Count) { Write-Host "FAILED: $($script:failed.Count) of $($script:case) checks"; exit 1 }
Write-Host "PASS: $($script:case) worker update checks (synthetic registration; not real-registration evidence)"
exit 0
