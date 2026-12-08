# DenwaMate fixed-line (Hikari Denwa router) network settings on Windows + WSL.
#
# Dot-source for the functions, or run elevated with -Action add|remove.
#  - %USERPROFILE%\.wslconfig: [wsl2] networkingMode=mirrored, so that the
#    router can reach the PC's IP extension inside WSL. Other settings stay as
#    they are; removal reverts only what DenwaMate changed (see the record).
#  - Windows Defender Firewall and Hyper-V firewall (WSL) inbound rules for the
#    fixed SIP and RTP ports, allowed only from the PC's local subnet.
# Windows PowerShell 5.1 or later.
param(
    [ValidateSet('', 'add', 'remove')][string]$Action = '',
    [string]$Subnets = '',
    [string]$ResultPath = ''
)

$DenwaMateNetworkScript = $MyInvocation.MyCommand.Path
$DenwaMateWslCreator = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
$DenwaMateRulePrefix = 'DenwaMate-FixedLine'
# Must match tools/fixed_line.py SIP_PORT and RTP_START..RTP_START+RTP_SPAN.
$DenwaMateFixedLinePorts = @(
    @{ Name = 'SIP'; Port = '5062'; Display = 'DenwaMate 固定電話 (SIP)' },
    @{ Name = 'RTP'; Port = '21000-21020'; Display = 'DenwaMate 固定電話 (音声)' })

function Get-DenwaMateNetworkStatePath([string]$StateDir) {
    if (!$StateDir) { $StateDir = Join-Path $env:LOCALAPPDATA 'DenwaMate' }
    return (Join-Path $StateDir 'fixed-line-network.json')
}

