"""Zone-dependent route widths, stamp entry selection and priority connections."""
import math

import numpy as np
from numpy import float32 as f32

from generation_math import HALF_PI, _center, box_corners
from generation_passes import pass_seed
from generation_routes import _Stream
from generation_spread import ordered
from generation_voronoi_regions import _contains, link_locations, route_path


def footprint_cells(stamp, loc, grid, owners, world=2048):
    """+FC8150 visits grid vertices in 95-bin X-major search order."""
    points = np.asarray(grid.vertices, f32)
    buckets = (points * (f32(95) / f32(world))).astype(np.int32)
    cell_ids = {}

    def add(mask):
        for index in sorted(np.flatnonzero(mask), key=lambda i: tuple(buckets[i])):
            cell_ids[int(owners[index])] = None

    for circle in stamp.array(0, 20):
        center = _center(circle, loc.x, loc.y, f32(loc.angle) - HALF_PI)
        radius = f32(circle.f32(8)) * f32(1.01)
        add(np.sum((points - center) ** 2, axis=1) < radius * radius)
    for rect in stamp.array(16, 28):
        add(_contains(box_corners(rect, loc.x, loc.y, loc.angle), *points.T))
    return list(cell_ids) or link_locations(grid, owners, [(loc.x, loc.y)])


def select_endpoint(config, grid, routes, owners, flags, loc, other, world=2048):
    """+F88AC0. Return (edge ID, vertex ID, entry ID), or None for no eligible exit."""
    stamp = config.stamps[loc.stamp_id]
    cells = footprint_cells(stamp, loc, grid, owners, world)
    edges = list(dict.fromkeys(e for c in cells for e in routes.cells[c]))

    def free(vertex):
        return any(not flags[e] & 3 for e in routes.vertex_edges[vertex])

    entries = []
    for i, entry in enumerate(stamp.array(0x20, 12)):
        if not entry.u8(0):
            continue
        chain = stamp.array(0x30, 32)[entry.u8(9)]
        if chain.u32(0) > 8:
            continue
        point = chain.array(8, 8)[entry.u8(10)]
        entries.append((i, _center(point, loc.x, loc.y, f32(loc.angle) - HALF_PI)))
    candidates = []
    for i, point in entries:
        for e in edges:
            edge = routes.edges[e]
            a, b = edge.vertices
            first = free(a)
            if first:
                candidates.append((math.dist(point, edge.points[0]), e, i))
            # +F88D9D carries the first endpoint's eligibility into the
            # second distance test. The final vertex must still be free.
            if first or free(b):
                candidates.append((math.dist(point, edge.points[1]), e, i))
    if not candidates:
        candidates = [(math.dist((loc.x, loc.y), p), e, 255) for e in edges
                      if not flags[e] & 3 for p in routes.edges[e].points]
    if not candidates:
        return None
    _, e, entry = min(candidates, key=lambda item: item[0])
    edge = routes.edges[e]
    ends = [(math.dist((other.x, other.y), p), v)
            for v, p in zip(edge.vertices, edge.points, strict=True) if free(v)]
    return e, min(ends, key=lambda item: item[0])[1], entry


def _traversal_costs(routes, ids):
    # +FC66B1..+FC674D uses welded route vertices and adjacent subregion IDs.
    points = np.asarray(routes.vertices, f32)
    edges = np.asarray([edge.vertices for edge in routes.edges], np.intp)
    delta = points[edges[:, 0]] - points[edges[:, 1]]
    length = np.sqrt(np.sum(delta*delta, axis=1))
    count = [sum(k >= 0 and 1 <= ids[k] <= 6 for k in edge.cells) for edge in routes.edges]
    return length * np.asarray([1, 10, 25], f32)[count]


