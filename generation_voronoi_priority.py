"""Normal-map route widths, stamp entry selection and priority connections."""
import math

import numpy as np
from numpy import float32 as f32

from generation_math import HALF_PI, _center, box_corners
from generation_passes import pass_seed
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


def priority_routes(config, fields, seed, grid, routes, owners, areas, locations):
    """Ops 8 and 134. Compute priorities in two passes, reusing previous paths.

    Restricted to the uniform width, ordinary terrain variant. With IDs 7
    and above, the type 1..6 traversal multipliers never apply.
    """
    params = config.parameters(fields)
    if params["map_type"] or min(areas["ids"]) < 7:
        raise ValueError("Unsupported priority route map or traversal weights")
    zones = config.records("zone_data")
    widths = set()
    for cell in set(areas["cells"]):
        zone = zones[cell - 1]
        if zone.u8(0x170) & 10:
            raise ValueError("Unsupported zone restrictions on priority routes")
        widths.update((zone.f32(0x198), zone.f32(0x19c)))
    if widths != {2.}:
        raise ValueError("Variable route widths are unsupported")
    flags = list(areas["flags"])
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
            path = route_path(routes, start[1], target[1], allowed=allowed, flags=flags)
            if path:
                candidates.append((start[1], target[1], len(path)))
    paths = []
    for start, target, _ in ordered(candidates, key=lambda item: item[2]):
        path = route_path(routes, start, target, allowed=allowed, flags=flags)
        for edge in path:
            flags[edge] |= 8
        paths.append(path)
    return dict(flags=flags, types=[3] * len(flags), widths=[2.] * len(flags), paths=paths,
                end_state=pass_seed(seed, "generate_priority_routes"),
                width_state=pass_seed(seed, "adjust_routes_for_zones"))
