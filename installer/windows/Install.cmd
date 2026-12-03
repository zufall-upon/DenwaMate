@echo off
rem Start Windows PowerShell with its own module path, even from a pwsh terminal.
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" %*
set DENWAMATE_INSTALL=%ERRORLEVEL%
pause
exit /b %DENWAMATE_INSTALL%
