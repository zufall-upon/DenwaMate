@echo off
rem Allow calls from the Hikari Denwa router: WSL mirrored mode and firewall rules.
rem Without options the tray application shows this without a console window.
if "%~1"=="" if exist "%~dp0DenwaMate.exe" (start "" "%~dp0DenwaMate.exe" --enable-fixed-line & exit /b)
rem Start Windows PowerShell with its own module path, even from a pwsh terminal.
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Enable-FixedLine.ps1" -Console
pause