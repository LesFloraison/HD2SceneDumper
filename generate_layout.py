"""Compute independent normal-map attempts from static resources and a mission recipe."""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path

import numpy as np

from generation_border import border_locations, paint_faction_zone
from generation_clusters import clusters, mission_boundary
from generation_config import GenerationConfig
from generation_convoy import convoy
from generation_exploration import explorations
from generation_finalize_routes import finalize_routes
from generation_grid import predict_grid
from generation_grid_heights import corner_fields
from generation_locations import Catalogue
from generation_math import stamp_pose
from generation_merge import crossing_locations, fix_unreachable, merge_subregions, route_stamps
from generation_outposts import outposts, secondary_outposts
from generation_passes import pass_seed, retry_seed
from generation_routes import predict_routes
from generation_satellites import satellites
from generation_seed import decode_seed, load_seed
from generation_spread import freeze_and_link, spread, spread_secondary
from generation_stamps import ordered_stamps, unconnected_stamps
from generation_zone_growth import grow_zones
from generation_voronoi import build_diagram
from generation_voronoi_heights import site_heights
from generation_voronoi_priority import priority_routes
from generation_voronoi_regions import (attach_locations, basic_heights, distance_groups, link_locations, paint_corners,
                                        select_regions, special_regions)
from generation_voronoi_segments import height_sites, height_spacing, route_segments


def _location(loc, world):
    return {**asdict(loc), "stamp_id": f"{loc.stamp_id:016x}",
            "pose": stamp_pose(loc.x, loc.y, loc.angle, world) if loc.stamp_id else None}


def structured_routes(config, fields, *, seed=None):
    """Compute one partial structured layout through street props (op 171)."""
    return structured_attempt(config, fields, seed=seed)[0]


def structured_attempt(config, fields, *, seed=None):
    """Keep live geometry and location records for height-dependent city passes."""
    from generation_city_routes import modify_city_routes
    from generation_city_stamps import city_stamps
    from generation_structured import apply_structured_zones, structured_locations

    params = config.parameters(fields)
    if params["map_type"] != 2:
        raise ValueError("Expected a structured map to compute urban roads")
    if seed is None:
        seed = fields["mission_seed"]
    world = params["world"]
    bounds, sites = predict_grid(world, params["spacing"], params["fraction"])
    grid = build_diagram(sites, bounds)
    source = structured_locations(config, fields, seed, grid)
    routes, areas, owners = source["routes"], source["areas2"], source["owners"]
    states, locations = source["states"], source["locations"]
    priority = priority_routes(config, fields, seed, grid, routes, owners, areas, locations)
    states[8] = priority["width_state"]
    stamps = unconnected_stamps(config, locations)
    unreachable = fix_unreachable(config, fields, routes, areas)
    apply_structured_zones(config, fields, routes, areas, seed=seed)
    merge = merge_subregions(config, fields, seed, routes, areas, priority["types"], priority["flags"])
    states[19] = merge["end_state"]
    crossings, states[136] = crossing_locations(config, fields, seed, routes, merge)
    locations.extend(crossings)
    stamps.extend(unconnected_stamps(config, crossings))
    final = dict(params, boundary_fraction=mission_boundary(config, params, locations))
    paths = route_segments(routes, merge["active"], subregions=areas["ids"], map_type=2)
    stats = {}
    samples = list(height_sites(seed, routes, paths, height_spacing(config, areas), stats=stats))
    states[3] = stats["end_state"]
    roads = modify_city_routes(config, fields, routes, areas, locations, merge["flags"], priority["widths"])
    states[173] = pass_seed(seed, "modify_city_routes_through_mission_stamps")
    street, states[171] = city_stamps(config, fields, seed, routes, areas, roads, parameters=final,
                                     occupied=stamps)
    metres = site_heights(seed, config, fields, routes, areas, merge, paths, priority["widths"], samples)
    row = dict(stage="structured_roads", complete=False, seed=seed, parameters=final, states=states,
                unreachable=unreachable, locations=[_location(t, world) for t in locations],
                road_stamps=[s.record(world) for s in street],
                location_stamps=[s.record(world) for s in stamps], route_sites=routes.sites,
                route_bounds=source["boxes"], route_owners=owners, final_subregion_ids=areas["ids"],
                final_height_groups=areas["groups"], final_cell_types=areas["cells"],
                merged=merge["merged"], merged_flags=merge["flags"], merge_order=merge["order"],
                crossing_vertices=merge["crossing_vertices"], road_segments=paths, height_sites=samples,
                road_types=priority["types"], registered_widths=priority["widths"], road_flags=roads["flags"],
                road_widths=roads["widths"], vertex_flags=roads["vertex_flags"], height_values=metres)
    return row, grid, routes, areas, merge, locations


