@echo off
rem Start Windows PowerShell with its own module path, even from a pwsh terminal.
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Enable-PhoneReception.ps1" %*
set DENWAMATE_ENABLE=%ERRORLEVEL%
pause
exit /b %DENWAMATE_ENABLE%