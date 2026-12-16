[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Capture,
    [double]$X = -285, [double]$Y = -325, [double]$Z = 260,
    [double]$Pitch = -26, [double]$Yaw = 48,
    [ValidatePattern('^[a-zA-Z0-9_]+$')][string]$Name = 'preview',
    [switch]$Test,
    [switch]$CapturedView,
    [switch]$NoFog,
    [switch]$Unlit,
    [ValidateSet('BaseColor','WorldNormal','Roughness','MaterialAO')][string]$Buffer,
    [ValidateSet('CoverMask','DirtMask','NoCover','NoDirt','NoZone','Off')][string]$MeshWeathering
)
$ErrorActionPreference = 'Stop'
$folder = (Resolve-Path -LiteralPath $Capture).ProviderPath
$config = Get-Content -LiteralPath "$PSScriptRoot\settings.json" -Raw -Encoding utf8 | ConvertFrom-Json
$report = Get-Content -LiteralPath "$folder\report.json" -Raw -Encoding utf8 | ConvertFrom-Json
$prefix = if ($Test) { 'Test' } else { 'Mission' }
if (!$report.verified -or $report.level -notmatch "^${prefix}_[a-zA-Z0-9_]+$") {
    throw "Expected a verified $prefix import."
}
$dir = Join-Path $folder $report.level
if ($CapturedView) {
    $job = Get-Content -LiteralPath "$dir\job.json" -Raw -Encoding utf8 | ConvertFrom-Json
    $view = $job.camera
    if ($view.Count -ne 6) { throw "Missing camera for the selected capture." }
    $X = $view[0]/100
    $Y = $view[1]/100
    $Z = $view[2]/100
    $Pitch = $view[3]
    $Yaw = $view[4]
    $roll = $view[5]
} else {
    $roll = 0
}
$map = "/Game/Captures/$($report.level)/Scene"
$out = "$PSScriptRoot\UE\Saved\ScenePreview.png"
$log = Join-Path $dir "$Name-editor.log"
$exe = Join-Path $config.engine 'Engine\Binaries\Win64\UnrealEditor-Cmd.exe'
$argsUE = @(
    ('"{0}\UE\SceneDumper.uproject"' -f $PSScriptRoot), $map,
    '-ScenePreview', '-RenderOffscreen', '-Windowed', '-ResX=1920', '-ResY=1440', '-ForceRes',
    "-ViewX=$($X*100)", "-ViewY=$($Y*100)", "-ViewZ=$($Z*100)", "-ViewPitch=$Pitch", "-ViewYaw=$Yaw", "-ViewRoll=$roll",
    '-NoLiveCoding', '-unattended', '-NoSound', '-nosplash', '-NoSourceControl',
    '-stdout', '-FullStdOutLogOutput', '-NoCrashDialog', '-NoLogTimes', '-NoP4', '-corelimit=14',
    '-NoRestoreOpenAssetTabs', '-NoSaveConfig', '-NoLoadStartupPackages'
)
if ($CapturedView -and $job.vertical_fov) { $argsUE += "-VerticalFOV=$($job.vertical_fov)" }
if ($CapturedView -and $job.aspect_ratio) { $argsUE += "-PreviewAspect=$($job.aspect_ratio)" }
if ($NoFog) { $argsUE += '-ScenePreviewNoFog' }
if ($Unlit) { $argsUE += '-ScenePreviewUnlit' }
if ($Buffer) { $argsUE += "-SceneBuffer=$Buffer" }
if ($MeshWeathering) { $argsUE += "-MeshWeathering=$MeshWeathering" }
$lock = [IO.File]::Open("$PSScriptRoot\UE\Saved\preview.lock",'OpenOrCreate','ReadWrite','None')
try {
    $started = [DateTime]::UtcNow
    $worker = Start-Process -FilePath $exe -ArgumentList $argsUE -WindowStyle Hidden -PassThru -Wait `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    if ($worker.ExitCode -or !(Test-Path -LiteralPath $out) -or (Get-Item -LiteralPath $out).LastWriteTimeUtc -lt $started) {
        throw "Editor could not capture a nonblack viewport. Check $log"
    }
    if (Select-String -LiteralPath $log -Pattern 'Failed to compile Material|: Error:|err0r X\d+|Exception encountered in platform compiler' -Quiet) {
        throw "Editor reported errors. Check $log"
    }
    Copy-Item -LiteralPath $out -Destination "$dir\$Name.png"
    Write-Output "$dir\$Name.png"
} finally {
    $lock.Dispose()
}
