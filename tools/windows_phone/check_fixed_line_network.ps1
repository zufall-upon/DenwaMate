# Desk checks for the fixed-line network settings (installer/windows/FixedLineNetwork.ps1).
# A temporary fake HOME and fake firewall/WSL commands only: this PC's
# .wslconfig, firewall and WSL are never read or changed.
$ErrorActionPreference = 'Stop'
$script:failures = 0
function Ok([bool]$condition, [string]$name) {
    if ($condition) { Write-Output "ok    $name" } else { Write-Output "FAIL  $name"; $script:failures++ }
}
$network = Join-Path $PSScriptRoot '..\..\installer\windows\FixedLineNetwork.ps1'
if (!(Test-Path -LiteralPath $network)) { Write-Output 'FAIL  FixedLineNetwork.ps1 is missing'; exit 1 }
. $network

$root = Join-Path ([IO.Path]::GetTempPath()) ('denwamate-network-desk-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $root
$NoBom = New-Object Text.UTF8Encoding $false
function New-Home([string]$name, [object]$content) {
    $dir = Join-Path $root $name
    $null = New-Item -ItemType Directory -Path $dir
    if ($null -ne $content) { [IO.File]::WriteAllText((Join-Path $dir '.wslconfig'), $content, $NoBom) }
    return $dir
}
function Read-Config([string]$dir) { [IO.File]::ReadAllText((Join-Path $dir '.wslconfig')) }

# Fake firewall cmdlets: functions take precedence over the real cmdlets.
$script:rules = @{}; $script:hvRules = @{}; $script:calls = @()
function Get-NetFirewallRule { param([string]$Name, $ErrorAction) if ($script:rules.ContainsKey($Name)) { $script:rules[$Name] } }
function New-NetFirewallRule {
    param($Name, $DisplayName, $Direction, $Action, $Protocol, $LocalPort, $RemoteAddress, $Profile)
    $script:calls += "new $Name"
    $script:rules[$Name] = [pscustomobject]@{ Name = $Name; Direction = $Direction; Action = $Action; Protocol = $Protocol
        LocalPort = $LocalPort; RemoteAddress = @($RemoteAddress); Profile = $Profile }
}
function Remove-NetFirewallRule { param([string]$Name) $script:calls += "remove $Name"; $script:rules.Remove($Name) }
function Get-NetFirewallHyperVRule { param([string]$Name, $ErrorAction) if ($script:hvRules.ContainsKey($Name)) { $script:hvRules[$Name] } }
function New-NetFirewallHyperVRule {
    param($Name, $DisplayName, $Direction, $VMCreatorId, $Protocol, $LocalPorts, $RemoteAddresses, $Action)
    $script:hvRules[$Name] = [pscustomobject]@{ Name = $Name; VMCreatorId = $VMCreatorId; LocalPorts = $LocalPorts
        RemoteAddresses = @($RemoteAddresses); Direction = $Direction; Action = $Action }
}
function Remove-NetFirewallHyperVRule { param([string]$Name) $script:hvRules.Remove($Name) }
function Get-NetIPConfiguration {
    param($ErrorAction)
    @([pscustomobject]@{ IPv4DefaultGateway = @{ NextHop = '192.168.1.1' }; NetAdapter = @{ Status = 'Up' }
            IPv4Address = @([pscustomobject]@{ IPAddress = '192.168.1.23'; PrefixLength = 24 }) },
      [pscustomobject]@{ IPv4DefaultGateway = $null; NetAdapter = @{ Status = 'Up' }
            IPv4Address = @([pscustomobject]@{ IPAddress = '172.28.0.1'; PrefixLength = 20 }) },
      [pscustomobject]@{ IPv4DefaultGateway = @{ NextHop = '203.0.113.1' }; NetAdapter = @{ Status = 'Up' }
            IPv4Address = @([pscustomobject]@{ IPAddress = '203.0.113.5'; PrefixLength = 24 }) })
}
$script:wsl = @()
function wsl.exe { $script:wsl += ($args -join ' ') }
# The elevated child runs this script with -Action; here the same functions run in-process.
$script:elevations = @()
function Invoke-DenwaMateFirewallElevated([string]$Action, [string[]]$Subnets) {
    $script:elevations += $Action
    $out = [ordered]@{ ok = $true }
    if ($Action -eq 'add') { $out.rules = Add-DenwaMateFirewallRules $Subnets } else { $out.removed = @(Remove-DenwaMateFirewallRules) }
    return ([pscustomobject]$out | ConvertTo-Json -Depth 5 | ConvertFrom-Json)
}
try {
    # .wslconfig: every case returns to the exact original after removal.
    $cases = [ordered]@{
        'other-section' = "[experimental]`r`nautoMemoryReclaim=gradual`r`n"
        'wsl2-no-key'   = "# mine`n[wsl2]`nmemory=4GB`nprocessors=2`n[experimental]`nsparseVhd=true`n"
        'wsl2-nat'      = "[WSL2]`r`nmemory=8GB`r`nNetworkingMode = NAT ; chosen`r`nswap=0`r`n"
        'no-final-eol'  = "[wsl2]`r`nmemory=2GB"
    }
    foreach ($name in $cases.Keys) {
        $dir = New-Home $name $cases[$name]
        $record = Set-DenwaMateMirrored $dir
        $text = Read-Config $dir
        Ok (Test-DenwaMateMirrored $dir) "$name : mirrored after the change"
        Ok ((Find-DenwaMateNetworkingMode (Read-DenwaMateLines (Join-Path $dir '.wslconfig'))).Value -eq 'mirrored') "$name : key inside [wsl2]"
        foreach ($line in ($cases[$name] -split "\r?\n" | Where-Object { $_ -and $_ -notmatch 'NetworkingMode' })) {
            Ok ($text.Contains($line)) "$name : kept '$line'"
        }
        Ok ($record.backup -and [IO.File]::ReadAllText($record.backup) -eq $cases[$name]) "$name : backup is the original"
        $outcome = Restore-DenwaMateMirrored ($record | ConvertTo-Json | ConvertFrom-Json)
        $restored = Read-Config $dir
        Ok ($outcome -eq 'reverted') "$name : reverted ($outcome)"
        Ok (($restored -replace "\r\n", "`n").TrimEnd("`n") -eq ($cases[$name] -replace "\r\n", "`n").TrimEnd("`n")) "$name : same settings as before"
    }
    $sectionOrder = Read-DenwaMateLines (Join-Path (New-Home 'order' "[wsl2]`nmemory=4GB`n[experimental]`nx=1`n") '.wslconfig')
    $null = $sectionOrder
    $dir = Join-Path $root 'order'
    $null = Set-DenwaMateMirrored $dir
    $lines = Read-DenwaMateLines (Join-Path $dir '.wslconfig')
    Ok ($lines.IndexOf('networkingMode=mirrored') -lt $lines.IndexOf('[experimental]')) 'key goes into [wsl2], not the next section'

    $dir = New-Home 'none' $null
    $record = Set-DenwaMateMirrored $dir
    Ok ($record.action -eq 'created-file' -and (Test-DenwaMateMirrored $dir)) 'no .wslconfig: created with the one setting'
    Ok ((Restore-DenwaMateMirrored $record) -eq 'reverted' -and !(Test-Path -LiteralPath (Join-Path $dir '.wslconfig'))) 'created file removed again'

    $dir = New-Home 'already' "[wsl2]`r`nnetworkingMode=mirrored`r`n"
    $record = Set-DenwaMateMirrored $dir
    Ok ($record.action -eq 'already' -and !$record.backup) 'already mirrored: no change, no backup'
    Ok ((Restore-DenwaMateMirrored $record) -eq 'unchanged' -and (Test-DenwaMateMirrored $dir)) 'already mirrored: removal leaves it'

    $dir = New-Home 'changed-later' "[wsl2]`r`nnetworkingMode=nat`r`n"
    $record = Set-DenwaMateMirrored $dir
    [IO.File]::WriteAllText((Join-Path $dir '.wslconfig'), "[wsl2]`r`nnetworkingMode=virtioproxy`r`n", $NoBom)
    Ok ((Restore-DenwaMateMirrored $record) -eq 'kept' -and (Read-Config $dir).Contains('virtioproxy')) "a value the person changed later is kept"

    # Firewall rules: only the router's private subnet, both firewalls, only DenwaMate's names.
    Ok ((@(Get-DenwaMateLanSubnets) -join ',') -eq '192.168.1.0/24') 'local subnet: gateway interface, private only'
    $script:rules['Unrelated'] = [pscustomobject]@{ Name = 'Unrelated' }
    $created = Add-DenwaMateFirewallRules @('192.168.1.0/24')
    $sip = $script:rules['DenwaMate-FixedLine-SIP']; $rtp = $script:rules['DenwaMate-FixedLine-RTP']
    Ok ($sip -and $sip.LocalPort -eq '5062' -and $sip.Protocol -eq 'UDP' -and $sip.Direction -eq 'Inbound' -and
        (@($sip.RemoteAddress) -join ',') -eq '192.168.1.0/24') 'Defender SIP rule: UDP 5062 from the subnet'
    Ok ($rtp -and $rtp.LocalPort -eq '21000-21020' -and (@($rtp.RemoteAddress) -join ',') -eq '192.168.1.0/24') 'Defender RTP rule: UDP 21000-21020 from the subnet'
    $hv = $script:hvRules['DenwaMate-FixedLine-WSL-SIP']
    Ok ($hv -and $hv.VMCreatorId -eq '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -and (@($hv.RemoteAddresses) -join ',') -eq '192.168.1.0/24' -and
        $script:hvRules.ContainsKey('DenwaMate-FixedLine-WSL-RTP')) 'Hyper-V firewall rules for WSL from the subnet'
    Ok ($created.defender.Count -eq 2 -and $created.hyperv.Count -eq 2) 'four rules created'
    foreach ($bad in @(@(), @('0.0.0.0/0'), @('8.8.8.0/24'), @('192.168.1.0/31'), @('any'))) {
        $threw = $false
        try { $null = Add-DenwaMateFirewallRules $bad } catch { $threw = $true }
        Ok $threw "refuses subnet [$($bad -join ',')]"
    }
    $removed = @(Remove-DenwaMateFirewallRules)
    Ok ($removed.Count -eq 4 -and $script:rules.ContainsKey('Unrelated') -and $script:rules.Count -eq 1 -and !$script:hvRules.Count) 'removal: only DenwaMate rules'

    # The installer flow: explain, ask, apply; an update asks nothing again; removal reverts.
    $state = Join-Path $root 'state'
    $dir = New-Home 'flow' "[wsl2]`r`nmemory=4GB`r`n"
    $script:questions = @()
    $yes = { param($question) $script:questions += $question; $true }
    $null = Enable-DenwaMateFixedLineNetwork -HomeDir $dir -StateDir $state -Ask $yes 6>$null
    $saved = Read-DenwaMateNetworkState $state
    Ok ($script:questions.Count -eq 3) "install asks three questions: mirrored, firewall, restart ($($script:questions.Count))"
    Ok ((Test-DenwaMateMirrored $dir) -and $saved.wslconfig.action -eq 'added') 'install: mirrored and recorded'
    Ok ($saved.firewall.defender.Count -eq 2 -and $script:elevations.Count -eq 1) 'install: one elevation for both firewalls'
    Ok ($script:wsl -contains '--shutdown') 'install: WSL restarted only after the answer'
    $script:questions = @(); $script:wsl = @()
    $null = Enable-DenwaMateFixedLineNetwork -HomeDir $dir -StateDir $state -Ask $yes 6>$null
    Ok (!$script:questions.Count -and $script:elevations.Count -eq 1 -and !$script:wsl.Count) 'update: nothing asked or changed again'
    Ok ((Read-DenwaMateNetworkState $state).wslconfig.action -eq 'added') 'update: the first record is kept'
    Ok ((Disable-DenwaMateFixedLineNetwork -StateDir $state 6>$null) -eq 'removed') 'removal: done'
    Ok ((Read-Config $dir) -eq "[wsl2]`r`nmemory=4GB`r`n" -and !$script:rules.ContainsKey('DenwaMate-FixedLine-SIP') -and
        !(Test-Path -LiteralPath (Get-DenwaMateNetworkStatePath $state))) 'removal: .wslconfig as before, rules and record gone'
    $dir = New-Home 'declined' "[wsl2]`r`nmemory=4GB`r`n"
    $script:questions = @()
    $null = Enable-DenwaMateFixedLineNetwork -HomeDir $dir -StateDir (Join-Path $root 'state2') -Ask { param($q) $script:questions += $q; $false } 6>$null
    Ok ((Read-Config $dir) -eq "[wsl2]`r`nmemory=4GB`r`n" -and !$script:rules.Count -or $script:rules.Keys -eq @('Unrelated')) 'declined: nothing changed'
    Ok ($script:questions.Count -eq 2) 'declined: no restart question'

    # Nobody to answer (an update, a redirected input): nothing is asked or changed.
    $dir = New-Home 'unanswered' "[wsl2]`r`nmemory=4GB`r`n"
    $script:elevations = @(); $script:wsl = @()
    $result = & { $env:DENWAMATE_GUI = $null; function Get-DenwaMateAnswerChannel { $null }
                  Enable-DenwaMateFixedLineNetwork -HomeDir $dir -StateDir (Join-Path $root 'state3') 6>$null }
    Ok ($null -eq $result -and (Read-Config $dir) -eq "[wsl2]`r`nmemory=4GB`r`n" -and !$script:elevations.Count -and !$script:wsl.Count) 'no answer possible: nothing asked, nothing changed'
    Ok (!(Read-DenwaMateYes 'q') -or (Get-DenwaMateAnswerChannel) -eq 'console') 'a question nobody can answer counts as no'
    # From DenwaMate.exe (DENWAMATE_GUI=1): an @@ASK line, the answer on standard input.
    $probe = Join-Path $root 'ask.ps1'
    [IO.File]::WriteAllText($probe, "[Console]::OutputEncoding = [Text.Encoding]::UTF8`r`n. '$($network.Replace("'", "''"))'`r`nif (Read-DenwaMateYes '  ミラーモードにしますか？ [y/N]') { 'answer=yes' } else { 'answer=no' }", (New-Object Text.UTF8Encoding $true))
    foreach ($reply in 'yes', 'no') {
        $info = New-Object Diagnostics.ProcessStartInfo((Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'), "-NoProfile -ExecutionPolicy Bypass -File `"$probe`"")
        $info.UseShellExecute = $false; $info.CreateNoWindow = $true
        $info.RedirectStandardInput = $true; $info.RedirectStandardOutput = $true
        $info.StandardOutputEncoding = New-Object Text.UTF8Encoding $false
        $info.EnvironmentVariables['DENWAMATE_GUI'] = '1'
        $child = [Diagnostics.Process]::Start($info)
        $line = $child.StandardOutput.ReadLine()
        $child.StandardInput.WriteLine($reply); $child.StandardInput.Close()
        $rest = $child.StandardOutput.ReadToEnd(); $null = $child.WaitForExit(20000)
        Ok ($line -like '@@ASK:*ミラーモードにしますか*' -and $rest.Trim() -eq "answer=$reply") "DenwaMate.exe asks with yes/no buttons ($reply)"
    }
    # From DenwaMate.exe the WSL restart is left to it (it stops its reception first).
    $dir = New-Home 'deferred' "[wsl2]`r`nmemory=4GB`r`n"
    $script:wsl = @(); $script:questions = @()
    $state = Enable-DenwaMateFixedLineNetwork -HomeDir $dir -StateDir (Join-Path $root 'state4') -Ask $yes -DeferRestart 6>$null
    Ok ($state.restart -and !$script:wsl.Count -and $script:questions[-1] -match 'DenwaMate') 'the tray restarts WSL itself after the answer'
    $null = Disable-DenwaMateFixedLineNetwork -StateDir (Join-Path $root 'state4') 6>$null

    # Wiring: the installer never asks; the setup screen starts it through DenwaMate.exe;
    # only a removal (not an update) reverts it.
    $install = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\..\installer\windows\Install.ps1'))
    $uninstall = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\..\installer\windows\Uninstall.ps1'))
    $enable = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\..\installer\windows\Enable-FixedLine.ps1'))
    Ok (!$install.Contains('Enable-DenwaMateFixedLineNetwork') -and $install.Contains("'Enable-FixedLine.ps1'") -and
        $install.Contains('--enable-fixed-line')) 'Install.ps1 never asks; it installs the tray entry'
    Ok ($enable.Contains('-DeferRestart') -and $enable.Contains('exit 20')) 'Enable-FixedLine.ps1 leaves the WSL restart to DenwaMate.exe'
    Ok ($uninstall.Contains('if (!$KeepPhoneWorker -and (Test-Path -LiteralPath $network))') -and $uninstall.Contains('Disable-DenwaMateFixedLineNetwork')) 'Uninstall.ps1 reverts only on removal'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:failures) { Write-Output "FAIL: $script:failures fixed-line network checks"; exit 1 }
Write-Output 'PASS: fixed-line network checks (fake HOME and commands)'
exit 0