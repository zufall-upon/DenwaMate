@set "PSModulePath=" & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall.ps1" %* & pause & exit /b
