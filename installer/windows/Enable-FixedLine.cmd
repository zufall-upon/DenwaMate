@echo off
rem Allow calls from the Hikari Denwa router: WSL mirrored mode and firewall rules.
rem Start Windows PowerShell with its own module path, even from a pwsh terminal.
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "[Console]::OutputEncoding = [Text.Encoding]::UTF8; . '%~dp0FixedLineNetwork.ps1'; $null = Enable-DenwaMateFixedLineNetwork"
pause
