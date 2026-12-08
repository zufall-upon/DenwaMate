<# : DenwaMate launcher. Keep this first line: the file is both a cmd and a PowerShell script.
@echo off
setlocal
chcp 65001 >nul
title DenwaMate
set "DENWAMATE_LAUNCHER=%~f0"
rem With DenwaMate.exe next to this file, update and start without a console window.
if exist "%~dp0DenwaMate.exe" (start "" "%~dp0DenwaMate.exe" --update "%~f0" & exit /b)
rem Windows PowerShell 5.1 with its own module path (not one inherited from pwsh).
set "PSModulePath="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "& ([ScriptBlock]::Create([IO.File]::ReadAllText($env:DENWAMATE_LAUNCHER, [Text.Encoding]::UTF8)))"
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
call "%~dp0.denwamate\app\DenwaMate.cmd"
exit /b
#>
# Checks the latest GitHub release, installs it when it is newer than the
# installed one, then lets the cmd part above start the installed DenwaMate.

# ---- settings ----
$Repo = 'zufall-upon/DenwaMate'
$Distro = 'DenwaMate-TestEnv'      # WSL distribution used by this installation
$Port = 8775                       # 8765 is the main installation, 8766 is reserved
$DisableHeadsetSwitch = $false
$ApiRoot = 'https://api.github.com'
# ------------------

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$NoBom = New-Object Text.UTF8Encoding $false
$Base = Split-Path -Parent $env:DENWAMATE_LAUNCHER
$Data = Join-Path $Base '.denwamate'
$AppDir = Join-Path $Data 'app'
$BundleDir = Join-Path $Data 'bundle'
$NewBundleDir = Join-Path $Data 'bundle-new'
$DownloadDir = Join-Path $Data 'downloads'
$StatePath = Join-Path $Data 'installed.json'
$PowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:Token = $null

function Info([string]$m) { Write-Host $m }
function Warn([string]$m) { Write-Host $m -ForegroundColor Yellow }
function Fail([string]$m) { Write-Host $m -ForegroundColor Red }

