"""Forward location placement and route geometry on urban and factory maps."""
from dataclasses import asdict, replace

import numpy as np

from generation_border import border_locations, paint_faction_zone
from generation_city_placement import spread_cities
from generation_clusters import clusters
from generation_exploration import explorations
from generation_finalize_routes import finalize_structured
from generation_grid import grid_bounds, predict_grid
from generation_locations import Catalogue
from generation_math import F, PI, TAU, cos_approx, sin_approx
from generation_outposts import outposts, secondary_outposts
from generation_passes import pass_seed
from generation_routes import _Stream, filter_route_sites, poisson_rectangle
from generation_satellites import satellites
from generation_spread import freeze_and_link, spread, spread_secondary
from generation_voronoi import build_diagram
from generation_voronoi_regions import (attach_locations, basic_heights, distance_groups, link_locations,
                                        paint_corners, select_regions, special_regions)
from generation_zone_growth import grow_zones
from mission_objectives import _advance


# GenerationRegionSettings +0. The third structured recipe queues op 185
# but omits op 163 (+C1A778 and +C2F551).
_REBUILD_REGIONS = (0x035dca4e7ccd7b95, 0x91cbd389d8da645d)
_PATTERN_ONLY = 0x9924738af17b9252


def _pattern(settings, region, mission_kind, rng, bounds):
    """+FB9610. Mirror, rotate and offset an authored 2048 m pattern."""
    if region.u8(0x678) not in (0, 2):
        raise ValueError("Expected an authored route pattern")
    patterns = settings.array(0x190 if mission_kind == 2 else 0x160, 24)
    if not patterns:
        raise ValueError("Missing structured route patterns")
    choice = rng.draw() % len(patterns)
    source = patterns[choice].array(8, 8)
    low, high = map(F, bounds[:2])
    scale = F(region.f32(0x680))
    if not source or not np.isfinite(scale) or scale <= 0:
        raise ValueError("Invalid structured route pattern")
    half = high*F(.5) + low*F(.5)
    factor = (high-low)*F(1/2048)
    sx, sy = ((-scale if rng.draw() > 0x7fffffff else scale)*factor for _ in range(2))
    yaw = rng.fraction()*TAU
    cx, cy = (half + (rng.fraction()*F(2)-F(1))*F(100) for _ in range(2))
    c, s = cos_approx(yaw), sin_approx(yaw)
    points = []
    for p in source:
        x, y = F(p.f32(0))-F(1024), F(p.f32(4))-F(1024)
        points.append(((x*c-y*s)*sx+cx, (x*s+y*c)*sy+cy))
    if not np.isfinite(points).all():
        raise ValueError("Invalid structured route site")
    return choice, points


def initial_routes(config, fields, seed):
    """Predict op 7, before forced zone assignments and re-triangulation."""
    params = config.parameters(fields)
    if params["map_type"] != 2:
        raise ValueError("Expected a structured urban or factory layout")
    settings, = config.records("generation_settings")
    bounds = grid_bounds(params["world"], params["fraction"])
    rng = _Stream(seed)
    choice, points = _pattern(settings, config.region(fields), fields["mission_kind"], rng, bounds)
    center = F(params["world"])*F(.5)
    inner = (center*F(params["mission_fraction"])+F(params["margin"]))/center
    result = filter_route_sites(rng, points, bounds, center, inner, len(points))
    return dict(result, pattern=choice, map_type=2, finalized=False)


