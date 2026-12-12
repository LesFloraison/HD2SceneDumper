[CmdletBinding()]
param(
    [string]$HellForge = 'D:\CDXrepo\HellForge',
    [string]$Engine = 'D:\Epic\UE_5.6',
    [string]$Filediver = 'D:\CDXrepo\HF_analysis\tools\filediver-v0.7.74\filediver-cli\filediver.exe',
    [string]$Python = (Get-Command python.exe).Source,
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'
$cli = Join-Path $HellForge 'app\cli\HellForge.Cli.exe'
$game = Join-Path $HellForge 'game'
$mod = Join-Path $HellForge 'mods\hd2-scene-dumper'
$manifest = Join-Path $mod 'hellforge-mod.json'
$id = 'local.hd2-scene-dumper'
if ((Get-Content -LiteralPath "$HellForge\app\engine.json" -Raw | ConvertFrom-Json).build -ne '25480438') {
    throw 'Unsupported HellForge build. Expected 25480438.'
}
$ue = Get-Content -LiteralPath "$Engine\Engine\Build\Build.version" -Raw | ConvertFrom-Json
if ($ue.MajorVersion -ne 5 -or $ue.MinorVersion -ne 6) { throw 'UE 5.6 required.' }
foreach ($item in @($cli, $Python, $Filediver, "$Engine\Engine\Binaries\Win64\UnrealEditor-Cmd.exe")) {
    if (!(Test-Path -LiteralPath $item -PathType Leaf)) { throw "Missing $item" }
}
& $Python -c 'import numpy, PIL, sys; assert sys.version_info >= (3, 10)'
if ($LASTEXITCODE) { throw 'Python 3.10+, numpy and Pillow required. See requirements.txt.' }
if ((Test-Path -LiteralPath $mod) -and (!(Test-Path -LiteralPath $manifest) -or
    (Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json).id -ne $id)) {
    throw "Destination already belongs to another mod: $mod"
}
if (!$SkipBuild) {
    & "$PSScriptRoot\mod\build.ps1" -HellForge $HellForge -Test
    & "$PSScriptRoot\BuildUE.ps1" -Engine $Engine
}
$stage = "$PSScriptRoot\build\mod"
if (!(Test-Path -LiteralPath "$stage\hd2_scene_dumper.dll") -or
    !(Test-Path -LiteralPath "$PSScriptRoot\UE\Binaries\Win64\UnrealEditor-SceneDumper.dll")) {
    throw 'Build the native mod and Unreal project before deployment.'
}
if (Get-Process -Name 'helldivers2','HellForge.Session' -ErrorAction SilentlyContinue) {
    throw 'Install between sessions. HellForge locks mod files and may disable a mod modified during play.'
}
$utf8 = [System.Text.UTF8Encoding]::new($false)
$settings = @{game=$game; engine=$Engine; filediver=$Filediver; python=$Python} | ConvertTo-Json
[IO.File]::WriteAllText("$PSScriptRoot\settings.json", $settings, $utf8)
New-Item -Path $mod,"$PSScriptRoot\captures" -ItemType Directory -Force | Out-Null
Copy-Item -LiteralPath "$stage\hd2_scene_dumper.dll","$stage\hellforge-mod.json" -Destination $mod -Force
[IO.File]::WriteAllLines("$mod\outputs.txt", [string[]]@("$PSScriptRoot\captures"), $utf8)
# Retire the old in-process startup only for this installation.
if ((Test-Path -LiteralPath "$mod\converter.txt") -and
    (Get-Content -LiteralPath "$mod\converter.txt" -Encoding utf8)[1] -eq "$PSScriptRoot\export_scene.py") {
    Remove-Item -LiteralPath "$mod\converter.txt"
}
& $cli mod-switch --id $id --on yes | Out-Null
if ($LASTEXITCODE) { throw 'HellForge could not enable the scene dumper.' }
$entry = (& $cli mods | ConvertFrom-Json).mods | Where-Object id -eq $id
if (!$entry.enabled -or $entry.unsupported) { throw 'HellForge did not accept the mod.' }
Write-Host "Installed $id. Start with .\StartOffline.ps1, land, then press F9."
