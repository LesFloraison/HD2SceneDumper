"""Generate an offline Durgen scene and optionally import it with the existing UE commandlet."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from generate_layout import _json, attempts
from generation_config import GenerationConfig
from generation_entities import cull_units, level_units, prefab_scene
from generation_markers import marker_units
from generation_material_patch import merge_materials
from generation_material_weights import material_weights, route_distance
from generation_scatter import CELL, generate
from generation_scatter_rules import SANDY_DEFAULT
from generation_seed import decode_seed, load_seed
from generation_terrain import synthesize, write_rasters
from stingray_hash import id_string64


def _write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, default=_json, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def _water(config, fields, row):
    region = config.region(fields)
    vista = region.f32(0x48)
    return dict(version=1, status="ok", source="selected_region_settings",
                region_index=row["parameters"]["region_id"], water_level_m=region.f32(0x44),
                water_cutoff_ridge_level_m=region.f32(0x34),
                vista_water_level_m=vista if abs(vista) < 1e30 else None)


def _species(records, active_filter):
    ids, counts = np.unique(records["id"], return_counts=True)
    totals = dict(zip(ids.tolist(), counts.tolist(), strict=True))
    result = []
    for key, _, _, gate, _ in SANDY_DEFAULT:
        count = totals.pop(key, 0)
        active = gate in (0, active_filter)
        if count and not active:
            raise ValueError("Species disabled by scatter filter")
        # One pass over a fixed 16x16 candidate set with a single species
        # selected per candidate. There is no truncation in this generator.
        result.append(dict(id=f"0x{key:016x}", cell_m=CELL, count=count, saturated_cells=0,
                           status="ok" if active else "filtered"))
    if totals:
        raise ValueError("Unknown procedural species")
    return result


def _metadata(config, fields, row, terrain, procedural, static, density_tier):
    p = row["parameters"]
    if (config.planet(fields["planet_settings"]).u32(0x2e8) != id_string64("sandy") >> 32
            or fields["race"] != 3):
        raise ValueError("Only the sandy Automaton material set is implemented")
    active_filter = fields["race"]
    species = _species(procedural, active_filter)
    active = sum(r["status"] == "ok" for r in species)
    projectors = ["bots_enemy_faction", "default_se_faction", "sandy_planet_generic", "sandy_planet_specific"]
    return dict(width=4096, height=4096, material_width=4096, material_height=4096,
                zone_width=4096, zone_height=4096, extent_m=p["world"], height_scale_m=1000,
                height_offset_m=-500, row_zero="+Y", biome="sandy",
                radius_squared=(p["fraction"]*p["world"]*.5)**2,
                filter=active_filter, density_tier=density_tier, zone_palette=sorted(set(terrain.labels)),
                projectors=[s+"_projector" for s in projectors], scatter_count=len(procedural)+len(static),
                scatter_complete=True, procedural_count=len(procedural), static_tree_count=len(static),
                static_trees_complete=True, levels_complete=True, species_count=len(species),
                active_species=active, species_exported=active, missing_species=0, invalid_instances=0,
                scatter_source="independent_pcg_and_authored_prefabs", cell_cap=CELL*CELL,
                static_cell_occupancy_included=False, species=species)


def material_field(config, settings, row, terrain, tools):
    distance = route_distance(row)
    weights = material_weights(config, settings, terrain.grid, terrain.labels, terrain.local_heights,
                               distance, tools / "generation_material_weights_gpu.exe")
    return merge_materials(weights, terrain.patches, tools / "generation_height_patch_gpu.exe")


def snapshot(config, fields, row, terrain, material, settings, output, *, density_tier=2):
    """Write the UE importer's interchange files, without simulating a live registry."""
    params = row["parameters"]
    procedural = generate(terrain.height, material, terrain.zone,
                          radius_m=params["fraction"]*params["world"]*.5, density_tier=density_tier,
                          active_filter=fields["race"], zone_palette=sorted(set(terrain.labels)))
    levels = terrain.levels["levels"]
    directory = config.directory.parent / "levels"
    direct = list(level_units(levels, settings, directory, terrain.placement,
                              fields=fields, locations=row["locations"]))
    nested, static, draws = prefab_scene(levels, settings, row["seed"], directory, terrain.placement,
                                         fields=fields, locations=row["locations"], first_id=len(direct)+1)
    direct, nested = cull_units(config, fields, row, levels, settings, direct, nested)
    units = direct + nested
    markers = marker_units(settings, units, height=terrain.height)
    units.extend(markers)
    scene = dict(version=1, build="25480438", test_only=False, source="independent_generation",
                 world_count=len(units), terrain=True, units=units, unplaced=[], skipped={})
    meta = _metadata(config, fields, row, terrain, procedural, static, density_tier)
    _write(output / "terrain.json", meta)
    _write(output / "stamps.json", dict(terrain.levels, captured=len(levels), skipped=0))
    _write(output / "water.json", _water(config, fields, row))
    with (output / "scatter.bin").open("xb") as stream:
        procedural.tofile(stream)
        static.tofile(stream)
    _write(output / "scene.json", scene)
    return dict(direct_units=len(direct), prefab_units=len(nested), prefab_draws=draws,
                marker_units=len(markers),
                procedural=len(procedural), static_trees=len(static))


