@echo off
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0StartOffline.ps1"
if errorlevel 1 pause
