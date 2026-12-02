function Test-PhoneFileSet([string]$root,$lease,[hashtable]$pins) {
    if ($root -notmatch '^[A-Za-z]:\\') { return $false }
    for ($dir=[IO.DirectoryInfo]::new($root); $dir; $dir=$dir.Parent) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    }
    foreach ($sub in '','Assets') {
        $path=if ($sub) { Join-Path $root $sub } else { $root }
        foreach ($entry in [IO.DirectoryInfo]::new($path).GetFileSystemInfos()) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
            if ($entry -is [IO.DirectoryInfo]) {
                if (!$sub -and $entry.Name -ceq 'Assets') { continue }
                # Loose registration can create this empty OS directory. Never
                # skip its contents or treat an access error as an empty listing.
                if (!$sub -and $entry.Name -ceq 'microsoft.system.package.metadata' -and
                    $entry.GetFileSystemInfos().Length -eq 0) { continue }
                return $false
            }
            $key=if ($sub) { $sub + '\' + $entry.Name } else { $entry.Name }
            if (!$pins.ContainsKey($key) -or $entry.Length -gt 2097152) {return $false}
            $inputFile=[IO.File]::OpenRead($entry.FullName)
            try {
                $sha=[Security.Cryptography.SHA256]::Create()
                try {$hash=[BitConverter]::ToString($sha.ComputeHash($inputFile)).Replace('-','')}
                finally {$sha.Dispose()}
            } finally {
                if ($null -eq $lease) {$inputFile.Dispose()} else {$lease.Add($inputFile)}
            }
            if ($hash -ine $pins[$key]) { return $false }
            $pins.Remove($key)
        }
    }
    return $pins.Count -eq 0
}
# Normal activation entry. The native worker also verifies this invocation.
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
function Invoke-PipeWorker {
    $inputPipe=[Console]::OpenStandardInput()
    $line=[Collections.Generic.List[byte]]::new()
    do {
        $b=$inputPipe.ReadByte()
        if ($b -lt 0 -or $b -gt 127 -or $line.Count -ge 4096) {return 67}
        if ($b -ne 10) {$line.Add([byte]$b)}
    } until ($b -eq 10)
    $q=[Text.Encoding]::ASCII.GetString($line.ToArray()) | ConvertFrom-Json
    $recovery = $q.PSObject.Properties.Name -contains 'operation'
    if ($recovery) {
        if ($q.operation -cne 'confirm-release' -or
            ($q.PSObject.Properties.Name | Where-Object {$_ -cnotin 'operation','files'})) {return 67}
    } else {
        if ($q.seconds -isnot [int] -and $q.seconds -isnot [long]) {return 67}
        if ($q.stream_ms -isnot [int] -and $q.stream_ms -isnot [long]) {return 67}
        if ($q.seconds -lt 1 -or $q.seconds -gt 60 -or $q.stream_ms -lt 0 -or $q.stream_ms -gt 4294967295) {return 67}
    }
    $pk=@(Get-AppxPackage -Name '@PACKAGE_NAME@' -ErrorAction Stop)
    if ($pk.Count -ne 1 -or !$pk[0].IsDevelopmentMode -or $pk[0].Status -ne 'Ok' -or
        $pk[0].Publisher -cne '@PACKAGE_PUBLISHER@') {return 67}
    $pkg=$pk[0]
    $manifest=Get-AppxPackageManifest -Package $pkg.PackageFullName -ErrorAction Stop
    $apps=@($manifest.SelectNodes("//*[local-name()='Application']"))
    if ($apps.Count -ne 1 -or $apps[0].Id -cne '@APP_ID@' -or $apps[0].Executable -cne 'inspect.exe') {return 67}
    $aliases=@($apps[0].SelectNodes(".//*[local-name()='ExecutionAlias']"))
    if ($aliases.Count -ne 1 -or $aliases[0].Alias -cne '@ALIAS@') {return 67}
    $pins=@{}
    foreach ($name in 'AppxManifest.xml','inspect.exe','inspect.exe.manifest','Assets\Logo150.png',
        'Assets\Logo44.png','Assets\StoreLogo.png','Assets\reception-closing.wav') {
        $hash=$q.files.$name
        if ($hash -isnot [string] -or $hash -cnotmatch '^[0-9a-f]{64}$') {return 67}
        $pins.Add($name,$hash)
    }
    $pins.Add('NormalRelay.dll','@RELAY_HASH@')
    $files=[Collections.Generic.List[IO.FileStream]]::new()
    try {
        if (!(Test-PhoneFileSet $pkg.InstallLocation $files $pins)) {return 67}
        $bytes=[IO.File]::ReadAllBytes((Join-Path $pkg.InstallLocation 'NormalRelay.dll'))
        $sha=[Security.Cryptography.SHA256]::Create()
        try {$hash=[BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-','')} finally {$sha.Dispose()}
        if ($hash -ine '@RELAY_HASH@') {return 67}
        $null=[Reflection.Assembly]::Load($bytes)
        $image=Join-Path $pkg.InstallLocation 'inspect.exe'
        $link=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Microsoft\WindowsApps\@ALIAS@'
        $held=[WorkerAlias]::OpenExact($link,$pkg.PackageFamilyName,'@APP_ID@',$image)
        try {
            $script:failure=66
            if ($recovery) {
                return [NormalRelay]::ConfirmRelease($pkg.PackageFamilyName+'!@APP_ID@',$pkg.PackageFullName,
                    $image,$inputPipe,[Console]::OpenStandardOutput())
            }
            return [NormalRelay]::Run($pkg.PackageFamilyName+'!@APP_ID@',$pkg.PackageFullName,
                $image,$q.seconds,$q.stream_ms,$inputPipe,[Console]::OpenStandardOutput())
        } finally {$held.Dispose()}
    } finally {foreach ($file in $files) {$file.Dispose()}}
}
$script:failure=67
try {$code=Invoke-PipeWorker; exit $code} catch {exit $script:failure}
