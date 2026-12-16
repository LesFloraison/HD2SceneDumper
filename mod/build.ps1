[CmdletBinding()]
param(
    [string]$HellForge = 'D:\CDXrepo\HellForge',
    [switch]$Test,
    [switch]$Generation
)

$ErrorActionPreference = 'Stop'
$sdk = Join-Path $HellForge 'app\sdk'
if (-not (Test-Path -LiteralPath (Join-Path $sdk 'hellforge_mod.h'))) {
    throw "HellForge mod SDK missing in $sdk"
}
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'No MSVC x64 toolchain found.' }
$devcmd = Join-Path $vs 'Common7\Tools\VsDevCmd.bat'
$build = Join-Path (Split-Path -Parent $PSScriptRoot) 'build'
$stage = Join-Path $build 'mod'
$obj = Join-Path $build 'mod-obj'
New-Item -ItemType Directory -Force -Path $stage, $obj | Out-Null
Push-Location $obj
try {
    $flags = '/nologo /std:c++17 /EHsc /utf-8 /W4 /O2 /MT /I"' + $sdk + '"'
    $setup = 'call "' + $devcmd + '" -no_logo -arch=amd64 -host_arch=amd64 && cl.exe ' + $flags
    if ($Generation) {
        # Separate entry point and DLL. Never install this as the regular F9 mod.
        & $env:ComSpec /d /c "$setup /DHD2_GENERATE /LD `"$PSScriptRoot\scene.cpp`" /Fo:generate.obj /Fe:generate.dll /link user32.lib"
        if ($LASTEXITCODE -ne 0) { throw 'Scene generator compilation failed.' }
        Copy-Item -LiteralPath 'generate.dll' -Destination $stage -Force
        if (!$Test) { return }
    }
    & $env:ComSpec /d /c "$setup /LD `"$PSScriptRoot\scene.cpp`" /Fe:hd2_scene_dumper.dll /link user32.lib gdi32.lib"
    if ($LASTEXITCODE -ne 0) { throw 'HD2 Scene Dumper compilation failed.' }
    if ($Test) {
        foreach ($testName in 'test_scene', 'test_terrain', 'test_water', 'test_environment', 'test_reference',
                              'test_overlay_progress', 'test_overlay_sources', 'test_overlay_timeline',
                              'test_overlay_wire', 'test_overlay_landing', 'test_overlay_packages', 'test_overlay') {
            & $env:ComSpec /d /c "$setup `"$PSScriptRoot\$testName.cpp`" /Fe:$testName.exe /link user32.lib gdi32.lib"
            if ($LASTEXITCODE -ne 0) { throw "$testName compilation failed." }
            & ".\$testName.exe"
            if ($LASTEXITCODE -ne 0) { throw "$testName failed." }
        }
    }
    Copy-Item -LiteralPath 'hd2_scene_dumper.dll', "$PSScriptRoot\hellforge-mod.json" -Destination $stage -Force
    Write-Host "Staged HellForge mod in $stage"
} finally {
    Pop-Location
}