function Read-DenwaMateNetworkState([string]$StateDir) {
    $path = Get-DenwaMateNetworkStatePath $StateDir
    if (!(Test-Path -LiteralPath $path)) { return $null }
    return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function Write-DenwaMateNetworkState([string]$StateDir, $State) {
    $path = Get-DenwaMateNetworkStatePath $StateDir
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path)
    [IO.File]::WriteAllText($path, ($State | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
}

function Read-DenwaMateLines([string]$Path) {
    if (!(Test-Path -LiteralPath $Path)) { return $null }
    $text = [IO.File]::ReadAllText($Path)
    if ($text.Length -and $text[0] -eq [char]0xFEFF) { $text = $text.Substring(1) }
    $lines = New-Object Collections.Generic.List[string]
    if ($text.Length) { foreach ($line in ($text -split "\r?\n")) { $lines.Add($line) } }
    # A final line break leaves one empty element: it is restored on writing.
    if ($lines.Count -and $lines[$lines.Count - 1] -eq '') { $lines.RemoveAt($lines.Count - 1) }
    return , $lines
}

function Write-DenwaMateLines([string]$Path, $Lines) {
    $text = if ($Lines.Count) { ($Lines -join "`r`n") + "`r`n" } else { '' }
    [IO.File]::WriteAllText($Path, $text, (New-Object Text.UTF8Encoding $false))
}

# Where [wsl2] networkingMode is: section header index, key index, its value
# and the index where the section ends (the next header or the end).
function Find-DenwaMateNetworkingMode($Lines) {
    $found = @{ Section = -1; Key = -1; Value = $null; End = $Lines.Count }
    $inside = $false
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        $line = $Lines[$i]
        if ($line -match '^\s*\[([^\]]*)\]\s*(?:[#;].*)?$') {
            if ($inside) { $found.End = $i; break }
            if ($matches[1].Trim() -ieq 'wsl2' -and $found.Section -lt 0) { $found.Section = $i; $inside = $true }
            continue
        }
        if ($inside -and $found.Key -lt 0 -and $line -match '^\s*networkingMode\s*=\s*([^#;]*?)\s*(?:[#;].*)?$') {
            $found.Key = $i; $found.Value = $matches[1]
        }
    }
    return $found
}

function Test-DenwaMateMirrored([string]$HomeDir) {
    $lines = Read-DenwaMateLines (Join-Path $HomeDir '.wslconfig')
    if ($null -eq $lines) { return $false }
    $found = Find-DenwaMateNetworkingMode $lines
    return ($found.Key -ge 0 -and $found.Value -ieq 'mirrored')
}

# Set networkingMode=mirrored and return what was changed, for Restore.
function Set-DenwaMateMirrored([string]$HomeDir) {
    $path = Join-Path $HomeDir '.wslconfig'
    $lines = Read-DenwaMateLines $path
    $record = [ordered]@{ path = $path; action = $null; previous = $null; backup = $null }
    if ($null -eq $lines) {
        $lines = New-Object Collections.Generic.List[string]
        $lines.Add('[wsl2]'); $lines.Add('networkingMode=mirrored')
        Write-DenwaMateLines $path $lines
        $record.action = 'created-file'
        return $record
    }
    $found = Find-DenwaMateNetworkingMode $lines
    if ($found.Key -ge 0 -and $found.Value -ieq 'mirrored') { $record.action = 'already'; return $record }
    $backup = "$path.denwamate-backup"
    for ($n = 2; Test-Path -LiteralPath $backup; $n++) { $backup = "$path.denwamate-backup-$n" }
    Copy-Item -LiteralPath $path -Destination $backup
    $record.backup = $backup
    if ($found.Key -ge 0) {
        $record.previous = $lines[$found.Key]
        $lines[$found.Key] = 'networkingMode=mirrored'
        $record.action = 'changed'
    } elseif ($found.Section -ge 0) {
        $lines.Insert($found.Section + 1, 'networkingMode=mirrored')
        $record.action = 'added'
    } else {
        if ($lines.Count -and $lines[$lines.Count - 1].Trim()) { $lines.Add('') }
        $lines.Add('[wsl2]'); $lines.Add('networkingMode=mirrored')
        $record.action = 'section-added'
    }
    Write-DenwaMateLines $path $lines
    return $record
}

# Revert only DenwaMate's own change; a value the person changed since is kept.
# Returns 'reverted', 'unchanged' (nothing of ours) or 'kept' (changed since).
function Restore-DenwaMateMirrored($Record) {
    if (!$Record -or $Record.action -eq 'already' -or !$Record.action) { return 'unchanged' }
    $path = [string]$Record.path
    $lines = Read-DenwaMateLines $path
    if ($null -eq $lines) { return 'unchanged' }
    $found = Find-DenwaMateNetworkingMode $lines
    if ($found.Key -lt 0 -or $found.Value -ine 'mirrored') { return 'kept' }
    if ($Record.action -eq 'changed') {
        $lines[$found.Key] = [string]$Record.previous
        Write-DenwaMateLines $path $lines
        return 'reverted'
    }
    $lines.RemoveAt($found.Key)
    if ($Record.action -in @('section-added', 'created-file')) {
        $found = Find-DenwaMateNetworkingMode $lines
        $content = @()
        for ($i = $found.Section + 1; $i -lt $found.End; $i++) {
            if ($lines[$i].Trim() -and $lines[$i] -notmatch '^\s*[#;]') { $content += $lines[$i] }
        }
        if ($found.Section -ge 0 -and !$content.Count) {
            for ($i = $found.End - 1; $i -ge $found.Section; $i--) { $lines.RemoveAt($i) }
            # The blank line DenwaMate put before its section.
            if ($found.Section -gt 0 -and $found.Section -eq $lines.Count -and !$lines[$found.Section - 1].Trim()) {
                $lines.RemoveAt($found.Section - 1)
            }
        }
        if ($Record.action -eq 'created-file' -and !@($lines | Where-Object { $_.Trim() }).Count) {
            Remove-Item -LiteralPath $path
            return 'reverted'
        }
    }
    Write-DenwaMateLines $path $lines
    return 'reverted'
}

function Test-DenwaMatePrivateIPv4([Net.IPAddress]$Address) {
    $b = $Address.GetAddressBytes()
    return ($b[0] -eq 10 -or ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or ($b[0] -eq 192 -and $b[1] -eq 168))
}

# The private IPv4 subnets of the connected interfaces that have a default
# gateway: where the router (HGW) is.
function Get-DenwaMateLanSubnets {
    $result = @()
    foreach ($config in @(Get-NetIPConfiguration -ErrorAction SilentlyContinue)) {
        if (!$config.IPv4DefaultGateway -or ($config.NetAdapter -and $config.NetAdapter.Status -ne 'Up')) { continue }
        foreach ($entry in @($config.IPv4Address)) {
            $address = [Net.IPAddress]::Parse([string]$entry.IPAddress)
            $length = [int]$entry.PrefixLength
            if (!(Test-DenwaMatePrivateIPv4 $address) -or $length -lt 8 -or $length -gt 30) { continue }
            $bytes = $address.GetAddressBytes()
            for ($i = 0; $i -lt 4; $i++) {
                $bits = [math]::Max(0, [math]::Min(8, $length - 8 * $i))
                $bytes[$i] = $bytes[$i] -band ((0xFF -shl (8 - $bits)) -band 0xFF)
            }
            $result += ('{0}/{1}' -f ([Net.IPAddress]$bytes).ToString(), $length)
        }
    }
    return @($result | Select-Object -Unique)
}

function Test-DenwaMateSubnet([string]$Subnet) {
    if ($Subnet -notmatch '^(\d{1,3}(?:\.\d{1,3}){3})/(\d{1,2})$') { return $false }
    $address = $null
    if (![Net.IPAddress]::TryParse($matches[1], [ref]$address)) { return $false }
    $length = [int]$matches[2]
    return ((Test-DenwaMatePrivateIPv4 $address) -and $length -ge 8 -and $length -le 30)
}

# Administrator only. Creates (or refreshes) DenwaMate's own rules.
function Add-DenwaMateFirewallRules([string[]]$Subnets) {
    $Subnets = @($Subnets | Where-Object { $_ })
    if (!$Subnets.Count -or @($Subnets | Where-Object { !(Test-DenwaMateSubnet $_) }).Count) {
        throw 'local subnet required'
    }
    $created = [ordered]@{ defender = @(); hyperv = @(); subnets = $Subnets }
    foreach ($spec in $DenwaMateFixedLinePorts) {
        $name = "$DenwaMateRulePrefix-$($spec.Name)"
        if (Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue) { Remove-NetFirewallRule -Name $name }
        $null = New-NetFirewallRule -Name $name -DisplayName $spec.Display -Direction Inbound -Action Allow `
            -Protocol UDP -LocalPort $spec.Port -RemoteAddress $Subnets -Profile Any
        $created.defender += $name
    }
    if (Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue) {
        foreach ($spec in $DenwaMateFixedLinePorts) {
            $name = "$DenwaMateRulePrefix-WSL-$($spec.Name)"
            if (Get-NetFirewallHyperVRule -Name $name -ErrorAction SilentlyContinue) { Remove-NetFirewallHyperVRule -Name $name }
            $null = New-NetFirewallHyperVRule -Name $name -DisplayName "$($spec.Display) WSL" -Direction Inbound `
                -VMCreatorId $DenwaMateWslCreator -Protocol UDP -LocalPorts $spec.Port -RemoteAddresses $Subnets -Action Allow
            $created.hyperv += $name
        }
    }
    return $created
}

