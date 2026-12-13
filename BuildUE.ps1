param([string]$Engine)
$ErrorActionPreference = "Stop"
if (!$Engine -and (Test-Path -LiteralPath "$PSScriptRoot\settings.json")) {
    $Engine = (Get-Content -LiteralPath "$PSScriptRoot\settings.json" -Raw -Encoding UTF8 | ConvertFrom-Json).engine
}
if (!$Engine) { $Engine = $env:UE_ROOT }
if (!$Engine) { throw 'Specify -Engine <UE root> or run Setup.cmd first.' }
if (Test-Path -LiteralPath "$Engine\Build\Build.version") {
    $Engine = Split-Path -Parent (Resolve-Path -LiteralPath $Engine).ProviderPath
}
if (!(Test-Path -LiteralPath "$Engine\Engine\Build\BatchFiles\Build.bat")) {
    throw "UE build scripts not found in $Engine. Provide the root containing Engine."
}
& "$Engine\Engine\Build\BatchFiles\Build.bat" SceneDumperEditor Win64 Development "-Project=$PSScriptRoot\UE\SceneDumper.uproject" -WaitMutex -NoHotReloadFromIDE -MaxParallelActions=6
if ($LASTEXITCODE) { throw "UnrealBuildTool exited $LASTEXITCODE" }
