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
if (!$HellForge -and !$WatchOnly -and !$Stop) { throw 'Missing HellForge configuration. Run Setup.cmd.' }
if (!$Python) { $Python = 'python.exe' }
if (Test-Path -LiteralPath $Python -PathType Leaf) {
    $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
} else {
    $command = Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$command) { throw "Missing Python 3.11+ ($Python). Run Setup.cmd." }
    $Python = $command.Source
}
if ($Python -match '\\WindowsApps\\python.exe$') { throw 'Missing Python 3.11+ x64. Run Setup.cmd.' }
$watcher = Join-Path $PSScriptRoot 'watch.py'
$captures = Join-Path $PSScriptRoot 'captures'
$state = Join-Path $captures '.watch.json'

function Get-SceneWatcherStatus {
    $line = & $Python $watcher --status
    if ($LASTEXITCODE) { throw "Could not verify the watcher for $captures." }
    $line | ConvertFrom-Json
}

function Test-SceneWatcher {
    param($Info, $Launcher, [string]$PlayCli)
    # A PID in a JSON file alone can be stale or refer to a different project.
    # watch.py --status already required the local kernel lock. Check the
    # process and exact script argument as well, including pre-workspace builds.
    $processId = [int]$Info.pid
    $process = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $processId"
    # The Windows venv launcher remains alive while its child runs watch.py.
    # Ignore stale records until the launcher or its direct child publishes.
    if ($Launcher -and $processId -ne $Launcher.Id -and
        (!$process -or $process.ParentProcessId -ne $Launcher.Id)) {
        return $false
    }
    $record = Get-Item -LiteralPath $state -Force
    if (!$process -or $process.Name -notmatch '^python(?:w|[0-9.]+)?\.exe$' -or
        $process.CreationDate.ToUniversalTime() -gt $record.LastWriteTimeUtc.AddSeconds(1)) {
        throw "Cannot verify watcher PID $processId. Check $captures\watch.log"
    }
    $expectedMode = if ($PlayCli) { 'offline' } else { 'watch' }
    if ($Info.mode -ne $expectedMode) { throw "Expected a $expectedMode watcher, found $($Info.mode)." }
    $pattern = '^\s*(?:"[^"]+"|\S+)\s+(?:-u\s+)?(?:"(?<script>[^"]+)"|(?<script>\S+))'
    if ($PlayCli) { $pattern += '\s+--play\s+(?:"(?<cli>[^"]+)"|(?<cli>\S+))' }
    if ($process.CommandLine -notmatch ($pattern + '\s*$')) { throw "Unexpected command for watcher PID $processId." }
    if ($PlayCli -and $Matches.cli -ne $PlayCli) { throw "Unexpected offline CLI for watcher PID $processId." }
    $scriptName = $Matches.script
    if ($Info.workspace -and $scriptName -match '^(\.[\\/])?watch\.py$') {
        $scriptName = Join-Path $Info.workspace 'watch.py'
    }
    if (![IO.Path]::IsPathRooted($scriptName) -or
        [IO.Path]::GetFullPath($scriptName) -ne [IO.Path]::GetFullPath($watcher)) {
        throw "Watcher PID $processId belongs to another workspace."
    }
    return $true
}

if ($Stop) {
    & $Python $watcher --stop
    if ($LASTEXITCODE) { throw 'Could not stop the standalone watcher.' }
    return
}
& $Python -c 'import numpy, PIL, sys; sys.exit(sys.version_info < (3, 11) or sys.maxsize <= 2**32)'
if ($LASTEXITCODE) { throw 'Python 3.11+ x64, numpy and Pillow required. Run Setup.cmd.' }
$cli = $null
if (!$WatchOnly) {
    $cli = Join-Path $HellForge 'app\cli\HellForge.Cli.exe'
    $mod = Join-Path $HellForge 'mods\hd2-scene-dumper'
    foreach ($file in @($cli, "$mod\outputs.txt", "$mod\hd2_scene_dumper.dll",
            "$PSScriptRoot\UE\Binaries\Win64\UnrealEditor-SceneDumper.dll")) {
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
            throw "Missing $file. Run Setup.cmd before starting an offline session."
        }
    }
    $output = Get-Content -LiteralPath "$mod\outputs.txt" -Encoding utf8 -TotalCount 1
    if ($output -ne $captures) { throw "The installed mod writes to $output. Run Setup.cmd for this project." }
}
$active = Get-SceneWatcherStatus
if ($active.mode -eq 'watch' -and (Test-SceneWatcher $active)) {
    Write-Host "Using this workspace's standalone watcher (PID $($active.pid)). See $captures\watch.log"
    if (!$WatchOnly) {
        # No --wait here. The already-running watcher is independent of the
        # game session and must continue processing after this command exits.
        $started = & $cli play --multiplayer no --war open --local-playfab yes --engine-log yes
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
        try { $ready = Get-SceneWatcherStatus }
        catch { $ready = $null }
        if ($ready.pid -and (Test-SceneWatcher $ready -Launcher $worker -PlayCli $cli)) {
            if ($WatchOnly) {
                Write-Host 'Watching new F9 captures. Run .\StartOffline.ps1 -Stop to finish and exit.'
            } else {
                Write-Host 'Starting HellForge offline. Press F9 after landing. Conversion continues after game exit.'
            }
            Write-Host "Watcher PID $($ready.pid). See $captures\watch.log"
            return
        }
    }
    Start-Sleep -Milliseconds 200
} while ([DateTime]::UtcNow -lt $deadline)
throw "No startup confirmation from PID $($worker.Id). See $captures\watch.log"
