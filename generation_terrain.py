"""Synthesize Durgen's height and zone fields from a standalone layout and static assets."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import numpy as np

from generate_layout import level_origins
from generation_config import GenerationConfig
from generation_grid import predict_grid
from generation_grid_heights import corner_fields
from generation_height import TerrainFilter, apply_density, load_patches, render_patches
from generation_height_mesh import height_field, quarter_height
from generation_height_stamp import stamp_height
from generation_height_zone import fix_water_height, flattening_lookup, stamp_noise, water_atlas
from generation_material import zone_lookup
from generation_routes import predict_routes
from generation_vista import vista_parameters
from generation_voronoi import build_diagram


@dataclass
class TerrainResult:
    grid: object
    routes: object
    labels: list
    patches: list
    levels: dict
    placement: np.ndarray
    local_heights: np.ndarray
    height: np.ndarray
    zone: np.ndarray
    vista: tuple | None


def diagrams(row):
    p = row["parameters"]
    bounds, sites = predict_grid(p["world"], p["spacing"], p["fraction"])
    grid = build_diagram(sites, bounds)
    route = predict_routes(row["seed"], world=p["world"], spacing=p["route_spacing"],
                           fraction=p["fraction"], mission_fraction=p["mission_fraction"], margin=p["margin"])
    routes = build_diagram(route["sites"], route["bounds"], routes=True)
    labels = [row["final_cell_types"][i] for i in row["route_owners"]]
    return grid, routes, labels


def placement_height(config, fields, row, settings, grid, routes, labels, tools):
    """Return the op 94 placement surface before authored terrain displacements."""
    if (row["convoy"]["retry"] or row["parameters"]["region_name"] != "region_sandy_mountain_islands"
            or config.region(fields).u32(0x678) != 0 or sorted(set(labels)) != [51, 53, 54]):
        raise ValueError("Expected an accepted normal sandy layout with the default terrain passes")
    raster = tools / "generation_material_gpu.exe"
    h, flags = corner_fields(config, fields, row, grid=grid, routes=routes)
    base = height_field(config, fields, row, h, flags, raster, quarter=False)
    quarter = quarter_height(base, raster)
    flatten = flattening_lookup(routes, row["final_subregion_ids"], config.region(fields))
    surface = stamp_height(config, row, base, quarter, flatten, stamp_noise(settings), raster)
    # This branch has no extra zone noise or route levelling. Road distance
    # contributes later to material generation.
    water = water_atlas(config, fields, grid, labels)
    return fix_water_height(surface, water, tools / "generation_height_zone_gpu.exe")


def synthesize(config, fields, row, settings, tools=Path("build")):
    """Build all fields in memory. No observations are loaded by this function."""
    grid, routes, labels = diagrams(row)
    levels = level_origins(config, fields, row)
    placement = placement_height(config, fields, row, settings, grid, routes, labels, tools)
    vista = vista_parameters(config, fields, row, settings)
    stamps = levels["levels"][:-1] if vista else levels["levels"]
    selection = TerrainFilter.from_config(config, fields)
    patches = load_patches(stamps, settings, config.directory.parent / "levels", selection=selection)
    merge = tools / "generation_height_patch_gpu.exe"
    local_heights = render_patches(placement, patches, merge)
    height = render_patches(local_heights, [], merge, vista=vista, encode=True)
    zone = zone_lookup(grid, labels, gpu=tools / "generation_material_gpu.exe")
    return TerrainResult(grid, routes, labels, patches, levels, placement, local_heights,
                         height, apply_density(zone, patches), vista)


def write_rasters(result, output, *, intermediates=False):
    arrays = {"height.u16": result.height, "zone.u32": result.zone}
    if intermediates:
        arrays.update({"placement.f32": result.placement, "local.f32": result.local_heights})
    digests = {}
    for name, data in arrays.items():
        with (output / name).open("xb") as stream:
            data.tofile(stream)
        digests[name] = hashlib.sha256(data).hexdigest()
    return digests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    parser.add_argument("--tools", type=Path, default=Path("build"))
    parser.add_argument("--output", type=Path, required=True, help="New directory for maps")
    parser.add_argument("--intermediates", action="store_true")
    args = parser.parse_args()
    layout = json.loads(args.layout.read_text(encoding="utf-8"))
    settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    config = GenerationConfig(args.config / "data")
    args.output.mkdir(parents=True)
    result = synthesize(config, layout["fields"], layout["attempts"][-1], settings, args.tools)
    digests = write_rasters(result, args.output, intermediates=args.intermediates)
    print(json.dumps(dict(patches=len(result.patches), vista=result.vista, sha256=digests), indent=2))


if __name__ == "__main__":
    main()
