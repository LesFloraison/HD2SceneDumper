"""Synthesize height and zone fields from an independent layout and static assets."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import numpy as np

from generate_layout import level_origins
from generation_border import _zone_rule
from generation_config import GenerationConfig
from generation_grid import predict_grid
from generation_grid_heights import corner_fields, layout_routes
from generation_height import TerrainFilter, apply_density, load_patches, render_patches
from generation_height_mesh import height_field, quarter_height
from generation_height_stamp import stamp_height
from generation_height_zone import fix_water_height, flattening_lookup, stamp_noise, water_atlas
from generation_material import zone_lookup, zone_palette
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
    city: object = None


@dataclass
class CitySurface:
    grid: object
    routes: object
    base: np.ndarray
    quarter: np.ndarray
    heights: object


def structured_attempts(config, fields, tools, count=128):
    """Build terrain-dependent lot origins before loading any authored levels."""
    from generate_layout import structured_attempt
    from generation_city_heights import city_heights, flatten_passes, location_targets
    from generation_city_lots import city_lots
    from generation_city_walls import wall_stamps
    from generation_convoy import convoy
    from generation_passes import pass_seed, retry_seed
    from generation_subregion_stamps import subregion_stamps

    if not 1 <= count <= 128:
        raise ValueError("Expected an attempt limit between 1 and 128")
    passes = flatten_passes(config.region(fields))
    if not passes:
        raise ValueError("The pattern-only structured mode has no city height recipe")
    seed = fields["mission_seed"]
    raster = tools / "generation_material_gpu.exe"
    rows = []
    for index in range(count):
        if index:
            fields = dict(fields, _restarts=index)
        row, grid, routes, areas, merge, locations = structured_attempt(config, fields, seed=seed)
        rows.append(row)
        params, states = row["parameters"], row["states"]
        roads = dict(flags=row["road_flags"], widths=row["road_widths"], vertex_flags=row["vertex_flags"])
        decision = (dict(retry=True, reason="unreachable", vertices=[], path=[]) if row["unreachable"] else
                    convoy(config, params["world"], grid, row["route_owners"], routes, roads["flags"], locations))
        row.update(index=index, experimental_structured=True, convoy=decision)
        if decision["retry"]:
            seed = retry_seed(seed)
            continue
        if decision["path"]:
            raise ValueError("A structured convoy requires a dedicated road widening pass")
        h, flags = corner_fields(config, fields, row, grid=grid, routes=routes)
        base = height_field(config, fields, row, h, flags, raster, quarter=False)
        quarter = quarter_height(base, raster)
        heights = city_heights(config, fields, row, grid, routes, quarter)
        row["city_lots"], states[167] = city_lots(config, fields, row, routes, heights, quarter)
        # +FB6EFF writes Stamp +0x0c. +F4D367 fits op 63 independently,
        # and op 170 visits the city polygons again after water correction.
        for i, z in location_targets(config, fields, row, routes, heights, quarter).items():
            row["location_stamps"][i]["city_height"] = z
        # +C22B5F jumps past the class lookup and wall pass for shared cities.
        walls = dict(complete=True, limitations=[], counts={})
        row.update(wall_stamps=[], stage="structured_layout")
        if config.region(fields).u32(0x678) == 2:
            occupied = row["location_stamps"] + row["road_stamps"] + row["city_lots"]
            fence, walls = wall_stamps(config, fields, routes, areas, roads, parameters=params,
                                        quarter=quarter, occupied=occupied)
            states[174] = pass_seed(seed, "generate_routes_class_lookup")
            if not walls["junctions"]:
                states[175] = pass_seed(seed, "generate_city_walls")
            zones = config.records("zone_data")
            weights = {}
            for key in set(areas["cells"]):
                for group in zones[key-1].array(16, 112):
                    if not group.u16(36) & 0x400:
                        continue
                    for rec in group.array(0, 104):
                        sid = rec.u64(8)
                        weight = rec.f32(0x58) if rec.u8(0x60) & 1 else 0.
                        if weights.setdefault(sid, weight) != weight:
                            raise ValueError("Ambiguous factory wall flattening weight")
            row["wall_stamps"] = [dict(s.record(params["world"]), city_height=s.offset,
                                       city_weight=weights[s.stamp_id]) for s in fence]
        row["walls"] = walls
        gaps = ["unverified_city_placement_and_shading", *walls["limitations"]]
        if row["wall_stamps"]:
            gaps.append("factory_wall_placement_unverified")
        if config.region(fields).u32(0x678) == 2:
            gaps.append("factory_route_levelling_unverified")
        row["structured_limitations"] = gaps
        extras = row["road_stamps"] + row["city_lots"] + row["wall_stamps"]
        terrain, states[43] = subregion_stamps(
            config, fields, seed, routes, areas, merge, row["road_segments"], locations,
            roads["flags"], roads["widths"], grid=grid, corner_heights=h,
            registered_widths=row["registered_widths"], parameters=params, extra_stamps=extras)
        row["terrain_stamps"] = [s.record(params["world"]) for s in terrain]
        return rows, CitySurface(grid, routes, base, quarter, heights)
    raise RuntimeError(f"No valid structured layout in {count} attempts")


def diagrams(row):
    p = row["parameters"]
    bounds, sites = predict_grid(p["world"], p["spacing"], p["fraction"])
    grid = build_diagram(sites, bounds)
    routes = layout_routes(row, p)
    labels = [row["final_cell_types"][i] for i in row["route_owners"]]
    return grid, routes, labels


def _terrain_region(config, fields, row, labels):
    """Check the selected region, its subregion bindings and the active op 76 palette."""
    params = row["parameters"]
    variant, region, mode = config.selection(fields)
    structured = (params["map_type"] == 2 and row.get("experimental_structured")
                  and row.get("stage") == "structured_layout")
    if (row["convoy"]["retry"] or params["world"] != 2048
            or (params["map_type"] not in (0, 1, 3) and not structured)
            or mode.u8(0x1d) != params["map_type"]
            or params["region_id"] != variant.u32(0xc) or params["region_name"] != variant.text(0)):
        raise ValueError("Expected an accepted surface layout for the selected region and mode")
    if region.u32(0x678) and not structured:
        raise ValueError("Additional route levelling passes are unsupported")
    # +F4AB95..+F4ADDA. The selected 0x38-byte variant controls both
    # the water replacement lookup and a separate height modification.
    if variant.u8(0x20) & 1:
        raise ValueError("Water replacement passes are unsupported")
    # Op 40 preserves the requested subregion key even when +F28820
    # resolves a different zone for the selected faction.
    rules = {key: _zone_rule(region, key, fields["race"])
             for key in set(row["final_subregion_ids"])}
    zones = config.records("zone_data")
    for rule, zone in zip(row["final_subregion_ids"], row["final_cell_types"], strict=True):
        if not 1 <= zone <= len(zones) or not rules[rule] or rules[rule].u32(4) != zone:
            raise ValueError(f"Invalid subregion {rule} / ZoneSettings {zone} binding")
        # +FB5742, +FB6945 and +FB089C gate the three city flattening
        # passes by zone flags, independently of map type 0 or 1.
        if zones[zone-1].u8(0x170) & 2 and not structured:
            raise ValueError("City zone, stamp and road flattening passes are unsupported")
    if not set(zone_palette(labels)).issubset(row["final_cell_types"]):
        raise ValueError("Zone palette contains a zone outside the layout")
    return region


def placement_height(config, fields, row, settings, grid, routes, labels, tools, *, city=None):
    """Return the op 94 placement surface before authored terrain displacements."""
    region = _terrain_region(config, fields, row, labels)
    raster = tools / "generation_material_gpu.exe"
    if city is None:
        h, flags = corner_fields(config, fields, row, grid=grid, routes=routes)
        base = height_field(config, fields, row, h, flags, raster, quarter=False)
        quarter = quarter_height(base, raster)
    else:
        base, quarter = city.base, city.quarter
    flatten = flattening_lookup(routes, row["final_subregion_ids"], region)
    surface = stamp_height(config, row, base, quarter, flatten, stamp_noise(settings), raster,
                           fields=fields, routes=routes)
    water = water_atlas(config, fields, grid, labels)
    gpu = tools / "generation_height_zone_gpu.exe"
    surface = fix_water_height(surface, water, gpu)
    if row["parameters"]["map_type"] == 2:
        from generation_city_heights import city_heights, flatten_city
        heights = city.heights if city else city_heights(config, fields, row, grid, routes, quarter)
        surface = flatten_city(config, fields, row, routes, heights, quarter, surface, gpu)
        if region.u32(0x678) == 2:
            from generation_factory_routes import level_routes
            surface = level_routes(routes, row["road_widths"], surface, raster, gpu)
    return surface


def synthesize(config, fields, row, settings, tools=Path("build"), *, city=None):
    """Build all fields in memory. No observations are loaded by this function."""
    if city is None:
        grid, routes, labels = diagrams(row)
    else:
        grid, routes, labels = city.grid, city.routes, city.heights.labels
    levels = level_origins(config, fields, row)
    placement = placement_height(config, fields, row, settings, grid, routes, labels, tools, city=city)
    vista = vista_parameters(config, fields, row, settings)
    stamps = levels["levels"][:-1] if vista else levels["levels"]
    selection = TerrainFilter.from_config(config, fields)
    patches = load_patches(stamps, settings, config.directory.parent / "levels", selection=selection)
    merge = tools / "generation_height_patch_gpu.exe"
    local_heights = render_patches(placement, patches, merge)
    height = render_patches(local_heights, [], merge, vista=vista, encode=True)
    zone = zone_lookup(grid, labels, gpu=tools / "generation_material_gpu.exe")
    return TerrainResult(grid, routes, labels, patches, levels, placement, local_heights,
                         height, apply_density(zone, patches, gpu=merge), vista, city)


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
    vista = result.vista
    print(json.dumps(dict(patches=len(result.patches), vista=vista[:3] if vista else None,
                          vista_triangles=len(vista[3]) if vista and len(vista) > 3 else 0,
                          sha256=digests), indent=2))


if __name__ == "__main__":
    main()
