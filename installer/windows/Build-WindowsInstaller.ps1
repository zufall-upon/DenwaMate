param(
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [string]$Ref = 'HEAD',
    [string]$PhonePackage,
    [string]$BuildDistro = 'DenwaMate-Ubuntu-26.04',
    [string]$DebDirectory,
    [string]$WebsocketsWheel,
    # An earlier build's payload\linux: its bridge is reused only when it was
    # built from this commit's src/main.rs. With -DebDirectory no WSL is needed.
    [string]$BridgeDirectory
)
# Assemble an unsigned DenwaMate installer folder and zip from one Git commit.
# This never installs, registers, starts, signs or publishes anything.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:WSL_UTF8 = '1'
$WheelName = 'websockets-15.0.1-py3-none-any.whl'
$WheelHash = 'f7a866fbc1e97b5c617ee4116daaa09b722101d4a3c170c787450ba409f9736f'
$WheelUrl = 'https://files.pythonhosted.org/packages/fa/a8/5b41e0da817d64113292ab1f8247140aac61cbf6cfd085d6a0fa77f4984f/' + $WheelName
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$dest = [IO.Path]::GetFullPath($OutputDirectory)
$zip = $dest + '.zip'
if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $zip)) { throw 'New output directory and zip path required' }

function Hash([string]$path) { (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() }
function WslPath([string]$path) {
    $converted = & wsl.exe -d $BuildDistro -e wslpath -a $path
    if ($LASTEXITCODE -or !$converted) { throw "wslpath failed: $path" }
    return ([string]$converted).Trim()
}

$commit = (& git -C $repo rev-parse --verify "$Ref^{commit}")
if ($LASTEXITCODE) { throw "Unknown Git ref: $Ref" }
$commit = ([string]$commit).Trim()
$payload = Join-Path $dest 'payload'
$debs = Join-Path $payload 'linux\debs'
$null = New-Item -ItemType Directory -Path $debs, (Join-Path $payload 'python'), (Join-Path $payload 'wsl')
$tar = Join-Path $payload 'app.tar'
& git -C $repo -c core.autocrlf=false archive --format=tar -o $tar $commit
if ($LASTEXITCODE) { throw 'git archive failed' }

# Installer scripts come from the same commit as the application.
$scratch = Join-Path $dest 'build-scratch'
$null = New-Item -ItemType Directory -Path $scratch
& tar.exe -xf $tar -C $scratch installer/windows tools/setup_poc.sh tools/windows_phone/normal_release.py tools/windows_tray `
    tools/windows_phone/install_headset_switch.ps1 tools/windows_phone/headset_switch.ps1
if ($LASTEXITCODE) { throw 'installer scripts missing from the selected commit' }
$from = Join-Path $scratch 'installer\windows'
foreach ($name in 'Install.ps1','Uninstall.ps1','Install.cmd','Uninstall.cmd') {
    Copy-Item -LiteralPath (Join-Path $from $name) -Destination $dest
}
foreach ($name in 'wsl-setup.sh','wsl-stop.sh','wsl-uninstall.sh') {
    Copy-Item -LiteralPath (Join-Path $from $name) -Destination (Join-Path $payload 'wsl')
}
# Start menu entry that registers the phone worker; under payload, so the manifest hashes it.
$null = New-Item -ItemType Directory -Path (Join-Path $payload 'phone-entry')
foreach ($name in 'PhoneWorker.ps1','Enable-PhoneReception.ps1','Enable-PhoneReception.cmd','FixedLineNetwork.ps1','Enable-FixedLine.ps1','Enable-FixedLine.cmd') {
    Copy-Item -LiteralPath (Join-Path $from $name) -Destination (Join-Path $payload 'phone-entry')
}
foreach ($name in 'install_headset_switch.ps1','headset_switch.ps1') {
    Copy-Item -LiteralPath (Join-Path $scratch ('tools\windows_phone\' + $name)) -Destination (Join-Path $payload 'phone-entry')
}

# The tray application, built from the same commit.
& (Join-Path $scratch 'tools\windows_tray\build_tray.ps1') -OutputDirectory (Join-Path $payload 'tray')

# Phone worker: an existing build_package.ps1 output or a fresh build, accepted
# only when every file matches the pinned normal release of this commit.
$phone = Join-Path $payload 'windows-phone'
if ($PhonePackage) {
    Copy-Item -LiteralPath $PhonePackage -Destination $phone -Recurse
} else {
    & (Join-Path $repo 'tools\windows_phone\build_package.ps1') -OutputDirectory $phone
}
$release = [IO.File]::ReadAllText((Join-Path $scratch 'tools\windows_phone\normal_release.py'))
$pins = @{}
foreach ($m in [regex]::Matches($release, "'([^']+)': '([0-9a-f]{64})'")) {
    if ($m.Groups[1].Value -ne 'source') { $pins[$m.Groups[1].Value.Replace('\\', '\')] = $m.Groups[2].Value }
}
$actual = @{}
foreach ($file in Get-ChildItem -LiteralPath $phone -Recurse -File) {
    $actual[$file.FullName.Substring($phone.Length + 1)] = Hash $file.FullName
}
if ($pins.Count -ne 8 -or $actual.Count -ne $pins.Count) { throw 'Phone worker files differ from the pinned release' }
foreach ($key in $pins.Keys) {
    if ($actual[$key] -ne $pins[$key]) { throw "Phone worker file differs from the pinned release: $key" }
}

# Pinned Ubuntu packages for the private Asterisk/Rust runtime (tools/setup_poc.sh).
if ($DebDirectory) {
    Copy-Item -Path (Join-Path $DebDirectory '*.deb') -Destination $debs
} else {
    & wsl.exe -d $BuildDistro -e sh (WslPath (Join-Path $scratch 'tools\setup_poc.sh')) --download-only (WslPath $debs)
    if ($LASTEXITCODE) { throw 'Pinned package download failed' }
}
$expected = 'asterisk_*','asterisk-modules_*','rustc-1.93_*','libstd-rust-1.93_*','libstd-rust-1.93-dev_*','liburiparser1_*','libxslt1.1_*'
foreach ($pattern in $expected) {
    if (@(Get-ChildItem -LiteralPath $debs -Filter ($pattern + '.deb')).Count -ne 1) { throw "Pinned package missing: $pattern" }
}

# Prebuilt bridge, so a fresh WSL needs no C toolchain at console start.
$linux = Join-Path $payload 'linux'
if ($BridgeDirectory) {
    & tar.exe -xf $tar -C $scratch src/main.rs
    if ($LASTEXITCODE) { throw 'src/main.rs missing from the selected commit' }
    $label = [IO.File]::ReadAllText((Join-Path $BridgeDirectory 'bridge.source-sha256')).Trim()
    if ($label -ne (Hash (Join-Path $scratch 'src\main.rs'))) { throw 'The prebuilt bridge was built from another src/main.rs' }
    foreach ($name in 'bridge', 'bridge.source-sha256') { Copy-Item -LiteralPath (Join-Path $BridgeDirectory $name) -Destination $linux }
} else {
    & wsl.exe -d $BuildDistro -e sh (WslPath (Join-Path $from 'build-bridge.sh')) (WslPath $tar) (WslPath $debs) (WslPath $linux)
    if ($LASTEXITCODE -or !(Test-Path -LiteralPath (Join-Path $linux 'bridge'))) { throw 'Bridge build failed' }
}

$wheel = Join-Path $payload ('python\' + $WheelName)
if ($WebsocketsWheel) { Copy-Item -LiteralPath $WebsocketsWheel -Destination $wheel }
else { Invoke-WebRequest -UseBasicParsing -Uri $WheelUrl -OutFile $wheel }
if ((Hash $wheel) -ne $WheelHash) { throw 'Unexpected websockets wheel' }
Remove-Item -LiteralPath $scratch -Recurse

$files = [ordered]@{}
foreach ($file in Get-ChildItem -LiteralPath $payload -Recurse -File | Sort-Object FullName) {
    $files[$file.FullName.Substring($dest.Length + 1).Replace('\', '/')] = Hash $file.FullName
}
$manifest = [ordered]@{ product = 'DenwaMate'; format = 1; commit = $commit; files = $files }
[IO.File]::WriteAllText((Join-Path $dest 'manifest.json'), ($manifest | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
Compress-Archive -Path (Join-Path $dest '*') -DestinationPath $zip
Write-Output "DenwaMate installer prepared (not installed): $dest"
Write-Output "zip: $zip  sha256: $(Hash $zip)"
