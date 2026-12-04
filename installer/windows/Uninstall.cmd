@echo off
rem Without options the tray application shows this without a console window.
if "%~1"=="" if exist "%~dp0DenwaMate.exe" (start "" "%~dp0DenwaMate.exe" --uninstall & exit)
set "PSModulePath=" & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall.ps1" %* & pause & exit