def run(seed, config_dir, settings, tools, output, *, intermediates=False, density_tier=2):
    fields = decode_seed(seed)
    config = GenerationConfig(config_dir / "data")
    params = config.parameters(fields)
    if (fields["race"] != 3 or fields["mission_kind"] != 1 or
            params["region_name"] != "region_sandy_mountain_islands"):
        raise ValueError("Expected an ordinary Automaton mission in region_sandy_mountain_islands")
    if type(density_tier) is not int or not 0 <= density_tier <= 3:
        raise ValueError("Expected density tier 0 to 3")
    output.mkdir(parents=True)
    print("Generating layout from the operation input", flush=True)
    rows = list(attempts(config, fields, include_levels=True, all_sites=intermediates))
    row = rows[-1]
    if intermediates:
        _write(output / "layout.json", dict(build=25480438, fields=fields, attempts=rows,
                                            stage="convoy_layout", effective_seed=row["seed"]))
    print(f"Generating height and zone maps after {len(rows)} layout attempts", flush=True)
    terrain = synthesize(config, fields, row, settings, tools)
    hashes = write_rasters(terrain, output, intermediates=intermediates)
    print("Rendering road and material layers", flush=True)
    material = material_field(config, settings, row, terrain, tools)
    with (output / "material.u32").open("xb") as stream:
        material.tofile(stream)
    hashes["material.u32"] = hashlib.sha256(material).hexdigest()
    print("Placing authored units and generating scatter", flush=True)
    counts = snapshot(config, fields, row, terrain, material, settings, output, density_tier=density_tier)
    report = dict(build=25480438, source="independent_generation", seed=seed, fields=fields,
                  attempts=[r["seed"] for r in rows], effective_seed=row["seed"], density_tier=density_tier,
                  sha256=hashes, terrain_patches=len(terrain.patches), levels=terrain.levels["level_count"],
                  **counts)
    _write(output / "independent.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, help="Operation recipe JSON, F3FB string or fields JSON")
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--tools", type=Path, default=Path("build"))
    parser.add_argument("--output", type=Path, required=True, help="A new directory for this scene")
    parser.add_argument("--intermediates", action="store_true", help="Retain layout and intermediate R32 maps")
    parser.add_argument("--density-tier", type=int, choices=range(4), default=2)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ue", action="store_true", help="Import and verify a uniquely named UE level")
    mode.add_argument("--prepare-only", action="store_true", help="Build the UE import job without running UE")
    args = parser.parse_args()
    settings = json.loads(Path(__file__).with_name("settings.json").read_text(encoding="utf-8-sig"))
    output = args.output.resolve()
    if output.exists():
        parser.error("Choose a new output directory")
    report = run(load_seed(args.seed), args.config, settings, args.tools, output,
                 intermediates=args.intermediates, density_tier=args.density_tier)
    print(json.dumps(report, indent=2))
    if args.ue or args.prepare_only:
        from export_scene import run as export
        imported = export(output, prepare_only=args.prepare_only)
        print(imported["status"], imported["level"])
        if args.ue and not imported.get("verified"):
            raise RuntimeError("UE import was not verified")


if __name__ == "__main__":
    main()