def attempts(config, fields, count=128, *, all_sites=False, include_levels=False):
    """Emit predictions, without a capture, trace, or an observed successful seed."""
    if not 1 <= count <= 128:
        raise ValueError("Expected an attempt limit between 1 and 128")
    seed = fields["mission_seed"]
    params = config.parameters(fields)
    if params["map_type"] == 2:
        raise ValueError("Structured maps need city-specific route reconstruction and placement")
    catalogue = Catalogue(config, fields)
    region = config.region(fields)
    world = params["world"]
    bounds, sites = predict_grid(world, params["spacing"], params["fraction"])
    grid = build_diagram(sites, bounds)
    for index in range(count):
        if index:
            fields = dict(fields, _restarts=index)
            updated = config.parameters(fields)
            # Only re-read the candidate levels when the effective range changes.
            if updated != params:
                params = updated
                catalogue = Catalogue(config, fields)
        route = predict_routes(seed, world=world, spacing=params["route_spacing"], map_type=params.get("map_type", 0),
                               fraction=params["fraction"], mission_fraction=params["mission_fraction"],
                               margin=params["margin"])
        routes = build_diagram(route["sites"], route["bounds"], routes=True)
        boxes, owners = paint_corners(grid, routes)
        initial, states = catalogue.place(seed)
        initial += outposts(config, fields, seed, initial)
        groups = clusters(config, fields, seed, initial)
        placed, states[139] = spread(config, fields, seed, initial, groups)
        placed = freeze_and_link(config, placed)
        special = special_regions(seed, grid, routes, owners, region,
                                  xy=[(v.x, v.y) for v in placed],
                                  clusters=[g.members for g in groups],
                                  world=world, mission_fraction=params["mission_fraction"])
        heights = basic_heights(seed, grid, routes, region, special_types=special["types"])
        heights["groups"] = distance_groups(region, routes.sites, heights["groups"], params["route_spacing"])
        selected = select_regions(seed, region, heights, special["types"])
        areas = attach_locations(seed, config, region, routes, heights, special, selected, placed)
        states.update({7: route["end_state"], 118: special["end_state"],
                       116: heights["end_state"], 120: selected["end_state"], 124: areas["end_state"]})
        mandatory, states["mandatory"] = explorations(config, fields, seed, placed, grid, routes,
                                                     owners, areas, groups=groups)
        queue = secondary_outposts(config, fields, seed)
        # Optional exploration sees the enlarged clusters from spread pass 2.
        # Preserve the op 24 values in layout.json for the earlier stage.
        expanded_groups = [replace(g, members=g.members.copy()) for g in groups]
        expanded, states["secondary"] = spread_secondary(config, fields, seed, placed + mandatory,
                                                        expanded_groups, routes, areas)
        optional, states["optional"] = explorations(config, fields, seed, expanded, grid, routes,
                                                   owners, areas, optional=True, groups=expanded_groups)
        exploration = expanded + optional
        satellites_here, states[142] = satellites(config, fields, seed, exploration, routes, areas)
        border, states[133] = border_locations(config, fields, seed)
        locations = exploration + satellites_here + border
        painted = {**areas, **{k: list(areas[k]) for k in ("ids", "groups", "cells")}}
        states[40] = paint_faction_zone(config, fields, seed, locations, routes=routes, areas=painted)
        if params["map_type"] == 1:
            routes, painted, states[164] = finalize_routes(config, params, seed, boxes, painted)
            # +F69180 clears the old attachment bit on the new graph.
            locations = [replace(loc, flags=loc.flags & ~0x80) for loc in locations]
            boxes, owners = paint_corners(grid, routes)
        links = link_locations(grid, owners, [(v.x, v.y) for v in locations])
        areas2 = attach_locations(seed, config, region, routes, heights, {**special, "linked": links},
                                  selected, locations, iteration=2, previous=painted)
        states["reattach"] = areas2["end_state"]
        states.update(grow_zones(config, fields, seed, grid, routes, owners, areas2))
        priority = priority_routes(config, fields, seed, grid, routes, owners, areas2, locations)
        states[8], states[134] = priority["width_state"], priority["end_state"]
        stamps = unconnected_stamps(config, locations)
        unreachable = fix_unreachable(config, fields, routes, areas2)
        merge = merge_subregions(config, fields, seed, routes, areas2, priority["types"], priority["flags"])
        states[19] = merge["end_state"]
        crossings, states[136] = crossing_locations(config, fields, seed, routes, merge)
        locations.extend(crossings)
        stamps.extend(unconnected_stamps(config, crossings))
        # Op 158 runs after the last placement. Route reconstruction must
        # still use the original, pre-placement mission_fraction.
        final_params = dict(params, boundary_fraction=mission_boundary(config, params, locations))
        _, states[9] = route_stamps(config, fields, seed)
        decision = (dict(retry=True, reason="unreachable", vertices=[], path=[]) if unreachable else
                    convoy(config, world, grid, owners, routes, merge["flags"], locations))
        states[135] = pass_seed(seed, "generate_convoy_routes")
        flags, widths = merge["flags"].copy(), priority["widths"].copy()
        for e in decision["path"]:
            flags[e] |= 0x18
            widths[e] = max(10., widths[e])
        # No height-dependent routing cost in this mode. Only materialize
        # rejected attempts' terrain geometry when requested for validation.
        paths = route_segments(routes, merge["active"], subregions=areas2["ids"], map_type=params["map_type"])
        samples, metres, terrain = [], [], []
        if all_sites or not decision["retry"]:
            stats = {}
            samples = list(height_sites(seed, routes, paths, height_spacing(config, areas2), stats=stats))
            states[3] = stats["end_state"]
            metres = site_heights(seed, config, fields, routes, areas2, merge, paths,
                                  priority["widths"], samples)
        location_stamps = [s.record(world) for s in stamps]
        if include_levels and not decision["retry"]:
            from generation_subregion_stamps import subregion_stamps
            corners, _ = corner_fields(config, fields, dict(seed=seed, final_height_groups=areas2["groups"],
                                        route_owners=owners, locations=[_location(t, world) for t in locations],
                                        location_stamps=location_stamps), grid=grid, routes=routes)
            terrain, states[43] = subregion_stamps(config, fields, seed, routes, areas2, merge, paths,
                                                   locations, flags, widths, grid=grid, corner_heights=corners,
                                                   registered_widths=priority["widths"], parameters=final_params)
        yield dict(index=index, seed=seed, parameters=final_params, states=states,
                   initial=[_location(t, world) for t in initial],
                   clusters=[asdict(g) for g in groups],
                   spread=[_location(t, world) for t in placed],
                   exploration=[_location(t, world) for t in exploration],
                   locations=[_location(t, world) for t in locations],
                   location_stamps=location_stamps,
                   route_bounds=boxes, route_owners=owners, grid_noise=heights["noise"],
                   route_sites=routes.sites if params["map_type"] == 1 else None,
                   special_indices=special["indices"], height_groups=areas["groups"],
                   subregion_ids=areas["ids"], cell_types=areas["cells"],
                   final_subregion_ids=areas2["ids"], final_height_groups=areas2["groups"],
                   final_cell_types=areas2["cells"], edge_flags=areas2["flags"],
                   priority_flags=priority["flags"], road_types=priority["types"],
                   merged=merge["merged"], merged_flags=merge["flags"], merge_order=merge["order"],
                   crossing_vertices=merge["crossing_vertices"],
                   road_segments=paths, height_sites=samples, convoy=decision,
                   height_values=metres, terrain_stamps=[s.record(world) for s in terrain],
                   road_flags=flags, registered_widths=priority["widths"], road_widths=widths,
                   secondary_templates=[f"{v.stamp_id:016x}" for v in queue])
        if not decision["retry"]:
            return
        seed = retry_seed(seed)
    raise RuntimeError(f"No valid layout in {count} attempts")