function Get-Version([string]$tag) {
    if ($tag -match '^v?(\d+)\.(\d+)\.(\d+)$') { return [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" }
    return $null
}

function Get-Sha256([string]$path) {
    $stream = [IO.File]::OpenRead($path)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return (-join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}

# The token comes from the existing Git credential helper, is kept only in
# memory and is sent only to the GitHub API host. It is never printed or saved.
function Get-GitToken {
    $git = Get-Command git.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if (!$git -and (Test-Path -LiteralPath 'M:\@HyperV\PortableGit\cmd\git.exe')) { $git = 'M:\@HyperV\PortableGit\cmd\git.exe' }
    if (!$git) { return $null }
    $env:GIT_TERMINAL_PROMPT = '0'
    $env:GCM_INTERACTIVE = 'never'
    try {
        $lines = "protocol=https`nhost=github.com`n`n" | & $git -c credential.interactive=never credential fill 2>$null
    } catch { return $null }
    foreach ($line in @($lines)) { if ([string]$line -like 'password=*') { return ([string]$line).Substring(9) } }
    return $null
}

function Open-GitHub([string]$url, [string]$accept) {
    for ($i = 0; $i -lt 6; $i++) {
        $uri = [Uri]$url
        if ($uri.Scheme -ne 'https') { throw "安全でない転送先です: $($uri.Host)" }
        $q = [Net.HttpWebRequest]::Create($uri)
        $q.UserAgent = 'DenwaMate-launcher'
        $q.Accept = $accept
        $q.AllowAutoRedirect = $false
        $q.Timeout = 30000
        $q.ReadWriteTimeout = 120000
        if ($uri.Host -eq ([Uri]$ApiRoot).Host) {
            $q.Headers['X-GitHub-Api-Version'] = '2022-11-28'
            if ($script:Token) { $q.Headers['Authorization'] = 'Bearer ' + $script:Token }
        }
        $r = $null
        try { $r = $q.GetResponse() } catch {
            $ex = $_.Exception
            while ($ex -and !($ex -is [Net.WebException])) { $ex = $ex.InnerException }
            if ($ex -and $ex.Response) { $r = $ex.Response } else { throw "GitHubに接続できませんでした($($uri.Host))" }
        }
        $code = [int]$r.StatusCode
        if ($code -in 301, 302, 303, 307, 308) {
            $location = $r.Headers['Location']
            $r.Close()
            $url = (New-Object Uri($uri, $location)).AbsoluteUri
            continue
        }
        if ($code -ne 200) { $r.Close(); throw "GitHubがエラーを返しました(HTTP $code)" }
        return $r
    }
    throw 'リダイレクトが多すぎます'
}

function Get-Json([string]$url) {
    $r = Open-GitHub $url 'application/vnd.github+json'
    try {
        $reader = New-Object IO.StreamReader($r.GetResponseStream(), [Text.Encoding]::UTF8)
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) } finally { $reader.Dispose() }
    } finally { $r.Close() }
}

function Get-LatestRelease {
    $url = "$ApiRoot/repos/$Repo/releases/latest"
    try { return Get-Json $url } catch {
        # A private repository answers 404 to anonymous requests.
        if ("$($_.Exception.Message)" -notmatch 'HTTP (401|403|404)') { throw }
    }
    $script:Token = Get-GitToken
    if (!$script:Token) { throw 'GitHubの認証情報をGitから取得できませんでした' }
    return Get-Json $url
}

function Save-Asset($asset, [string]$path) {
    $expected = $null
    if ("$($asset.digest)" -match '^sha256:([0-9a-f]{64})$') { $expected = $Matches[1] }
    if (Test-Path -LiteralPath $path) {
        if ((Get-Item -LiteralPath $path).Length -eq $asset.size -and $expected -and (Get-Sha256 $path) -eq $expected) {
            Info "ダウンロード済みのファイルを使います: $($asset.name)"
            return
        }
        Remove-Item -LiteralPath $path
    }
    $part = "$path.part"
    if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part }
    Info "ダウンロードしています: $($asset.name) ($([math]::Round($asset.size / 1MB, 1)) MB)"
    $r = Open-GitHub $asset.url 'application/octet-stream'
    try {
        $in = $r.GetResponseStream()
        $out = [IO.File]::Create($part)
        try {
            $buffer = New-Object byte[] 1048576
            $total = 0L; $shown = -1
            while (($n = $in.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $out.Write($buffer, 0, $n)
                $total += $n
                $pct = [int][math]::Floor($total * 10 / [math]::Max(1, $asset.size)) * 10
                if ($pct -ne $shown) { Write-Host "  $pct%"; $shown = $pct }
            }
        } finally { $out.Dispose(); $in.Dispose() }
    } finally { $r.Close() }
    if ((Get-Item -LiteralPath $part).Length -ne $asset.size) { Remove-Item -LiteralPath $part; throw 'ダウンロードしたファイルの大きさが一致しません' }
    if ($expected -and (Get-Sha256 $part) -ne $expected) { Remove-Item -LiteralPath $part; throw 'ダウンロードしたファイルのハッシュが一致しません' }
    Move-Item -LiteralPath $part -Destination $path
}

function Find-Installer([string]$dir) {
    $found = Get-ChildItem -LiteralPath $dir -Recurse -Filter 'Install.ps1' -File |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName 'manifest.json') } | Select-Object -First 1
    if (!$found) { throw '配布物に Install.ps1 が見つかりません' }
    return $found.FullName
}

function Invoke-Installer([string]$installer, [string]$workerRemovedFrom) {
    $installArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $installer,
        '-InstallRoot', $AppDir, '-Distro', $Distro, '-Port', $Port, '-NoShortcuts')
    if ($DisableHeadsetSwitch) { $installArgs += '-DisableHeadsetSwitch' }
    # The next start then offers to register the phone worker again.
    if ($workerRemovedFrom -and [IO.File]::ReadAllText($installer).Contains('PhoneWorkerRemovedFrom')) {
        $installArgs += @('-PhoneWorkerRemovedFrom', $workerRemovedFrom)
    }
    # Since v0.3.1 the installer never asks; an older one is told not to.
    if ([IO.File]::ReadAllText($installer).Contains('NoFixedLineNetwork')) { $installArgs += '-NoFixedLineNetwork' }
    # Nobody answers questions during an update: the installer gets an empty,
    # closed standard input, so a question can never leave the update waiting.
    # Out-Host keeps the installer output on screen and out of the return value.
    @() | & $PowerShell @installArgs | Out-Host
    return ($LASTEXITCODE -eq 0)
}

