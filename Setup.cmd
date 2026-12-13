@echo off
setlocal
cd /d "%~dp0"
if not "%~1"=="" goto unattended
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install.ps1" -Interactive
set "rc=%errorlevel%"
pause
exit /b %rc%
:unattended
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "%~dp0Install.ps1" %*
exit /b %errorlevel%