def level_origins(config, fields, result):
    """Op 49 and op 50. Use the selected variant's vista at the world origin."""
    structured = result.get("experimental_structured") and result.get("stage") == "structured_layout"
    if result.get("convoy", {}).get("retry", True) or not (result.get("terrain_stamps")
            or (structured and result.get("city_lots"))):
        raise ValueError("Need an accepted layout with terrain stamps")
    stamps = ordered_stamps(result)
    # +FBDBAE..+FBDC19 binds a zone's source ID directly to the Stamp
    # descriptor for layout. Resolve the physical .level only for loading.
    overrides = config.resource_overrides(fields)["level"]
    levels = []
    for i, stamp in enumerate(stamps):
        source = int(stamp["stamp_id"], 16)
        target = overrides.get(source, source)
        item = dict(world_index=i, hash=f"0x{target:016x}", pose=stamp["pose"])
        if structured and "city_height" in stamp:
            # +F47041 can select a flat local placement surface. The
            # actual world translation of the .level stays at Z=0.
            item["city_height"] = stamp["city_height"]
        if target != source:
            item["source_hash"] = f"0x{source:016x}"
        levels.append(item)
    variant, _, _ = config.selection(fields)
    vista = variant.u64(0x18)
    if vista:
        levels.append(dict(world_index=len(levels), hash=f"0x{vista:016x}", pose=np.eye(4).ravel().tolist()))
    return dict(level_count=len(levels), levels=levels, source="standalone_layout")