# An update that was stopped after its installer had installed the new version
# (for example while the installer waited for an answer) leaves that version in
# the app folder, its bundle in bundle-new and the older tag in installed.json.
# Make the record match what is installed, so the next update starts from it.
function Complete-InterruptedUpdate {
    if (!(Test-Path -LiteralPath $NewBundleDir) -or !(Test-Path -LiteralPath (Join-Path $AppDir 'install.json'))) { return $false }
    try {
        $installer = Find-Installer $NewBundleDir
        $bundleCommit = [string]((Get-Content -LiteralPath (Join-Path (Split-Path -Parent $installer) 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json).commit)
        $appCommit = [string]((Get-Content -LiteralPath (Join-Path $AppDir 'install.json') -Raw -Encoding UTF8 | ConvertFrom-Json).commit)
    } catch { return $false }
    $folder = Split-Path -Leaf (Split-Path -Parent $installer)
    if (!$bundleCommit -or $bundleCommit -ne $appCommit -or $folder -notmatch '^DenwaMate-(v\d+\.\d+\.\d+)-windows$') { return $false }
    $tag = $Matches[1]
    if (Test-Path -LiteralPath $BundleDir) { Remove-Item -LiteralPath $BundleDir -Recurse -Force }
    Rename-Item -LiteralPath $NewBundleDir -NewName (Split-Path -Leaf $BundleDir)
    $state = [ordered]@{ tag = $tag; asset = "$folder.zip"; digest = $null; installed_at = (Get-Date).ToString('o'); completed_after_stop = $true }
    [IO.File]::WriteAllText($StatePath, ($state | ConvertTo-Json), $NoBom)
    Info "前回の更新で $tag は導入済みでした。記録をそろえました。"
    return $true
}

# A folder without an install record is what a stopped update or removal left
# behind. It is moved aside (not deleted), so the next version can be installed.
function Move-Leftover([string]$why) {
    $leftovers = Join-Path $Data 'leftover'
    $null = New-Item -ItemType Directory -Force -Path $leftovers
    $target = Join-Path $leftovers ('app-' + (Get-Date).ToString('yyyyMMdd-HHmmss'))
    for ($i = 2; Test-Path -LiteralPath $target; $i++) { $target = Join-Path $leftovers ('app-' + (Get-Date).ToString('yyyyMMdd-HHmmss') + "-$i") }
    Move-Item -LiteralPath $AppDir -Destination $target
    Warn "$why 残っていたファイルは次の場所に移しました: $target"
}

# Where the installed version registered its phone worker inside its own folder
# (versions before v0.2.10), or $null.
function Get-WorkerInside {
    try {
        $folder = Join-Path $AppDir 'windows-phone'
        $manifest = Join-Path $folder 'AppxManifest.xml'
        if (!(Test-Path -LiteralPath $manifest)) { return $null }
        $name = ([xml][IO.File]::ReadAllText($manifest)).Package.Identity.Name
        foreach ($package in @(Get-AppxPackage -Name $name)) {
            $location = [string]$package.InstallLocation
            if ($location -and [IO.Path]::GetFullPath($location).TrimEnd('\') -eq [IO.Path]::GetFullPath($folder).TrimEnd('\')) { return $location }
        }
    } catch { }
    return $null
}

function Uninstall-Current {
    $uninstall = Join-Path $AppDir 'Uninstall.ps1'
    if (!(Test-Path -LiteralPath $uninstall) -or !(Test-Path -LiteralPath (Join-Path $AppDir 'install.json'))) {
        Move-Leftover '前回の更新か削除が途中で止まっていました。'
        return
    }
    Info '入っている版を外しています(履歴とAPIキーは残します)...'
    $inside = Get-WorkerInside
    # v0.2.10 and later keep a phone worker registered outside their folder.
    $uninstallArgs = @()
    if ([IO.File]::ReadAllText($uninstall).Contains('KeepPhoneWorker')) { $uninstallArgs += '-KeepPhoneWorker' }
    @() | & $PowerShell -NoProfile -ExecutionPolicy Bypass -File $uninstall @uninstallArgs | Out-Host
    $code = $LASTEXITCODE
    if ($inside -and !(Get-WorkerInside)) { $script:WorkerRemovedFrom = $inside }
    if (!(Test-Path -LiteralPath $AppDir)) { return }
    # The uninstaller ends with its install record removed; what is left is not
    # recorded (for example a folder Windows made for the phone worker).
    if ($code -eq 0 -and !(Test-Path -LiteralPath (Join-Path $AppDir 'install.json'))) {
        Move-Leftover '入っている版を外しました。'
        return
    }
    throw '入っている版を外せませんでした'
}

function Install-Release($release, $asset) {
    $null = New-Item -ItemType Directory -Force -Path $DownloadDir
    $zip = Join-Path $DownloadDir $asset.name
    Save-Asset $asset $zip
    if (Test-Path -LiteralPath $NewBundleDir) { Remove-Item -LiteralPath $NewBundleDir -Recurse -Force }
    Info '展開しています...'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $NewBundleDir)
    $installer = Find-Installer $NewBundleDir

    $hadInstall = Test-Path -LiteralPath $AppDir
    $script:WorkerRemovedFrom = $null
    if ($hadInstall) { Uninstall-Current }
    Info "$($release.tag_name) を導入しています..."
    if (!(Invoke-Installer $installer $script:WorkerRemovedFrom)) {
        if ($hadInstall -and (Test-Path -LiteralPath $BundleDir) -and !(Test-Path -LiteralPath $AppDir)) {
            Warn '新しい版を導入できなかったため、前の版を入れ直しています...'
            if (Invoke-Installer (Find-Installer $BundleDir) $script:WorkerRemovedFrom) { throw '新しい版を導入できませんでした(前の版に戻しました)' }
        }
        throw '新しい版を導入できませんでした'
    }
    if (Test-Path -LiteralPath $BundleDir) { Remove-Item -LiteralPath $BundleDir -Recurse -Force }
    Rename-Item -LiteralPath $NewBundleDir -NewName (Split-Path -Leaf $BundleDir)
    $state = [ordered]@{ tag = $release.tag_name; asset = $asset.name; digest = $asset.digest; installed_at = (Get-Date).ToString('o') }
    [IO.File]::WriteAllText($StatePath, ($state | ConvertTo-Json), $NoBom)
    Remove-Item -LiteralPath $zip
}

# ---- main ----
try { $null = Complete-InterruptedUpdate } catch { Warn "前回の更新の記録をそろえられませんでした: $($_.Exception.Message)" }
$installedTag = $null
$installed = (Test-Path -LiteralPath (Join-Path $AppDir 'DenwaMate.cmd')) -and (Test-Path -LiteralPath (Join-Path $AppDir 'install.json'))
if ($installed -and (Test-Path -LiteralPath $StatePath)) {
    try { $installedTag = (Get-Content -LiteralPath $StatePath -Raw -Encoding UTF8 | ConvertFrom-Json).tag } catch { $installedTag = $null }
}

Info 'GitHubで最新版を確認しています...'
$release = $null; $asset = $null; $reason = $null
try {
    $release = Get-LatestRelease
    $asset = @($release.assets | Where-Object { $_.name -match '^DenwaMate-.+-windows\.zip$' }) | Select-Object -First 1
    if (!(Get-Version $release.tag_name)) { throw "版の番号を読めません: $($release.tag_name)" }
    if (!$asset) { throw "$($release.tag_name) にWindows版の配布物がありません" }
} catch {
    $reason = "$($_.Exception.Message)"
    $release = $null
}

if (!$release) {
    if ($installed) {
        $label = if ($installedTag) { $installedTag } else { '(版不明)' }
        Warn "最新版を確認できませんでした: $reason"
        Warn "入っている版 $label で起動します。"
        exit 0
    }
    Fail "最新版を確認できませんでした: $reason"
    Fail 'DenwaMateはまだ導入されていないため、起動できません。ネットワークを確認して、もう一度実行してください。'
    exit 1
}

$latest = Get-Version $release.tag_name
$current = if ($installedTag) { Get-Version $installedTag } else { $null }
if ($installed -and $current -and $latest -le $current) {
    Info "最新版 $installedTag が入っています。起動します。"
    exit 0
}

if ($installed) { Info "新しい版 $($release.tag_name) があります(入っている版: $(if ($installedTag) { $installedTag } else { '版不明' }))。" }
else { Info "DenwaMate $($release.tag_name) をはじめて導入します。" }
try {
    Install-Release $release $asset
} catch {
    $message = "$($_.Exception.Message)"
    $script:Token = $null
    if ((Test-Path -LiteralPath (Join-Path $AppDir 'DenwaMate.cmd')) -and (Test-Path -LiteralPath (Join-Path $AppDir 'install.json'))) {
        Warn "更新できませんでした: $message"
        Warn '入っている版で起動します。'
        exit 0
    }
    Fail "導入できませんでした: $message"
    exit 1
}
$script:Token = $null
Info "$($release.tag_name) を導入しました。起動します。"
exit 0