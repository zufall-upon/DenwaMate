@echo off
rem Without options the tray application shows this without a console window.
if "%~1"=="" if exist "%~dp0DenwaMate.exe" (start "" "%~dp0DenwaMate.exe" --enable-phone & exit /b)
rem Start Windows PowerShell with its own module path, even from a pwsh terminal.
set "PSModulePath="
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Enable-PhoneReception.ps1" %*
set DENWAMATE_ENABLE=%ERRORLEVEL%
pause
exit /b %DENWAMATE_ENABLE%