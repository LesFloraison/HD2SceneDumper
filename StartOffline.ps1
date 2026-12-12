[CmdletBinding(DefaultParameterSetName='Play')]
param(
    [Parameter(ParameterSetName='Play')][string]$HellForge,
    [Parameter(ParameterSetName='Watch', Mandatory=$true)][switch]$WatchOnly,
    [Parameter(ParameterSetName='Watch')][switch]$Hidden,
    [Parameter(ParameterSetName='Stop', Mandatory=$true)][switch]$Stop,
    [string]$Python
)

$ErrorActionPreference = 'Stop'
$configuration = Join-Path $PSScriptRoot 'settings.json'
if (Test-Path -LiteralPath $configuration) {
    $settings = Get-Content -LiteralPath $configuration -Encoding utf8 -Raw | ConvertFrom-Json
    if (!$HellForge -and $settings.game) { $HellForge = Split-Path -Path $settings.game -Parent }
    if (!$Python) { $Python = $settings.python }
}
if (!$HellForge) { $HellForge = 'D:\CDXrepo\HellForge' }
if (!$Python) { $Python = (Get-Command python.exe).Source }
$watcher = Join-Path $PSScriptRoot 'watch.py'
$captures = Join-Path $PSScriptRoot 'captures'
$state = Join-Path $captures '.watch.json'

function Confirm-SceneWatcher {
    param($Info)
    # A PID in a JSON file alone can be stale or refer to a different project.
    # watch.py --status already required the local kernel lock. Check the
    # process and exact script argument as well, including pre-workspace builds.
    $processId = [int]$Info.pid
    $process = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $processId"
    $record = Get-Item -LiteralPath $state -Force
    if (!$process -or $process.Name -notmatch '^python(?:w|[0-9.]+)?\.exe$' -or
        $process.CreationDate.ToUniversalTime() -gt $record.LastWriteTimeUtc.AddSeconds(1)) {
        throw "Cannot verify watcher PID $processId. Check $captures\watch.log"
    }
    $pattern = '^\s*(?:"[^"]+"|\S+)\s+(?:-u\s+)?(?:"(?<script>[^"]+)"|(?<script>\S+))\s*$'
    if ($process.CommandLine -notmatch $pattern) { throw "Unexpected command for watcher PID $processId." }
    $scriptName = $Matches.script
    if ($Info.workspace -and $scriptName -match '^(\.[\\/])?watch\.py$') {
        $scriptName = Join-Path $Info.workspace 'watch.py'
    }
    if (![IO.Path]::IsPathRooted($scriptName) -or
        [IO.Path]::GetFullPath($scriptName) -ne [IO.Path]::GetFullPath($watcher)) {
        throw "Watcher PID $processId belongs to another workspace."
    }
}

if ($Stop) {
    & $Python $watcher --stop
    if ($LASTEXITCODE) { throw 'Could not stop the standalone watcher.' }
    return
}
& $Python -c 'import numpy, PIL, sys; assert sys.version_info >= (3, 10)'
if ($LASTEXITCODE) { throw 'Python 3.10+, numpy and Pillow required. See requirements.txt.' }
if (!$WatchOnly) {
    $cli = Join-Path $HellForge 'app\cli\HellForge.Cli.exe'
    $mod = Join-Path $HellForge 'mods\hd2-scene-dumper'
    foreach ($file in @($cli, "$mod\outputs.txt", "$mod\hd2_scene_dumper.dll",
            "$PSScriptRoot\UE\Binaries\Win64\UnrealEditor-SceneDumper.dll")) {
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
            throw "Missing $file. Run Install.ps1 before starting an offline session."
        }
    }
    $output = Get-Content -LiteralPath "$mod\outputs.txt" -Encoding utf8 -TotalCount 1
    if ($output -ne $captures) { throw "The installed mod writes to $output. Run Install.ps1 for this project." }
}
$statusLine = & $Python $watcher --status
if ($LASTEXITCODE) { throw "Could not verify the watcher for $captures." }
$active = $statusLine | ConvertFrom-Json
if ($active.mode -eq 'watch') {
    Confirm-SceneWatcher $active
    Write-Host "Using this workspace's standalone watcher (PID $($active.pid)). See $captures\watch.log"
    if (!$WatchOnly) {
        # No --wait here. The already-running watcher is independent of the
        # game session and must continue processing after this command exits.
        $started = & $cli play --multiplayer no --war open --local-playfab yes
        $started | Set-Content -LiteralPath "$captures\hellforge.log" -Encoding utf8
        if ($LASTEXITCODE) { throw "HellForge launch failed. See $captures\hellforge.log" }
        Write-Host 'Started HellForge offline. Press F9 after landing.'
    }
    return
}
if ($active.mode -ne 'idle') {
    throw "The workspace watcher is $($active.mode). Wait for it to finish before starting another session."
}
if ($WatchOnly -and !$Hidden) {
    Write-Host 'Watching new F9 captures. Press Ctrl+C to finish queued exports and stop.'
    & $Python $watcher
    if ($LASTEXITCODE) { throw "Check $captures\watch.log" }
    return
}

$arguments = '"{0}"' -f $watcher
if (!$WatchOnly) {
    $arguments += ' --play "{0}"' -f $cli
}
# The hidden process owns the CLI lifetime. Closing this PowerShell window
# after startup does not drop pending captures or cut off a UE import.
$worker = Start-Process -FilePath $Python -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
$deadline = [DateTime]::UtcNow.AddSeconds(20)
do {
    if ($worker.HasExited) { throw "Watcher exited. See $captures\watch.log and $captures\hellforge.log" }
    if (Test-Path -LiteralPath $state) {
        # A previous interrupted process may have left a stale status until
        # the new watcher publishes its own state by atomic rename.
        try { $ready = Get-Content -LiteralPath $state -Raw -Encoding utf8 | ConvertFrom-Json }
        catch { $ready = $null }
        if ($ready.pid -eq $worker.Id) {
            if ($WatchOnly) {
                Write-Host 'Watching new F9 captures. Run .\StartOffline.ps1 -Stop to finish and exit.'
            } else {
                Write-Host 'Starting HellForge offline. Press F9 after landing. Conversion continues after game exit.'
            }
            Write-Host "Watcher PID $($worker.Id). See $captures\watch.log"
            return
        }
    }
    Start-Sleep -Milliseconds 200
} while ([DateTime]::UtcNow -lt $deadline)
throw "No startup confirmation from PID $($worker.Id). See $captures\watch.log"