def forced_zones(config, fields, routes, *, seed=None):
    """Op 185, +FB8DD0. Project a selected zone pattern onto route sites."""
    region = config.region(fields)
    rules = region.inline(0x684, 0x254)
    if not rules.u8(0) & 1:
        return None
    params = config.parameters(fields)
    settings, = config.records("generation_settings")
    patterns = settings.array(0x1a0, 0x118)
    choices = []
    for i in range(16):
        key = rules.u32(0x1d4+4*i)
        if not key:
            break
        choices.append(key)
    if not choices or not patterns:
        raise ValueError("Missing structured zone pattern")
    # +F7193E and +FB9335. Both invocations use the attempt seed directly,
    # with the full 64-bit remainder instead of a named pass stream.
    if seed is None:
        seed = fields["mission_seed"]
    key = choices[_advance(seed) % len(choices)]
    pattern = next((p for p in patterns if p.u32(8) == key), patterns[0])
    dim = min(pattern.u8(0xc), 16)
    scale = F(max(.5, min(1., pattern.f32(0x10))))
    center = F(params["world"])*F(.5)
    radius = center*F(params["mission_fraction"])
    width = int((radius+radius) / scale)
    if dim == 0 or width < dim:
        raise ValueError("Invalid structured zone dimensions")
    step, half = F(width//dim), F(width//2)
    angle = -(F(seed)*F(2**-32)*PI)
    c, s = cos_approx(angle), sin_approx(angle)
    zones = {}
    for i in range(16):
        rule = region.inline(0x238+68*i, 68)
        if not rule.u32(0):
            break
        zones.setdefault(rule.u32(0), (rule.u32(4), rule.u32(0x10)))
    result = dict(pattern=pattern.text(0), ids=[], cells=[], groups=[])
    for x, y in routes.sites:
        dx, dy = F(x)-center, F(y)-center
        u = max(0, min(dim-1, int((half+(dx*c-dy*s))/step)))
        v = max(0, min(dim-1, int((half+(dx*s+dy*c))/step)))
        slot = pattern.u8(0x15 + dim*v + u)
        if slot >= 16:
            raise ValueError("Invalid zone pattern index")
        key = rules.u32(0x214 + 4*slot)
        for i in range(16):
            if rules.u8(0x144+i) == fields["mission_kind"] and rules.u32(0x154+4*i) == key:
                key = rules.u32(0x194+4*i)
                break
        if key not in zones:
            raise ValueError("No structured zone rule for subregion")
        zone, group = zones[key]
        result["ids"].append(key)
        result["cells"].append(zone)
        result["groups"].append(group)
    return result


def apply_structured_zones(config, fields, routes, areas, *, seed=None):
    """Second op 185, after op 125 and before merging the subregions."""
    forced = forced_zones(config, fields, routes, seed=seed)
    if forced is not None:
        for key in ("ids", "cells", "groups"):
            areas[key] = forced[key]


def _trim_neighbors(bounds, donors, fixed, structured):
    """+FD13F0. Removal can expose another neighbour, so rebuild until stable."""
    while True:
        result = build_diagram(donors, bounds, routes=True)
        remove = {result.sites[j] for i, point in enumerate(result.sites)
                  if point in structured for j in result.neighbors(i)
                  if result.sites[j] not in fixed}
        if not remove:
            return result
        for point in remove:
            del donors[point]


def rebuild_nature(config, fields, seed, routes, forced, *, grid=None, owners=None):
    """Op 163. Return the placement diagram, inherited zones and end state.

    The pass is skipped for one region recipe. Unassigned subregions and
    fully structured patterns consume no draws and keep the current graph.
    """
    region = config.region(fields)
    if region.u64(0) == _PATTERN_ONLY:
        return routes, forced, None
    if region.u64(0) not in _REBUILD_REGIONS:
        raise ValueError("Unknown structured region recipe")
    rng = _Stream(seed, "revoronoi")
    if forced is None:
        return routes, forced, rng.state
    zones = config.records("zone_data")
    if (any(len(forced[key]) != len(routes.sites) for key in ("ids", "groups", "cells")) or
            any(not 1 <= z <= len(zones) for z in forced["cells"])):
        raise ValueError("Invalid forced route settings")
    data = [zones[z-1] for z in forced["cells"]]
    structured = {i for i, zone in enumerate(data) if zone.u8(0x170) & 3}
    # +FD0EF1 assigns the sampler's spacing for every natural zone,
    # retaining the final value. +FD11A5 uses the candidate's donor zone
    # for its distance to the preserved ring. Both use ZoneSettings +18C.
    steps = [F(z.f32(0x18c)) for i, z in enumerate(data) if i not in structured]
    if not steps:
        return routes, forced, rng.state
    if not all(np.isfinite(s) and s > 0 for s in steps):
        raise ValueError("Invalid natural spacing in structured routes")
    params = config.parameters(fields)
    bounds = grid_bounds(params["world"], params["fraction"])
    lo, hi, radius = map(F, bounds)
    center = F(params["world"])*F(.5)
    inner = (center*F(params["mission_fraction"])+F(params["margin"]))/center
    outer2, inner2 = radius*radius, (center*inner)*(center*inner)
    candidates = poisson_rectangle(rng, steps[-1], (lo, lo, hi, hi))
    # Keep each structured site and the original outer ring around it.
    keep = structured | {j for i in structured for j in routes.neighbors(i)}
    donors = {p: i for i, p in enumerate(routes.sites) if i in keep}
    fixed = set(donors)
    points = np.asarray(list(donors), F)
    if grid is None:
        grid_bounds_xy, grid_sites = predict_grid(params["world"], params["spacing"], params["fraction"])
        grid = build_diagram(grid_sites, grid_bounds_xy)
    if owners is None:
        _, owners = paint_corners(grid, routes)
    sources = link_locations(grid, owners, candidates)
    for (x, y), source in zip(candidates, sources, strict=True):
        if source in keep:
            continue
        if fixed:
            dx, dy = (points - (x, y)).T
            if np.any(np.sqrt(dx*dx + dy*dy) < F(data[source].f32(0x18c))):
                continue
        dx, dy = x-center, y-center
        d2 = dx*dx + dy*dy
        if d2 >= outer2 or (d2 >= inner2 and rng.fraction() > F(.2)):
            continue
        donors.setdefault((float(x), float(y)), source)
    # Every retained site has a donor at zero distance. +FCFA10 selects
    # the first such candidate, including when sites are coincident.
    result = _trim_neighbors(bounds, donors, fixed, {routes.sites[i] for i in structured})
    inherited = {key: [forced[key][donors[p]] for p in result.sites] for key in ("ids", "groups", "cells")}
    return result, inherited, rng.state


def _prepare(config, fields, seed, grid=None):
    if fields["mission_kind"] not in (1, 2, 3, 6):
        raise ValueError("Expected a regular, Horde, objective or Blitz mission")
    route = initial_routes(config, fields, seed)
    diagram = build_diagram(route["sites"], route["bounds"], routes=True)
    forced = forced_zones(config, fields, diagram, seed=seed)
    owners = paint_corners(grid, diagram)[1] if grid is not None else None
    placement, zones, state = rebuild_nature(config, fields, seed, diagram, forced, grid=grid, owners=owners)
    locations, states = Catalogue(config, fields).place(seed)
    locations += outposts(config, fields, seed, locations)
    states[7] = route["end_state"]
    if state is not None:
        states[163] = state
    groups = clusters(config, fields, seed, locations)
    data = dict(stage="structured_initial", parameters=config.parameters(fields),
                routes=route, route_sites=diagram.sites, forced_zones=forced,
                placement_sites=placement.sites, placement_zones=zones, revoronoi_state=state,
                initial=[asdict(p) for p in locations], clusters=[asdict(g) for g in groups])
    return data, placement, owners, locations, groups, states


def initial_layout(config, fields):
    """Return independent pre-placement inputs, never a complete level list."""
    return _prepare(config, fields, fields["mission_seed"])[0]


def structured_locations(config, fields, seed, grid):
    """Generate the route and location inputs to op 8, without a capture.

    The caller owns the retry policy, subsequent route passes and the
    second forced layout after fixing unreachable cells.
    """
    params, region = config.parameters(fields), config.region(fields)
    data, routes, owners, initial, groups, states = _prepare(config, fields, seed, grid)
    areas = data["placement_zones"]
    align = region.u64(0) in _REBUILD_REGIONS
    primary, states[139] = spread(config, fields, seed, initial, groups)
    first, second = {}, {}
    if align:
        primary, first = spread_cities(config, fields, routes, areas, primary)
        states[140] = pass_seed(seed, "spread_locations_cities_1")
    primary = freeze_and_link(config, primary)
    forced = areas is not None
    if areas is None:
        special = special_regions(seed, grid, routes, owners, region, xy=[(v.x, v.y) for v in primary],
                                  clusters=[g.members for g in groups], world=params["world"],
                                  mission_fraction=params["mission_fraction"])
        heights = basic_heights(seed, grid, routes, region, special_types=special["types"])
        heights["groups"] = distance_groups(region, routes.sites, heights["groups"], params["route_spacing"])
        selected = select_regions(seed, region, heights, special["types"])
        areas = attach_locations(seed, config, region, routes, heights, special, selected, primary)
        states.update({118: special["end_state"], 116: heights["end_state"],
                       120: selected["end_state"], 124: areas["end_state"]})
    else:
        # +F36AF2, +F36F88 and +F8104A bypass the standard height and
        # attachment calculations. The preassigned groups stay intact.
        heights = dict(noise=np.zeros(len(grid.vertices), F), groups=areas["groups"])
        special = dict(indices=[-1]*len(routes.cells))
        areas = dict(areas, owners={}, flags=[0]*len(routes.edges))
    # The initial corner ownership buffer is not repainted until after
    # op 164. Forced layouts skip the normal op 124 attachment at +F8104A.
    if max(owners) >= len(routes.sites):
        raise ValueError("Missing structured zone for an initial grid corner")
    mandatory, states["mandatory"] = explorations(config, fields, seed, primary, grid, routes, owners,
                                                 areas, groups=groups)
    expanded = [replace(g, members=g.members.copy()) for g in groups]
    secondary, states["secondary"] = spread_secondary(config, fields, seed, primary+mandatory,
                                                       expanded, routes, areas)
    if align:
        secondary, second = spread_cities(config, fields, routes, areas, secondary)
        states["cities_2"] = pass_seed(seed, "spread_locations_cities_2")
    optional, states["optional"] = explorations(config, fields, seed, secondary, grid, routes, owners,
                                               areas, groups=expanded, optional=True)
    exploration = secondary + optional
    satellites_here, states[142] = satellites(config, fields, seed, exploration, routes, areas)
    border, states[133] = border_locations(config, fields, seed)
    locations = exploration + satellites_here + border
    painted = {**areas, **{k: list(areas[k]) for k in ("ids", "groups", "cells", "flags")}}
    states[40] = paint_faction_zone(config, fields, seed, locations, routes=routes, areas=painted)
    geometry, collapsed = finalize_structured(routes, params["world"])
    states[164] = pass_seed(seed, "finalize_voronoi")
    for i in collapsed:
        painted["flags"][i] |= 3
    boxes, owners = paint_corners(grid, geometry)
    links = link_locations(grid, owners, [(v.x, v.y) for v in locations])
    if forced:
        areas2 = painted
        areas2["owners"] = {cell: i for i, cell in enumerate(links) if locations[i].variant != 255}
        states["reattach"] = pass_seed(seed, "attach_locations_to_route_cells_2")
    else:
        areas2 = attach_locations(seed, config, region, geometry, heights, {**special, "linked": links},
                                  selected, locations, iteration=2, previous=painted)
        states["reattach"] = areas2["end_state"]
    states.update(grow_zones(config, fields, seed, grid, geometry, owners, areas2))
    return dict(routes=geometry, areas2=areas2, locations=locations, owners=owners, boxes=boxes,
                states=states, initial=initial, groups=groups, placed=primary, exploration=exploration,
                areas=areas, heights=heights, special=special, queue=secondary_outposts(config, fields, seed),
                mandatory=mandatory, secondary=secondary, first=first, second=second,
                collapsed=collapsed, links=links, data=data)


def placement_layout(config, fields):
    """Return a serializable diagnostic through the second region attachment."""
    params = config.parameters(fields)
    bounds, sites = predict_grid(params["world"], params["spacing"], params["fraction"])
    result = structured_locations(config, fields, fields["mission_seed"], build_diagram(sites, bounds))
    data = result["data"]
    data.update(stage="structured_placement", primary=[asdict(p) for p in result["placed"]],
                mandatory=[asdict(p) for p in result["mandatory"]],
                secondary=[asdict(p) for p in result["secondary"]],
                primary_cells=result["first"], secondary_cells=result["second"], primary_zones=result["areas"],
                locations=[asdict(p) for p in result["locations"]], final_zones=result["areas2"],
                route_geometry=asdict(result["routes"]), collapsed_edges=result["collapsed"],
                linked_cells=result["links"], states=result["states"])
    return data
