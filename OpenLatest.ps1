param([string]$Capture, [switch]$Check, [switch]$Wait)
$ErrorActionPreference = 'Stop'
$ue = 'D:\Epic\UE_5.6'
if (Test-Path -LiteralPath "$PSScriptRoot\settings.json") {
    $config = Get-Content -LiteralPath "$PSScriptRoot\settings.json" -Raw -Encoding utf8 | ConvertFrom-Json
    $ue = $config.engine
}
if (!$Capture) {
    $last = Get-ChildItem -LiteralPath "$PSScriptRoot\captures" -Directory |
        Sort-Object Name -Descending | Where-Object {
            $path = Join-Path $_.FullName 'scene.json'
            (Test-Path -LiteralPath $path) -and ((Get-Content -LiteralPath $path -TotalCount 1) -match '"test_only"\s*:\s*false')
        } | Select-Object -First 1
    if (!$last) { throw 'No mission capture yet.' }
    $Capture = $last.FullName
}
$Capture = (Resolve-Path -LiteralPath $Capture).ProviderPath
$deadline = [DateTime]::UtcNow.AddSeconds(10)
$watchLog = Join-Path (Split-Path -Parent $Capture) 'watch.log'
$captureName = Split-Path -Leaf $Capture
while (!(Test-Path -LiteralPath "$Capture\report.json") -and $Wait) {
    if ([DateTime]::UtcNow -ge $deadline) {
        # A second F9 can wait in watch.py's queue for several minutes.
        if (!$config.python -or !(Test-Path -LiteralPath $watchLog)) { break }
        $latest = Select-String -LiteralPath $watchLog -SimpleMatch $captureName | Select-Object -Last 1
        if (!$latest -or $latest.Line -notmatch ' INFO (Queued|Converting) ') { break }
        $watch = & $config.python "$PSScriptRoot\watch.py" --status | ConvertFrom-Json
        if (!$watch -or $watch.mode -eq 'idle') { break }
        Write-Host "Waiting for the converter to start $captureName"
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
    }
    Start-Sleep -Milliseconds 500
}
if (!(Test-Path -LiteralPath "$Capture\report.json")) {
    throw "No converter has claimed this snapshot. Run python export_scene.py `"$Capture`" from $PSScriptRoot."
}
$previous = ''
do {
    $report = Get-Content -LiteralPath "$Capture\report.json" -Raw -Encoding utf8 | ConvertFrom-Json
    $status = $report.status
    $phase = $status
    if ($report.level -notmatch '^[A-Za-z0-9_]+$') { throw 'Invalid level name' }
    if ($phase -eq 'importing' -and (Test-Path -LiteralPath "$Capture\$($report.level)\import.log")) {
        $progress = (Select-String -LiteralPath "$Capture\$($report.level)\import.log" -Pattern 'LogSceneDumper: Display: Building SM_').Count
        $status = "$phase $progress / $($report.mesh_assets)"
    } elseif ($phase -eq 'decoding' -and (Test-Path -LiteralPath "$Capture\export.log")) {
        $status += ' ' + (Get-Content -LiteralPath "$Capture\export.log" -Tail 1)
    }
    if ($previous -ne $status) { Write-Host "$($report.level)  $status"; $previous = $status }
    if (!$Wait -or $phase -notin @('queued','decoding','checking','importing','matching_reference','verifying')) { break }
    Start-Sleep -Seconds 3
} while ($true)
if (!$report.verified) { throw "Export state is $($report.status). Check $Capture\export.log" }
$map = "/Game/Captures/$($report.level)/Scene"
if (!(Test-Path -LiteralPath "$PSScriptRoot\UE\Content\Captures\$($report.level)\Scene.umap")) {throw "Missing $map"}
Write-Host "UE 5.6 map read back. $($report.imported_instances) placements, $($report.hidden_instances) hidden."
Write-Host "$($report.imported_units) mesh units, $($report.imported_trees) scatter instances."
if ($report.missing_capture_data -or $report.unmapped -or $report.asset_errors -or $report.unresolved_layers -or $report.unresolved_rocks -or $report.snapshot_check_issues) {
    Write-Warning 'Partial import or missing data. Review the capture report before using this scene.'
}
if ($report.node_capture) {
    $mesh = $report.node_capture.meshes
    Write-Host "Runtime mesh masks captured for $($mesh.mask_read) / $($mesh.expected) rows."
}
if ($report.water.method -eq 'flat_coastal_preview') {
    Write-Host "Water uses a coastal preview plane. Local water heights are unavailable."
} elseif ($report.water.method -eq 'boundary_connected_preview') {
    Write-Host "Coastal water at $($report.water.level_m) m is inferred from terrain connected to the map edge."
} elseif ($report.water.method -eq 'regional_base_preview') {
    Write-Host "Water uses the regional level of $($report.water.level_m) m. Local water heights are unavailable."
} elseif ($report.water.method -eq 'pond_only_preview') {
    Write-Host "Only individually placed pond meshes use the water material. No global plane was added."
}
$dir = Join-Path $Capture $report.level
if ((Split-Path -Leaf $Capture) -eq $report.level -and (Test-Path -LiteralPath "$Capture\job.json")) {
    $dir = $Capture
}
$preview = Get-ChildItem -LiteralPath $dir -Filter '*-editor.log' -File
if ($preview -and (($preview | Select-String -Pattern 'Failed to compile Material|: Error:|error X\d+' -Quiet) -contains $true)) {
    Write-Warning 'A viewport render reported errors. Check the editor logs in the conversion folder.'
}
if ($report.lighting.sky_colors_preview.model -eq 'captured_surface_v1') {
    $light = $report.lighting
    $origin = if ($report.environment.source -eq 'planet_settings') { 'Generated' } else { 'F9' }
    Write-Host "$origin environment: night weight $($light.sky_colors_preview.night_amount), clouds $($light.clouds_preview.layout_source), reference $($light.reference.status)."
    if ($light.local_lights) {
        Write-Host "Estimated local lights: $($light.local_lights.point) point, $($light.local_lights.spot) spot."
    }
}
Write-Host "Full visual fidelity is unverified. See $dir\report.json"
if ($Check) { Write-Output $report.map; return }
& "$ue\Engine\Binaries\Win64\UnrealEditor.exe" "$PSScriptRoot\UE\SceneDumper.uproject" $map
