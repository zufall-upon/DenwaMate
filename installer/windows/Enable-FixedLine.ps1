# Fixed line (Hikari Denwa router): WSL mirrored mode and the firewall rules.
# DenwaMate.exe runs this (--enable-fixed-line: the tray menu, or the setup
# screen's "ネットワークを設定する") and shows its questions as yes/no buttons.
# Exit 20: the person agreed to restart WSL; DenwaMate.exe stops its reception,
# restarts WSL and starts again. -Console: run from a terminal instead.
param([switch]$Console)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot 'FixedLineNetwork.ps1')
try {
    $state = Enable-DenwaMateFixedLineNetwork -DeferRestart:(!$Console)
} catch {
    Write-Host "固定電話の通信の設定を完了できませんでした: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
if ($null -eq $state) { exit 1 }
if ($state.restart) { exit 20 }
exit 0