def route_widths(zones, cells, edges, types, seed):
    """Op 8, +F36420. Use the adjacent zone ranges before convoy widening."""
    stream = _Stream(seed, "adjust_routes_for_zones")
    rules = {}
    for cell in set(cells):
        if not 1 <= cell <= len(zones):
            raise ValueError("Invalid route zone")
        zone = zones[cell - 1]
        low, high = f32(zone.f32(0x198)), f32(zone.f32(0x19c))
        if not np.isfinite((low, high)).all() or min(low, high) < 0:
            raise ValueError("Invalid route width range")
        rules[cell] = (bool(zone.u8(0x170) & 2), low, high)
    widths = []
    for edge, kind in zip(edges, types, strict=True):
        if kind == 3:
            widths.append(2.)
            continue
        sides = [rules[cells[k]] for k in edge.cells if k >= 0]
        if not sides:
            raise ValueError("Route has no adjacent zone")
        # +F36590. Only urban sides contribute on a city boundary.
        # Two urban zones use the larger minimum. Natural zones use
        # the smaller one. Even a fixed range consumes a draw.
        urban = [side for side in sides if side[0]]
        low = (max if urban else min)(side[1] for side in urban or sides)
        high = max(side[2] for side in urban or sides)
        low = min(low, high)
        widths.append(float(low + stream.fraction() * (high - low)))
    return widths, stream.state


def priority_routes(config, fields, seed, grid, routes, owners, areas, locations):
    """Ops 8 and 134. Structured maps only schedule the width pass.

    Uniform width routes use a traversal penalty for each adjacent type 1..6
    cell. The pre-existing road discount is applied by route_path.
    """
    params = config.parameters(fields)
    if params["map_type"] not in (0, 1, 2, 3) or len(areas["ids"]) != len(routes.cells):
        raise ValueError("Unsupported priority route map or inconsistent subregions")
    zones = config.records("zone_data")
    flags = list(areas["flags"])
    structured = params["map_type"] == 2
    types = [1 if structured else 3] * len(flags)
    widths, state = route_widths(zones, areas["cells"], routes.edges, types, seed)
    if structured:
        flags = [f | 0x104 for f in flags]
        return dict(flags=flags, types=types, widths=widths, paths=[], end_state=None,
                    width_state=state)
    no_priority = set()
    for cell in set(areas["cells"]):
        zone = zones[cell - 1]
        # +F36543 considers bit 1 (city road geometry), independently
        # of the fixed-grid and expansion flags on colony zones.
        if zone.u8(0x170) & 2:
            raise ValueError("Unsupported zone restrictions on priority routes")
        if zone.u8(0x170) & 8:
            no_priority.add(cell)
    costs = _traversal_costs(routes, areas["ids"])

    def path_between(start, target):
        return route_path(routes, start, target, allowed=allowed, flags=flags,
                          cost_fn=lambda e, i, j: costs[e])
    world = params["world"]
    half = world * .5
    radius = half * params["mission_fraction"]
    allowed = {i for i, e in enumerate(routes.edges) if -1 not in e.cells and
               all(math.dist((half, half), p) <= radius for p in e.points)}
    locations = [t for t in locations if t.flags & 1]
    candidates = []
    for other in locations[1:]:
        start = select_endpoint(config, grid, routes, owners, flags, locations[0], other, world)
        target = select_endpoint(config, grid, routes, owners, flags, other, locations[0], world)
        if start and target:
            path = path_between(start[1], target[1])
            if path:
                candidates.append((start[1], target[1], len(path)))
    paths = []
    for start, target, _ in ordered(candidates, key=lambda item: item[2]):
        path = path_between(start, target)
        for edge in path:
            # +F8A449 and +F8A487 check both zones after the search.
            # The path can pass through a colony without splitting it.
            if not any(k >= 0 and areas["cells"][k] in no_priority for k in routes.edges[edge].cells):
                flags[edge] |= 8
        paths.append(path)
    return dict(flags=flags, types=types, widths=widths, paths=paths,
                end_state=pass_seed(seed, "generate_priority_routes"),
                width_state=state)
