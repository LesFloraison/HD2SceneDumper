@echo off
setlocal
cd /d "%~dp0"
if not exist "settings.json" (
    call "%~dp0Setup.cmd"
    if errorlevel 1 exit /b 1
    if not exist "settings.json" exit /b 0
)
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -Command "$ErrorActionPreference='Stop'; $py=$null; if (Test-Path -LiteralPath settings.json) { $py=(Get-Content -LiteralPath settings.json -Encoding UTF8 -Raw | ConvertFrom-Json).python }; if (!$py) { $py=(Get-Command python.exe).Source }; $win=Join-Path (Split-Path -Parent $py) 'pythonw.exe'; if(Test-Path -LiteralPath $win){ $py=$win }; Start-Process -FilePath $py -ArgumentList '-B','scene_studio.py' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden"
if errorlevel 1 pause
