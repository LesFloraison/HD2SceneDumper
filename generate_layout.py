"""Compute independent normal-map attempts from static resources and a mission recipe."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np

from generation_border import border_locations, paint_faction_zone
from generation_clusters import clusters
from generation_config import GenerationConfig
from generation_convoy import convoy
from generation_exploration import explorations
from generation_grid import predict_grid
from generation_grid_heights import corner_fields
from generation_locations import Catalogue
from generation_math import stamp_pose
from generation_merge import merge_subregions, route_stamps
from generation_outposts import outposts, secondary_outposts
from generation_passes import pass_seed, retry_seed
from generation_routes import predict_routes
from generation_satellites import satellites
from generation_seed import decode_seed, load_seed
from generation_spread import freeze_and_link, spread, spread_secondary
from generation_stamps import unconnected_stamps
from generation_voronoi import build_diagram
from generation_voronoi_heights import site_heights
from generation_voronoi_priority import priority_routes
from generation_voronoi_regions import (attach_locations, basic_heights, link_locations, paint_corners,
                                        select_regions, special_regions)
from generation_voronoi_segments import height_sites, height_spacing, route_segments


def _location(loc, world):
    return {**asdict(loc), "stamp_id": f"{loc.stamp_id:016x}",
            "pose": stamp_pose(loc.x, loc.y, loc.angle, world) if loc.stamp_id else None}


def attempts(config, fields, count=128, *, all_sites=False, include_levels=False):
    """Emit predictions, without a capture, trace, or an observed successful seed."""
    if not 1 <= count <= 128:
        raise ValueError("Expected an attempt limit between 1 and 128")
    seed = fields["mission_seed"]
    catalogue = Catalogue(config, fields)
    params = config.parameters(fields)
    region = config.region(fields)
    world = params["world"]
    bounds, sites = predict_grid(world, params["spacing"], params["fraction"])
    grid = build_diagram(sites, bounds)
    for index in range(count):
        route = predict_routes(seed, world=world, spacing=params["route_spacing"],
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
        selected = select_regions(seed, region, heights, special["types"])
        areas = attach_locations(seed, config, region, routes, heights, special, selected, placed)
        states.update({7: route["end_state"], 118: special["end_state"],
                       116: heights["end_state"], 120: selected["end_state"], 124: areas["end_state"]})
        mandatory, states["mandatory"] = explorations(config, fields, seed, placed, grid, routes,
                                                     owners, areas)
        queue = secondary_outposts(config, fields, seed)
        expanded, states["secondary"] = spread_secondary(config, fields, seed, placed + mandatory,
                                                        groups, routes, areas)
        optional, states["optional"] = explorations(config, fields, seed, expanded, grid, routes,
                                                   owners, areas, optional=True)
        exploration = expanded + optional
        satellites_here, states[142] = satellites(config, fields, seed, exploration, routes, areas)
        border, states[133] = border_locations(config, fields, seed)
        locations = exploration + satellites_here + border
        states[40] = paint_faction_zone(config, fields, seed, locations)
        links = link_locations(grid, owners, [(v.x, v.y) for v in locations])
        areas2 = attach_locations(seed, config, region, routes, heights, {**special, "linked": links},
                                  selected, locations, iteration=2, previous=areas)
        states["reattach"] = areas2["end_state"]
        priority = priority_routes(config, fields, seed, grid, routes, owners, areas2, locations)
        states[8], states[134] = priority["width_state"], priority["end_state"]
        stamps = unconnected_stamps(config, locations)
        merge = merge_subregions(config, fields, seed, routes, areas2, priority["types"], priority["flags"])
        states[19] = merge["end_state"]
        _, states[9] = route_stamps(config, fields, seed)
        decision = convoy(config, world, grid, owners, routes, merge["flags"], locations)
        states[135] = pass_seed(seed, "generate_convoy_routes")
        flags, widths = merge["flags"].copy(), priority["widths"].copy()
        for e in decision["path"]:
            flags[e] |= 0x18
            widths[e] = max(10., widths[e])
        # No height-dependent routing cost in this mode. Only materialize
        # rejected attempts' terrain geometry when requested for validation.
        paths = route_segments(routes, merge["active"])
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
            corners, _ = corner_fields(config, fields, dict(final_height_groups=areas2["groups"],
                                        route_owners=owners, locations=[_location(t, world) for t in locations],
                                        location_stamps=location_stamps), grid=grid, routes=routes)
            terrain, states[43] = subregion_stamps(config, fields, seed, routes, areas2, merge, paths,
                                                   locations, flags, widths, grid=grid, corner_heights=corners,
                                                   registered_widths=priority["widths"])
        yield dict(index=index, seed=seed, parameters=params, states=states,
                   initial=[_location(t, world) for t in initial],
                   clusters=[asdict(g) for g in groups],
                   spread=[_location(t, world) for t in placed],
                   exploration=[_location(t, world) for t in exploration],
                   locations=[_location(t, world) for t in locations],
                   location_stamps=location_stamps,
                   route_bounds=boxes, route_owners=owners, grid_noise=heights["noise"],
                   special_indices=special["indices"], height_groups=areas["groups"],
                   subregion_ids=areas["ids"], cell_types=areas["cells"],
                   final_subregion_ids=areas2["ids"], final_height_groups=areas2["groups"],
                   final_cell_types=areas2["cells"], edge_flags=areas2["flags"],
                   priority_flags=priority["flags"], road_types=priority["types"],
                   merged=merge["merged"], merged_flags=merge["flags"], merge_order=merge["order"],
                   road_segments=paths, height_sites=samples, convoy=decision,
                   height_values=metres, terrain_stamps=[s.record(world) for s in terrain],
                   road_flags=flags, road_widths=widths,
                   secondary_templates=[f"{v.stamp_id:016x}" for v in queue])
        if not decision["retry"]:
            return
        seed = retry_seed(seed)
    raise RuntimeError(f"No valid convoy layout in {count} attempts")


def level_origins(config, fields, result):
    """Op 49 and op 50. Use the selected variant's vista at the world origin."""
    if result["convoy"]["retry"] or not result["terrain_stamps"]:
        raise ValueError("Need an accepted layout with terrain stamps")
    stamps = result["location_stamps"] + result["terrain_stamps"]
    levels = [dict(world_index=i, hash="0x"+s["stamp_id"], pose=s["pose"])
              for i, s in enumerate(stamps)]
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
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    fields = decode_seed(load_seed(args.seed))
    config = GenerationConfig(args.config / "data")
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