# Administrator only. Removes only DenwaMate's own rules (by their names).
function Remove-DenwaMateFirewallRules {
    $removed = @()
    foreach ($spec in $DenwaMateFixedLinePorts) {
        $name = "$DenwaMateRulePrefix-$($spec.Name)"
        if (Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue) { Remove-NetFirewallRule -Name $name; $removed += $name }
        if (Get-Command Remove-NetFirewallHyperVRule -ErrorAction SilentlyContinue) {
            $name = "$DenwaMateRulePrefix-WSL-$($spec.Name)"
            if (Get-NetFirewallHyperVRule -Name $name -ErrorAction SilentlyContinue) { Remove-NetFirewallHyperVRule -Name $name; $removed += $name }
        }
    }
    return $removed
}

# Run this script elevated for add/remove: one administrator confirmation.
function Invoke-DenwaMateFirewallElevated([string]$Action, [string[]]$Subnets) {
    $result = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-firewall-' + [guid]::NewGuid().ToString('N') + '.json')
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $DenwaMateNetworkScript + '"'), '-Action', $Action,
        '-ResultPath', ('"' + $result + '"'))
    if ($Subnets) { $arguments += @('-Subnets', (@($Subnets) -join ',')) }
    try {
        $process = Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -Verb RunAs -Wait -PassThru -WindowStyle Hidden
    } catch {
        return [pscustomobject]@{ ok = $false; error = 'cancelled' }
    }
    if (!(Test-Path -LiteralPath $result)) { return [pscustomobject]@{ ok = $false; error = "no-result ($($process.ExitCode))" } }
    try { return (Get-Content -LiteralPath $result -Raw -Encoding UTF8 | ConvertFrom-Json) }
    finally { Remove-Item -LiteralPath $result -ErrorAction SilentlyContinue }
}

function Test-DenwaMateMirroredSupported {
    # Mirrored networking needs Windows 11 22H2 (build 22621) or later.
    return ([Environment]::OSVersion.Version.Build -ge 22621)
}

