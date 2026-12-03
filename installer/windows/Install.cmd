@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" %*
set DENWAMATE_INSTALL=%ERRORLEVEL%
pause
exit /b %DENWAMATE_INSTALL%
