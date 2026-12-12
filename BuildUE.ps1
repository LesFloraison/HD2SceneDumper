param([string]$Engine = 'D:\Epic\UE_5.6')
$ErrorActionPreference = "Stop"
& "$Engine\Engine\Build\BatchFiles\Build.bat" SceneDumperEditor Win64 Development "-Project=$PSScriptRoot\UE\SceneDumper.uproject" -WaitMutex -NoHotReloadFromIDE -MaxParallelActions=6
if ($LASTEXITCODE) { throw "UnrealBuildTool exited $LASTEXITCODE" }