function Test-DenwaMateFirewallPresent($Firewall) {
    if (!$Firewall) { return $false }
    foreach ($name in @($Firewall.defender)) { if (!(Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue)) { return $false } }
    if (@($Firewall.hyperv).Count -and (Get-Command Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue)) {
        foreach ($name in @($Firewall.hyperv)) { if (!(Get-NetFirewallHyperVRule -Name $name -ErrorAction SilentlyContinue)) { return $false } }
    }
    return $true
}

# Who can answer a question here: 'gui' (DenwaMate.exe shows yes/no for an
# @@ASK line and writes the answer to standard input), 'console' (a person at a
# terminal) or $null (nobody: an update, a redirected or non-interactive run).
function Get-DenwaMateAnswerChannel {
    if ($env:DENWAMATE_GUI -eq '1') { return 'gui' }
    if (![Environment]::UserInteractive) { return $null }
    try { if ([Console]::IsInputRedirected) { return $null } } catch { return $null }
    foreach ($argument in [Environment]::GetCommandLineArgs()) {
        if ($argument -match '^[-/]noni') { return $null }
    }
    return 'console'
}

# A question nobody can answer is never waited for: it counts as "not now".
function Read-DenwaMateYes([string]$Question) {
    $channel = Get-DenwaMateAnswerChannel
    if ($channel -eq 'gui') {
        [Console]::Out.WriteLine('@@ASK:' + $Question.Trim() + ' 「はい」を選ぶと進みます')
        [Console]::Out.Flush()
        $answer = [Console]::In.ReadLine()
        return ([string]$answer).Trim([char]0xFEFF, ' ') -match '^(y|yes|はい)$'
    }
    if ($channel -ne 'console') { return $false }
    return ((Read-Host $Question) -match '^\s*(y|yes|はい)\s*$')
}

# Explain, ask and apply. Install.ps1 and Enable-FixedLine.cmd use this. An
# update finds its earlier record and asks nothing again.
function Enable-DenwaMateFixedLineNetwork([string]$HomeDir = $env:USERPROFILE, [string]$StateDir = '',
                                         [scriptblock]$Ask = $null, [switch]$DeferRestart) {
    if (!$Ask) {
        if (!(Get-DenwaMateAnswerChannel)) {
            # Nobody can answer here (for example an update): change nothing now.
            Write-Host '固定電話の通信の設定は、あとで受付画面の準備から行います（ここでは何も変えません）。'
            return $null
        }
        $Ask = { param($question) Read-DenwaMateYes $question }
    }
    $old = Read-DenwaMateNetworkState $StateDir
    $state = [ordered]@{ wslconfig = $null; firewall = $null }
    if ($old) { $state.wslconfig = $old.wslconfig; $state.firewall = $old.firewall }
    $restart = $false
    Write-Host ''
    Write-Host '固定電話（ひかり電話のルーター）で受けるための設定です。'
    if (!(Test-DenwaMateMirroredSupported)) {
        Write-Host '  このWindowsはWSLのミラーモードに対応していません（Windows 11 22H2以降が必要です）。固定電話の受付は使えません。スマホ受付は使えます。' -ForegroundColor Yellow
    } elseif (Test-DenwaMateMirrored $HomeDir) {
        Write-Host '  WSLのネットワークは、すでにミラーモードです。'
    } else {
        Write-Host '  ルーターからこのPCの内線に電話を届けるため、WSLのネットワークを「ミラーモード」にします。'
        Write-Host "  変更するファイル: $(Join-Path $HomeDir '.wslconfig')（[wsl2] networkingMode=mirrored の1行だけ。ほかの設定はそのままです）"
        Write-Host '  影響: このPCのすべてのWSL（DenwaMate以外のLinuxも）のネットワークがミラーモードになります。'
        Write-Host '        反映にはWSLの再起動が必要で、そのとき動いているWSLはすべて止まります。'
        Write-Host '  DenwaMateを削除すると、この1行だけを元に戻します。'
        if (& $Ask '  ミラーモードにしますか？ [y/N]') {
            $state.wslconfig = Set-DenwaMateMirrored $HomeDir
            Write-DenwaMateNetworkState $StateDir $state
            $restart = $true
            Write-Host '  .wslconfig を変更しました。' -ForegroundColor Green
        } else {
            Write-Host '  変更しませんでした。固定電話で受けるときは、あとで「固定電話の通信を許可する」を実行してください。' -ForegroundColor Yellow
        }
    }
    if (Test-DenwaMateFirewallPresent $state.firewall) {
        Write-Host '  ファイアウォールの許可は設定済みです。'
    } else {
        $subnets = @(Get-DenwaMateLanSubnets)
        if (!$subnets.Count) {
            Write-Host '  ルーターのネットワークが見つからないため、ファイアウォールの許可は追加しませんでした。ネットワークにつないでから「固定電話の通信を許可する」を実行してください。' -ForegroundColor Yellow
        } else {
            Write-Host "  Windowsのファイアウォールに、ルーターのネットワーク（$($subnets -join ', ')）からの通話の通信（UDP 5062 と 21000〜21020）だけを許可します。"
            Write-Host '  管理者の確認画面が1回出ます。DenwaMateを削除すると、この許可も削除します。'
            if (& $Ask '  許可を追加しますか？ [y/N]') {
                $result = Invoke-DenwaMateFirewallElevated 'add' $subnets
                if ($result.ok) {
                    $state.firewall = [ordered]@{ defender = @($result.rules.defender); hyperv = @($result.rules.hyperv); subnets = $subnets }
                    Write-DenwaMateNetworkState $StateDir $state
                    Write-Host '  ファイアウォールの許可を追加しました。' -ForegroundColor Green
                } else {
                    Write-Host "  ファイアウォールの許可を追加できませんでした（$($result.error)）。あとで「固定電話の通信を許可する」を実行できます。" -ForegroundColor Yellow
                }
            } else {
                Write-Host '  追加しませんでした。あとで「固定電話の通信を許可する」を実行できます。' -ForegroundColor Yellow
            }
        }
    }
    $state.restart = $false
    if ($restart -and $DeferRestart) {
        # DenwaMate.exe stops its own reception first, then restarts WSL and itself.
        if (& $Ask '  WSLを今すぐ再起動して反映しますか？（DenwaMateと、動いているWSLはすべていったん止まり、DenwaMateは自動で起動し直します） [y/N]') {
            $state.restart = $true
        } else {
            Write-Host '  あとでPCを再起動すると反映されます。' -ForegroundColor Yellow
        }
    } elseif ($restart) {
        if (& $Ask '  WSLを今すぐ再起動して反映しますか？（動いているWSLはすべて止まります） [y/N]') {
            & wsl.exe --shutdown
            Write-Host '  WSLを再起動しました。' -ForegroundColor Green
        } else {
            Write-Host '  あとでWSLを再起動してください（PowerShellで wsl --shutdown、またはPCの再起動）。' -ForegroundColor Yellow
        }
    }
    return $state
}

