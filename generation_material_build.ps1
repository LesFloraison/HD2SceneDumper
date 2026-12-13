# Standalone D3D11 raster helper. Requires the Windows SDK and MSVC x64 tools.
$ErrorActionPreference = 'Stop'
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'MSVC x64 tools not found' }
$devcmd = Join-Path $vs 'Common7\Tools\VsDevCmd.bat'
$build = Join-Path $PSScriptRoot 'build'
New-Item -ItemType Directory -Path $build -Force | Out-Null
Push-Location $build
try {
    $setup = 'call "' + $devcmd + '" -no_logo -arch=amd64 -host_arch=amd64 && cl.exe'
    $flags = ' /nologo /std:c++17 /EHsc /utf-8 /W4 /O2 /MT'
    foreach ($helper in 'generation_material_gpu', 'generation_height_patch_gpu',
                        'generation_height_zone_gpu', 'generation_material_weights_gpu') {
        & $env:ComSpec /d /c "$setup$flags `"$PSScriptRoot\$helper.cpp`" /Fe:$helper.exe"
        if ($LASTEXITCODE -ne 0) { throw "Failed to build $helper" }
    }
} finally {
    Pop-Location
}
