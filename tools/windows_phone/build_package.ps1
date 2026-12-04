param([Parameter(Mandatory=$true)][string]$OutputDirectory,
      [string]$ClosingFile)
$ErrorActionPreference = 'Stop'
if (!$PSBoundParameters.ContainsKey('ClosingFile')) {
    $ClosingFile=Join-Path $PSScriptRoot '../../fixtures/reception-closing.wav'
}
# Build the loose package only. Never install, sign, register a phone, or
# modify an execution alias. Require a new directory, preserving prior runs.
$dest = [IO.Path]::GetFullPath($OutputDirectory)
if ([IO.Directory]::Exists($dest) -or [IO.File]::Exists($dest)) { throw 'New package destination required' }
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$install = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$install) { throw 'MSVC x64 build tools are required' }
$bat = Join-Path $install 'VC\Auxiliary\Build\vcvars64.bat'
$src = Join-Path $PSScriptRoot 'worker.cpp'
$manifest = Join-Path $PSScriptRoot 'AppxManifest.xml'
$manifestBytes = [IO.File]::ReadAllBytes($manifest)
$xml = [xml]::new()
$xml.XmlResolver = $null
$stream = [IO.MemoryStream]::new($manifestBytes)
try { $xml.Load($stream) } finally { $stream.Dispose() }
$identity = $xml.SelectSingleNode("/*[local-name()='Package']/*[local-name()='Identity']")
$apps = $xml.SelectNodes("//*[local-name()='Application']")
if (!$identity -or $apps.Count -ne 1 -or $apps[0].GetAttribute('Executable') -cne 'inspect.exe') {
    throw 'Unexpected phone worker manifest'
}
function WideLiteral([string]$value) {
    if (!$value -or $value.Length -gt 1024) { throw 'Missing worker identity' }
    return 'L"' + (($value.ToCharArray() | ForEach-Object { '\x{0:x4}' -f [int]$_ }) -join '') + '"'
}
$pins = 'constexpr wchar_t WorkerName[]=' + (WideLiteral $identity.GetAttribute('Name')) + ";`n" +
        'constexpr wchar_t WorkerPublisher[]=' + (WideLiteral $identity.GetAttribute('Publisher')) + ";`n" +
        'constexpr wchar_t WorkerApp[]=' + (WideLiteral $apps[0].GetAttribute('Id')) + ';'
if ((Get-FileHash -LiteralPath $ClosingFile).Hash -ine '8e8d55bfc74ab88d1872ecc946c0d060febb78fbfbcc81201ff99e3e4eafa6b4') {
    throw 'Unexpected closing audio asset'
}
$null = New-Item -ItemType Directory -Path $dest
Push-Location -LiteralPath $dest
try {
    $csc=Join-Path $install 'MSBuild\Current\Bin\Roslyn\csc.exe'
    & $csc /nologo /target:library /optimize+ /warnaserror+ /deterministic+ "/pathmap:$PSScriptRoot=." /out:NormalRelay.dll `
        (Join-Path $PSScriptRoot 'NormalRelay.cs') (Join-Path $PSScriptRoot 'WorkerAlias.cs')
    if ($LASTEXITCODE) {throw 'PowerShell relay build failed'}
    $template=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'normal_parent.ps1')).Replace("`r`n","`n")
    $alias=$apps[0].SelectSingleNode(".//*[local-name()='ExecutionAlias']").GetAttribute('Alias')
    $parent=$template.Replace('@PACKAGE_NAME@',$identity.GetAttribute('Name')).Replace(
        '@PACKAGE_PUBLISHER@',$identity.GetAttribute('Publisher')).Replace('@APP_ID@',$apps[0].GetAttribute('Id')).Replace(
        '@ALIAS@',$alias).Replace('@RELAY_HASH@',(Get-FileHash NormalRelay.dll).Hash.ToLowerInvariant())
    $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($parent))
    $sha=[Security.Cryptography.SHA256]::Create()
    try {$hash=$sha.ComputeHash([Text.Encoding]::Unicode.GetBytes($encoded))} finally {$sha.Dispose()}
    $pins+="`nconstexpr unsigned char ParentCommandHash[]={"+($hash -join ',')+'};'
    [IO.File]::WriteAllText((Join-Path $dest 'worker_identity.hpp'),$pins)
    & cmd.exe /d /c "call `"$bat`" >nul && cl /nologo /std:c++17 /EHsc /W4 /WX /permissive- /utf-8 /O2 /MT /DWIN32_LEAN_AND_MEAN /DNOMINMAX /FIworker_identity.hpp /I. `"$src`" /Fo:worker.obj /Fe:inspect.exe /link /Brepro /INCREMENTAL:NO /SUBSYSTEM:WINDOWS /ENTRY:wmainCRTStartup windowsapp.lib OneCore.lib crypt32.lib advapi32.lib setupapi.lib ksuser.lib user32.lib"
    if ($LASTEXITCODE) { throw 'worker build failed' }
    # The worker is a windowless (GUI subsystem) program, so activation opens no
    # console window; piping makes PowerShell wait for its exit code.
    & '.\inspect.exe' | Out-Null
    if ($LASTEXITCODE -ne 2) { throw 'worker accepted an unsolicited launch' }
    $null = New-Item -ItemType Directory -Path 'Assets'
    foreach ($name in 'Logo150.png','Logo44.png','StoreLogo.png') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Assets\$name") -Destination 'Assets'
    }
    Copy-Item -LiteralPath $ClosingFile -Destination 'Assets/reception-closing.wav'
    & '.\inspect.exe' --check-closing-asset | Out-Null
    if ($LASTEXITCODE) { throw 'packaged closing format rejected' }
    # Publish the manifest last; a partial build is not an installable package.
    [IO.File]::WriteAllBytes((Join-Path $dest 'AppxManifest.xml'),$manifestBytes)
    Write-Output 'phone worker package built; not installed or activated'
} finally {
    if ([IO.File]::Exists((Join-Path $dest 'worker.obj'))) { [IO.File]::Delete((Join-Path $dest 'worker.obj')) }
    [IO.File]::Delete((Join-Path $dest 'worker_identity.hpp'))
    Pop-Location
}
