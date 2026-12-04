param([Parameter(Mandatory=$true)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
# Build the Windows tray application (DenwaMate.exe) with the C# compiler of the
# Visual Studio Build Tools. It only builds; nothing is installed or started.
$dest = [IO.Path]::GetFullPath($OutputDirectory)
$exe = Join-Path $dest 'DenwaMate.exe'
if ([IO.File]::Exists($exe)) { throw 'DenwaMate.exe already exists in the output directory' }
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$install = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$install) { throw 'Visual Studio Build Tools are required' }
$csc = Join-Path $install 'MSBuild\Current\Bin\Roslyn\csc.exe'
$null = New-Item -ItemType Directory -Force -Path $dest
# The single icon file; replace denwamate.ico to change every icon.
$icon = Join-Path $PSScriptRoot 'denwamate.ico'
& $csc /nologo /target:winexe /platform:anycpu /optimize+ /warnaserror+ /deterministic+ /utf8output /codepage:65001 `
    "/pathmap:$PSScriptRoot=." "/out:$exe" "/win32icon:$icon" "/resource:$icon,denwamate.ico" `
    "/win32manifest:$(Join-Path $PSScriptRoot 'app.manifest')" `
    /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll `
    (Join-Path $PSScriptRoot 'DenwaMateTray.cs')
if ($LASTEXITCODE) { throw 'tray application build failed' }
Write-Output "tray application built: $exe"