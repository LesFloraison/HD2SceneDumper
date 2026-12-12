@echo off
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0OpenLatest.ps1" -Wait
if errorlevel 1 pause