# Full removal: revert DenwaMate's .wslconfig line and remove its rules.
function Disable-DenwaMateFixedLineNetwork([string]$StateDir = '') {
    $state = Read-DenwaMateNetworkState $StateDir
    if (!$state) { return 'none' }
    $left = [ordered]@{ wslconfig = $null; firewall = $null }
    if ($state.wslconfig) {
        $outcome = Restore-DenwaMateMirrored $state.wslconfig
        if ($outcome -eq 'reverted') { Write-Host '.wslconfig のDenwaMateの変更を元に戻しました（反映はWSLの再起動後です）。' }
        elseif ($outcome -eq 'kept') { Write-Host '.wslconfig のネットワーク設定は、導入後に変更されていたため、そのままにしました。' }
    }
    if ($state.firewall) {
        Write-Host 'ファイアウォールのDenwaMateの許可を削除します。管理者の確認画面が1回出ます。'
        $result = Invoke-DenwaMateFirewallElevated 'remove' @()
        if ($result.ok) { Write-Host 'ファイアウォールの許可を削除しました。' }
        else {
            Write-Host "ファイアウォールの許可を削除できませんでした（$($result.error)）。Windowsの「セキュリティが強化された Windows Defender ファイアウォール」で、名前が DenwaMate-FixedLine で始まる規則を削除してください。" -ForegroundColor Yellow
            $left.firewall = $state.firewall
        }
    }
    $path = Get-DenwaMateNetworkStatePath $StateDir
    if ($left.firewall) { Write-DenwaMateNetworkState $StateDir $left; return 'partial' }
    Remove-Item -LiteralPath $path -ErrorAction SilentlyContinue
    return 'removed'
}
if ($Action) {
    $output = [ordered]@{ ok = $false }
    try {
        if ($Action -eq 'add') { $output.rules = Add-DenwaMateFirewallRules ($Subnets.Split(',')) }
        else { $output.removed = @(Remove-DenwaMateFirewallRules) }
        $output.ok = $true
    } catch { $output.error = $_.Exception.Message }
    if ($ResultPath) { [IO.File]::WriteAllText($ResultPath, ($output | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false)) }
    if ($output.ok) { exit 0 } else { exit 1 }
}