def _json(value):
    if isinstance(value, (np.generic, np.ndarray)):
        return value.tolist()
    raise TypeError(type(value))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--max-attempts", type=int, default=128)
    parser.add_argument("--all-sites", action="store_true", help="Include height sites on rejected layouts")
    parser.add_argument("--levels", type=Path, help="Also place terrain stamps and save level origins")
    parser.add_argument("--structured-roads", action="store_true",
                        help="Diagnostic for one urban or factory attempt through road geometry only")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = GenerationConfig(args.config / "data")
    fields = decode_seed(load_seed(args.seed, config=config))
    if args.structured_roads:
        if args.levels or args.all_sites:
            parser.error("--structured-roads only outputs a partial diagram")
        result = dict(build=25480438, fields=fields, **structured_routes(config, fields))
        args.output.parent.mkdir(exist_ok=True, parents=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, default=_json, allow_nan=False)
        print(f"Wrote the partial structured road diagram to {args.output}")
        return
    if args.levels and args.output.resolve() == args.levels.resolve():
        parser.error("Choose separate paths for --levels and --output")
    rows = list(attempts(config, fields, args.max_attempts, all_sites=args.all_sites,
                         include_levels=bool(args.levels)))
    result = dict(build=25480438, fields=fields, attempts=rows, stage="convoy_layout",
                  effective_seed=rows[-1]["seed"])
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(result, default=_json, allow_nan=False) + "\n", encoding="utf-8")
    if args.levels:
        output = level_origins(config, fields, rows[-1])
        args.levels.parent.mkdir(exist_ok=True, parents=True)
        args.levels.write_text(json.dumps(output, allow_nan=False) + "\n", encoding="utf-8")
        print(f"Wrote {output['level_count']} level origins to {args.levels}")
    print(f"Selected 0x{rows[-1]['seed']:08x} after {len(rows)} attempts. Wrote {args.output}")


if __name__ == "__main__":
    main()
