# Windows PowerShell 5.1 / PowerShell 7. No Python packages needed to bootstrap.
[CmdletBinding()]
param(
    [string]$HellForge,
    [string]$Engine,
    [string]$Filediver,
    [string]$Python,
    [string]$StaticPack,
    [switch]$Interactive,
    [switch]$CheckOnly,
    [switch]$Preflight,
    [switch]$CaptureOnly,
    [switch]$NoPip,
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'

function Test-StudioPython([string]$Exe) {
    if (!$Exe -or !(Test-Path -LiteralPath $Exe -PathType Leaf) -or $Exe -match '\\WindowsApps\\python.exe$') {
        return $false
    }
    try {
        & $Exe -B -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) and sys.maxsize > 2**32 else 1)'
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}

if ($Python) {
    if (Test-Path -LiteralPath $Python -PathType Leaf) {
        $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
    } else {
        $Python = Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object { Test-StudioPython $_.Source } | Select-Object -First 1 -ExpandProperty Source
    }
} else {
    $config = Join-Path $PSScriptRoot 'settings.json'
    if (Test-Path -LiteralPath $config) {
        try { $Python = (Get-Content -Encoding UTF8 -LiteralPath $config -Raw | ConvertFrom-Json).python }
        catch { throw "Invalid settings.json. Repair or back up and rename $config" }
    }
    if (!(Test-StudioPython $Python)) {
        $Python = $null
        $local = Join-Path $PSScriptRoot 'build\studio-venv\Scripts\python.exe'
        $candidates = @($local) + @(Get-Command -Name python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty Source)
        foreach ($candidate in $candidates) {
            if (Test-StudioPython $candidate) { $Python = $candidate; break }
        }
        if (!$Python -and (Get-Command py.exe -ErrorAction SilentlyContinue)) {
            $candidate = & py.exe -3 -B -c 'import sys; print(sys.executable)'
            if (Test-StudioPython $candidate) { $Python = $candidate }
        }
    }
}
if (!(Test-StudioPython $Python)) {
    throw 'Python 3.11+ x64 required. Install Python 3.13 from https://www.python.org/downloads/windows/ or specify -Python <path-to-python.exe>.'
}

$arguments = @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'install_studio.py'))
foreach ($key in 'HellForge','Engine','Filediver','StaticPack') {
    if ($PSBoundParameters[$key]) {
        $value = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PSBoundParameters[$key])
        # Windows PowerShell 5.1 misquotes a trailing backslash after a space.
        if ($value.Length -gt [IO.Path]::GetPathRoot($value).Length) { $value = $value.TrimEnd('\','/') }
        $arguments += @("--$key", $value)
    }
}
foreach ($key in 'Interactive','CheckOnly','Preflight','CaptureOnly','NoPip','SkipBuild') {
    if ($PSBoundParameters[$key]) { $arguments += "--$key" }
}
& $Python @arguments
if ($LASTEXITCODE) { throw "Scene Studio setup failed (exit code $LASTEXITCODE). See details above." }
