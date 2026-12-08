param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'Programs\DenwaMate'),
    [string]$Distro = 'Ubuntu-26.04',
    [string]$WslAppDir,
    [string]$WslPrivateDir,
    [ValidateRange(1024, 65535)][int]$Port = 8765,
    [string]$ShortcutDirectory = (Join-Path ([Environment]::GetFolderPath('Programs')) 'DenwaMate'),
    [switch]$NoShortcuts,
    [switch]$DisableHeadsetSwitch,
    [switch]$RegisterPhoneWorker,
    # Set by an update: the phone worker registration the replaced version
    # removed (versions before v0.2.10 registered inside their own folder).
    # The next start offers to register this version (one typed answer).
    [string]$PhoneWorkerRemovedFrom,
    # Do not offer the fixed-line network settings (.wslconfig, firewall) now.
    [switch]$NoFixedLineNetwork
)
# DenwaMate installer for Windows + WSL. Windows PowerShell 5.1 or later.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:WSL_UTF8 = '1'
$NoBom = New-Object Text.UTF8Encoding $false

function Stop-Install([string]$message) {
    Write-Host $message -ForegroundColor Red
    exit 1
}
# .NET directly: Get-FileHash is unavailable when Windows PowerShell inherits
# PowerShell 7's module path (for example when started from a pwsh terminal).
function Hash([string]$path) {
    $stream = [IO.File]::OpenRead($path)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return (-join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}
function WslPath([string]$path) {
    $converted = & wsl.exe -d $Distro -e wslpath -a $path
    if ($LASTEXITCODE -or !$converted) { throw "WSLのパスに変換できません: $path" }
    return ([string]$converted).Trim()
}

# wsl.exe keeps quotes around -d literally, so launchers use a plain name.
if ($Distro -notmatch '^[A-Za-z0-9._-]+$') { Stop-Install "WSLのディストリビューション名に使えない文字があります: $Distro" }
if ($Port -eq 8766) { Stop-Install 'ポート8766は本人専用画面用に予約されています。別のポートを指定してください。' }
$bundle = $PSScriptRoot
$payload = Join-Path $bundle 'payload'
$manifestPath = Join-Path $bundle 'manifest.json'
if (!(Test-Path -LiteralPath $manifestPath)) { Stop-Install 'manifest.json が見つかりません。配布フォルダ全体を展開してから実行してください。' }
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.product -ne 'DenwaMate' -or $manifest.format -ne 1) { Stop-Install '対応していない配布物です。' }
Write-Host '配布物を確認しています...'
foreach ($entry in $manifest.files.PSObject.Properties) {
    $file = Join-Path $bundle ($entry.Name.Replace('/', '\'))
    if (!(Test-Path -LiteralPath $file -PathType Leaf) -or (Hash $file) -ne $entry.Value) {
        Stop-Install "配布物が壊れているか不足しています: $($entry.Name)"
    }
}

$InstallRoot = [IO.Path]::GetFullPath($InstallRoot)
if (Test-Path -LiteralPath $InstallRoot) {
    Stop-Install "導入先が既にあります: $InstallRoot  先にアンインストールするか、別の場所を指定してください。"
}
$shortcutDir = $null
if (!$NoShortcuts) {
    $shortcutDir = [IO.Path]::GetFullPath($ShortcutDirectory)
    if (Test-Path -LiteralPath $shortcutDir) { Stop-Install "ショートカットの作成先が既にあります: $shortcutDir" }
}

$distros = @(& wsl.exe -l -q | ForEach-Object { ([string]$_).Trim([char]0, ' ') } | Where-Object { $_ })
if ($LASTEXITCODE -or ($distros -notcontains $Distro)) {
    Write-Host "WSLのディストリビューション '$Distro' が見つかりません。" -ForegroundColor Red
    Write-Host 'Ubuntu 26.04 のWSLを用意してから、もう一度実行してください。例:'
    Write-Host '  wsl --install -d Ubuntu-26.04'
    Write-Host '既存のディストリビューションを使う場合は -Distro で名前を指定します。'
    exit 1
}

$id = [guid]::NewGuid().ToString('N')
$result = Join-Path ([IO.Path]::GetTempPath()) ("denwamate-install-$id.txt")
$setupArgs = @('--payload', (WslPath $payload), '--install-id', $id, '--result', (WslPath $result))
if ($WslAppDir) { $setupArgs += @('--app', $WslAppDir) }
if ($WslPrivateDir) { $setupArgs += @('--private', $WslPrivateDir) }
Write-Host "WSL ($Distro) に受付アプリとランタイムを導入しています..."
& wsl.exe -d $Distro -e sh ((WslPath $payload) + '/wsl/wsl-setup.sh') @setupArgs
if ($LASTEXITCODE -or !(Test-Path -LiteralPath $result)) { Stop-Install 'WSL側の導入に失敗しました。上の表示を確認してください。WSL側の作成物は片付け済みです。' }
$values = @{}
foreach ($line in [IO.File]::ReadAllLines($result)) {
    $pair = $line.Split('=', 2)
    if ($pair.Count -eq 2) { $values[$pair[0]] = $pair[1] }
}
Remove-Item -LiteralPath $result
$app = $values['APP']
$private = $values['PRIVATE']

$receipt = [ordered]@{
    product = 'DenwaMate'; format = 1; install_id = $id; commit = $manifest.commit
    installed_at = (Get-Date).ToString('o'); install_root = $InstallRoot
    distro = $Distro; wsl_app = $app; wsl_private = $private; port = $Port
    headset_switch = !$DisableHeadsetSwitch; headset_switch_installed = $false; files = @(); shortcuts = @(); shortcut_directory = $shortcutDir
    phone_worker_registered = $false; phone_package_name = $null
}
try {
    $null = New-Item -ItemType Directory -Path $InstallRoot
    Copy-Item -LiteralPath (Join-Path $payload 'windows-phone') -Destination $InstallRoot -Recurse
    Copy-Item -LiteralPath (Join-Path $payload 'wsl') -Destination $InstallRoot -Recurse
    foreach ($name in 'Uninstall.ps1', 'Uninstall.cmd') { Copy-Item -LiteralPath (Join-Path $bundle $name) -Destination $InstallRoot }
    Copy-Item -LiteralPath (Join-Path $payload 'tray\DenwaMate.exe') -Destination $InstallRoot
    foreach ($name in 'PhoneWorker.ps1', 'Enable-PhoneReception.ps1', 'Enable-PhoneReception.cmd',
            'install_headset_switch.ps1', 'headset_switch.ps1', 'FixedLineNetwork.ps1', 'Enable-FixedLine.cmd') {
        Copy-Item -LiteralPath (Join-Path $payload ('phone-entry\' + $name)) -Destination $InstallRoot
    }
    $scripts = WslPath (Join-Path $InstallRoot 'wsl')
    $receipt.wsl_scripts = $scripts

    # DenwaMate.exe reads install.json and runs without a console window; these
    # files only keep the earlier command names working.
    $start = "@echo off`r`nstart `"`" `"%~dp0DenwaMate.exe`"`r`n"
    $stop = "@echo off`r`nstart `"`" /wait `"%~dp0DenwaMate.exe`" --stop %*`r`nexit /b %ERRORLEVEL%`r`n"
    [IO.File]::WriteAllText((Join-Path $InstallRoot 'DenwaMate.cmd'), $start, $NoBom)
    [IO.File]::WriteAllText((Join-Path $InstallRoot 'DenwaMate-Stop.cmd'), $stop, $NoBom)
    $receipt.files = @(Get-ChildItem -LiteralPath $InstallRoot -Recurse -File | ForEach-Object { $_.FullName }) + @((Join-Path $InstallRoot 'install.json'))

    if ($shortcutDir) {
        $null = New-Item -ItemType Directory -Path $shortcutDir
        $shell = New-Object -ComObject WScript.Shell
        $links = @(
            @('DenwaMate.lnk', '', 'DenwaMateを起動します'),
            @('DenwaMateを停止.lnk', '--stop', 'このPCで起動したDenwaMateを停止します'),
            @('スマホ受付を有効にする.lnk', '--enable-phone', 'スマホの着信を受付で扱う通話workerを登録します'),
            @('DenwaMateをアンインストール.lnk', '--uninstall', 'DenwaMateを削除します(履歴とAPIキーは残します)'))
        $trayPath = Join-Path $InstallRoot 'DenwaMate.exe'
        foreach ($link in $links) {
            $path = Join-Path $shortcutDir $link[0]
            $shortcut = $shell.CreateShortcut($path)
            $shortcut.TargetPath = $trayPath
            $shortcut.Arguments = $link[1]
            $shortcut.IconLocation = "$trayPath,0"
            $shortcut.WorkingDirectory = $InstallRoot
            $shortcut.Description = $link[2]
            $shortcut.Save()
            $receipt.shortcuts += $path
        }
        $path = Join-Path $shortcutDir '固定電話の通信を許可する.lnk'
        $shortcut = $shell.CreateShortcut($path)
        $shortcut.TargetPath = Join-Path $InstallRoot 'Enable-FixedLine.cmd'
        $shortcut.IconLocation = "$trayPath,0"
        $shortcut.WorkingDirectory = $InstallRoot
        $shortcut.Description = 'ひかり電話のルーターからの着信のため、WSLのミラーモードとファイアウォールの許可を設定します'
        $shortcut.Save()
        $receipt.shortcuts += $path
    }

    $worker = $null
    . (Join-Path $InstallRoot 'PhoneWorker.ps1')
    $workerBefore = $null
    try {
        $workerBefore = (Get-DenwaMateWorkerStatus -InstallRoot $InstallRoot).State
        if ($workerBefore -eq 'here') {
            # Registered by the version this one replaces, from the same files.
            $receipt.phone_worker_registered = $true
            $receipt.phone_package_name = (Read-DenwaMateWorkerManifest (Join-Path $InstallRoot 'windows-phone\AppxManifest.xml')).Name
            Write-Host '通話workerは前の版と同じため、登録済みのものをそのまま使います。' -ForegroundColor Green
        } elseif ($PhoneWorkerRemovedFrom -and $workerBefore -eq 'absent') {
            Set-DenwaMateRecovery $receipt ([pscustomobject]@{ InstallLocation = $PhoneWorkerRemovedFrom }) 'update'
            $receipt.phone_worker_recovery.old_manifest = $null
            $receipt.phone_package_name = (Read-DenwaMateWorkerManifest (Join-Path $InstallRoot 'windows-phone\AppxManifest.xml')).Name
            Write-Host '前の版の通話workerの登録が外れました。次の起動で、登録し直すかを確認します。' -ForegroundColor Yellow
        }
    } catch { Write-Host "通話workerの登録状態を確認できませんでした: $($_.Exception.Message)" -ForegroundColor Yellow }
    if ($RegisterPhoneWorker) {
        $worker = Register-DenwaMatePhoneWorker -Receipt $receipt -InstallRoot $InstallRoot
        if ($worker -eq 'registered' -or $worker -eq 'current-elsewhere') {
            try { $null = Add-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $InstallRoot }
            catch { Write-Host "ヘッドセット切替を登録できませんでした: $($_.Exception.Message)" -ForegroundColor Yellow }
        }
    }
    [IO.File]::WriteAllText((Join-Path $InstallRoot 'install.json'), ($receipt | ConvertTo-Json -Depth 4), $NoBom)
} catch {
    Write-Host "導入を中止しました: $($_.Exception.Message)" -ForegroundColor Red
    # A registration or headset switch made just now must not outlive the folder.
    $keepRoot = $false
    if ($receipt.phone_worker_registered -or $receipt.headset_switch_installed) {
        try {
            . (Join-Path $InstallRoot 'PhoneWorker.ps1')
            if (!(Remove-DenwaMateHeadsetSwitch -Receipt $receipt -InstallRoot $InstallRoot)) { $keepRoot = $true }
            if ($receipt.phone_worker_registered) {
                # Not a registration this installation found already there.
                $folders = @((Join-Path $InstallRoot 'windows-phone'))
                if ($workerBefore -ne 'here') { try { $folders += Get-DenwaMateWorkerFolder $InstallRoot } catch { } }
                foreach ($package in @(Get-AppxPackage -Name $receipt.phone_package_name)) {
                    if (!@($folders | Where-Object { Test-DenwaMateSamePath $package.InstallLocation $_ }).Count) { continue }
                    Remove-AppxPackage -Package $package.PackageFullName -PreserveApplicationData -ErrorAction Stop
                    Remove-DenwaMateUnusedWorkerFolder $package.InstallLocation $receipt.phone_package_name
                }
                if ($receipt.phone_worker_replaced_manifest) {
                    Add-AppxPackage -Register $receipt.phone_worker_replaced_manifest -ErrorAction Stop
                    Write-Host '入れ替える前の通話workerを登録し直しました。' -ForegroundColor Yellow
                }
            }
        } catch {
            Write-Host "通話workerまたはヘッドセット切替を元に戻せませんでした: $($_.Exception.Message)" -ForegroundColor Red
            $keepRoot = $true
        }
    }
    foreach ($path in $receipt.shortcuts) { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path } }
    if ($shortcutDir -and (Test-Path -LiteralPath $shortcutDir)) { Remove-Item -LiteralPath $shortcutDir -Recurse }
    if ($keepRoot) { Write-Host "導入先は残しました: $InstallRoot" -ForegroundColor Yellow }
    elseif (Test-Path -LiteralPath $InstallRoot) { Remove-Item -LiteralPath $InstallRoot -Recurse }
    & wsl.exe -d $Distro -e sh ((WslPath $payload) + '/wsl/wsl-uninstall.sh') --app $app --private $private --install-id $id
    exit 1
}

Write-Host ''
Write-Host 'DenwaMateを導入しました。' -ForegroundColor Green
Write-Host "  起動: $(Join-Path $InstallRoot 'DenwaMate.exe')  (タスクトレイに常駐します。画面 http://127.0.0.1:$Port/ )"
Write-Host "  停止: タスクトレイのDenwaMateで「終了」、または $(Join-Path $InstallRoot 'DenwaMate-Stop.cmd')"
Write-Host "  削除: $(Join-Path $InstallRoot 'Uninstall.cmd')"
# Fixed line: WSL mirrored mode and firewall rules, each explained and
# confirmed first (one administrator confirmation). An update asks nothing.
if (!$NoFixedLineNetwork) {
    try {
        . (Join-Path $InstallRoot 'FixedLineNetwork.ps1')
        $null = Enable-DenwaMateFixedLineNetwork
    } catch {
        Write-Host "固定電話の通信の設定を完了できませんでした: $($_.Exception.Message)" -ForegroundColor Yellow
        Write-Host "  あとで $(Join-Path $InstallRoot 'Enable-FixedLine.cmd') を実行できます。" -ForegroundColor Yellow
    }
}
$outdated = $false
try {
    . (Join-Path $InstallRoot 'PhoneWorker.ps1')
    $outdated = (Get-DenwaMateWorkerStatus -InstallRoot $InstallRoot).State -eq 'outdated'
} catch { Write-Host "通話workerの登録状態を確認できませんでした: $($_.Exception.Message)" -ForegroundColor Yellow }
if ($outdated) {
    Write-Host '  古い版の通話workerが登録されています。DenwaMateを起動すると入れ替えの確認画面が出るので、内容を読んで「はい」を選んでください。' -ForegroundColor Yellow
} elseif (!$receipt.phone_worker_registered) {
    Write-Host '  スマホ受付の通話workerは未登録です。DenwaMateを起動すると、登録するかを確認する画面が出ます。'
}
if ($worker -eq 'restore-failed') {
    Write-Host 'DenwaMateは導入しましたが、通話workerが登録されていない状態です。次にDenwaMateを起動すると、登録し直す案内が出ます。' -ForegroundColor Red
    exit 6
}
exit 0
