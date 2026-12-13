"""Validate the zone raster from a generated layout or isolated upstream traces."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from generation_grid import predict_grid
from generation_config import GenerationConfig
from generation_height import TerrainFilter, apply_density, load_patches
from generation_material import zone_lookup, zone_palette
from generation_math import stamp_pose
from generation_stamps import ordered_stamps
from generation_voronoi import build_diagram


def stage_inputs(directory, seed):
    """Read boundary inputs only, before any reference raster is opened."""
    def read(kind):
        with (directory / f"{kind}_trace.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                if record["seed"] == seed:
                    yield record

    owners = zones = stamp_rows = None
    for row in read("region"):
        if "owners" in row:
            owners = row["owners"]
        if "regions" in row:
            zones = [r[3] for r in row["regions"]]
    for row in read("stamp"):
        stamp_rows = row["stamps"]
    if not owners or not zones or not stamp_rows or not all(0 <= i < len(zones) for i in owners):
        raise ValueError("Missing region assignments or stamps for the requested attempt")
    stamps = [dict(hash=f"0x{int(r[0], 16):016x}", pose=stamp_pose(*r[1:4])) for r in stamp_rows]
    return [zones[i] for i in owners], stamps


def layout_inputs(layout, seed):
    """Use all emitted stamps. With location-only layouts omit terrain stamps."""
    attempts = layout["attempts"]
    record, = (a for a in attempts if a["seed"] == seed)
    owners, zones = record["route_owners"], record["final_cell_types"]
    if not owners or not zones or not all(0 <= i < len(zones) for i in owners):
        raise ValueError("Invalid generated layout")
    world = record.get("parameters", {}).get("world", 2048)
    stamps = [dict(hash="0x"+r["stamp_id"], pose=stamp_pose(r["x"], r["y"], r["yaw"], world))
              for r in ordered_stamps(record)]
    return [zones[i] for i in owners], stamps


def compare(predicted, path):
    observed = np.fromfile(path, dtype="<u4")
    if observed.size != predicted.size:
        raise ValueError("Reference zone size mismatch")
    observed = observed.reshape(predicted.shape)
    changed = predicted ^ observed
    mismatches = int(np.count_nonzero(changed))
    return dict(verified=mismatches == 0, pixels=predicted.size, mismatches=mismatches,
                ids=int(np.count_nonzero(changed >> 17)),
                weights=int(np.count_nonzero(changed & 0x1ff80)),
                density=int(np.count_nonzero(changed & 127)),
                predicted_sha256=hashlib.sha256(predicted).hexdigest(),
                observed_sha256=hashlib.sha256(observed).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="Independent layout JSON or isolated region/stamp trace directory")
    parser.add_argument("--seed", type=lambda s: int(s, 0), help="Attempt seed for isolated traces or a specific layout")
    parser.add_argument("--levels", type=Path, help="Optional raw level cache with hash filenames")
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    parser.add_argument("--gpu", type=Path, help="Compiled generation_material_gpu.exe (otherwise CPU)")
    parser.add_argument("--output", type=Path, help="New destination for zone.u32")
    parser.add_argument("--reference", type=Path, help="Capture directory containing zone.u32")
    parser.add_argument("--scatter-rasters", type=Path,
                        help="Also use these upstream height.u16 and material.u32 to check scatter")
    args = parser.parse_args()
    if not (args.output or args.reference):
        parser.error("Specify --output or --reference")
    if args.scatter_rasters and not args.reference:
        parser.error("--scatter-rasters requires --reference")

    traces = args.inputs.is_dir()
    selection = None
    if traces:
        if args.seed is None:
            parser.error("Trace mode requires --seed")
        seed = args.seed
        labels, stamps = stage_inputs(args.inputs, seed)
        world = 2048
        bounds, sites = predict_grid()
    else:
        layout = json.loads(args.inputs.read_text(encoding="utf-8"))
        seed = layout["effective_seed"] if args.seed is None else args.seed
        labels, stamps = layout_inputs(layout, seed)
        config = GenerationConfig(args.config / "data")
        params = config.parameters(layout["fields"])
        world = params["world"]
        bounds, sites = predict_grid(world, params["spacing"], params["fraction"])
        overrides = config.resource_overrides(layout["fields"])["level"]
        for stamp in stamps:
            key = int(stamp["hash"], 16)
            stamp["hash"] = f"0x{overrides.get(key, key):016x}"
        selection = TerrainFilter.from_config(config, layout["fields"])
    grid = build_diagram(sites, bounds)
    zone = zone_lookup(grid, labels, world=world, gpu=args.gpu)
    settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    patches = load_patches(stamps, settings, args.levels or args.config / "levels", selection=selection)
    projection = args.gpu.with_name("generation_height_patch_gpu.exe") if args.gpu else None
    result = apply_density(zone, patches, world=world, gpu=projection)
    if args.output:
        with args.output.open("xb") as stream:
            result.tofile(stream)
    report = dict(source="upstream_traces" if traces else "generated_layout",
                  seed=seed, stamps=len(stamps), terrain_patches=len(patches),
                  terrain_units=len({p.terrain.resource for p in patches}),
                  density_changes=int(np.count_nonzero(zone != result)))
    verified = True
    if args.scatter_rasters:
        from generation_scatter import generate
        from generation_scatter_check import compare as compare_scatter
        height = np.fromfile(args.scatter_rasters / "height.u16", dtype="<u2").reshape(result.shape)
        material = np.fromfile(args.scatter_rasters / "material.u32", dtype="<u4").reshape(result.shape)
        palette = zone_palette(labels)
        options = {}
        if not traces:
            from generation_scatter_tables import rules_for
            fields = layout["fields"]
            options.update(species_rules=rules_for(config, fields, palette, settings),
                           active_filter=fields["race"], radius_m=params["fraction"]*params["world"]*.5)
        scatter = generate(height, material, result, zone_palette=palette, **options)
        report["procedural"] = compare_scatter(scatter, args.reference)
        verified &= report["procedural"]["verified"]
    if args.reference:
        report["zone"] = compare(result, args.reference / "zone.u32")
        verified &= report["zone"]["verified"]
    print(json.dumps(report, indent=2))
    return 0 if verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
