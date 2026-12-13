"""Op 164. Colony site replacement and structured city vertex merging."""
import numpy as np
from numpy import float32 as F

from generation_grid import grid_bounds
from generation_routes import _Stream, poisson_rectangle
from generation_voronoi import Diagram, Edge, build_diagram
from generation_voronoi_segments import _fixed_grid


def _candidates(rng, bounds, fixed, step):
    lo, hi, _ = bounds
    if fixed:
        # Unlike op 7, disk rejection follows the creation of the fringe.
        return np.asarray(_fixed_grid(step, (lo, lo, hi, hi)), F)
    return np.asarray(poisson_rectangle(rng, step, (lo, lo, hi, hi)), F)


def finalize_structured(routes, world):
    """+FBBB20. Merge nearby road junctions without changing route IDs.

    Collapsed edges keep their original slots and vertex links. The native
    pass removes them from both cells and sets the low two edge flag bits.
    """
    buckets = [[] for _ in range(24*24)]
    points = []

    def bucket(p):
        x, y = (min(23, int(F(a)/F(world)*F(23))) for a in p)
        return y*24 + x

    def distance2(p, q):
        dx, dy = p[0]-q[0], p[1]-q[1]
        return dx*dx + dy*dy

    def insert(p):
        # +FB9B10. Deduplication precedes quantization, and only searches
        # the current bucket. Merged vertices are inserted here as well.
        group = buckets[bucket(p)]
        for i in group:
            if distance2(p, points[i]) <= F(.1):
                return i
        if len(group) >= 16:
            raise ValueError("Structured route bucket overflow requires a layout retry")
        group.append(len(points))
        points.append(tuple(np.floor(F(a)*F(8))*F(.125) for a in p))
        return group[-1]

    def neighbors(p):
        y, x = divmod(bucket(p), 24)
        return [i for row in range(max(0, y-1), min(24, y+2))
                for col in range(max(0, x-1), min(24, x+2))
                for i in buckets[24*row+col] if distance2(p, points[i]) < F(100)]

    def mean(ids):
        inv = F(1)/F(len(ids))
        return tuple(sum((points[i][axis] for i in ids), F(0))*inv for axis in (0, 1))

    # Use the welded corners rather than the per-edge, pre-weld points.
    links = [[insert(tuple(map(F, routes.vertices[k]))) for k in edge.vertices] for edge in routes.edges]
    for group in buckets:
        # New means are visible during this sweep. Old points remain in
        # their buckets even after all of their edges have moved.
        for i in group:
            close = neighbors(points[i])
            if len(close) <= 1:
                continue
            cluster = neighbors(mean(close))
            if not cluster:
                raise ValueError("Invalid structured route vertex cluster")
            target = insert(mean(cluster))
            merged = set(cluster)
            for pair in links:
                if pair[0] in merged:
                    pair[0] = target
                if pair[1] in merged:
                    pair[1] = target
    ids, vertices, edges, vertex_edges, collapsed = {}, [], [], [], []
    for i, (pair, edge) in enumerate(zip(links, routes.edges, strict=True)):
        for k in dict.fromkeys(pair):
            if k not in ids:
                ids[k] = len(vertices)
                vertices.append(tuple(map(float, points[k])))
                vertex_edges.append([])
            vertex_edges[ids[k]].append(i)
        a, b = map(ids.get, pair)
        if a == b:
            collapsed.append(i)
        edges.append(Edge((a, b), edge.cells, (vertices[a], vertices[b])))
    removed = set(collapsed)
    cells = [[e for e in row if e not in removed] for row in routes.cells]
    return Diagram(list(routes.sites), vertices, edges, cells, vertex_edges), collapsed


def finalize_routes(config, params, seed, boxes, painted):
    """Select sites in preliminary cell order, then rebuild the adjacency graph."""
    rng = _Stream(seed, "finalize_voronoi")
    zones = config.records("zone_data")
    bounds = grid_bounds(params["world"], params["fraction"])
    pools, points, donors, fixed = {}, [], [], []
    for i, ((l, b, r, t), zone_id) in enumerate(zip(boxes, painted["cells"], strict=True)):
        zone = zones[zone_id-1]
        kind = zone.u8(0x170) & 3
        if kind & 2:
            raise ValueError("Structured city routes require a separate layout")
        step = F(zone.f32(0x18c))
        key = bool(kind), step
        if key not in pools:
            pools[key] = _candidates(rng, bounds, *key)
        sites = pools[key]
        x, y = sites.T
        for pt in sites[(x >= l) & (x < r) & (y >= b) & (y < t)]:
            points.append(tuple(map(float, pt)))
            donors.append(i)
            if kind:
                fixed.append((len(points)-1, step))

    # Preserve the four axis-aligned sides of every fixed site by adding
    # neighbours one full grid step away. New neighbours inherit the nearest
    # ordinary site's settings, including sites suppressed by the clearance.
    original = np.asarray(points, F)
    natural = np.ones(len(points), bool)
    natural[[k for k, _ in fixed]] = False
    keep = np.ones(len(points), bool)
    known = set(points)
    for k, step in fixed:
        x, y = points[k]
        distance = np.sum((original-original[k])**2, axis=1)
        keep[natural & (distance < (step*F(2))**2)] = False
        for dx, dy in ((-step, 0), (step, 0), (0, -step), (0, step)):
            point = float(x+dx), float(y+dy)
            if point in known or not natural.any():
                continue
            delta = original - np.asarray(point, F)
            closest = np.argmin(np.where(natural, np.sum(delta*delta, axis=1), np.inf))
            points.append(point)
            donors.append(donors[closest])
            known.add(point)

    center = F(params["world"])*F(.5)
    inner = center*F(params["mission_fraction"])+F(params["margin"])
    radius2 = F(bounds[2])**2
    # +FCFA10 takes the nearest donor from the complete pool, including
    # suppressed candidates. Coincident points keep the first donor.
    first = {}
    selected = set()
    for k, point in enumerate(points):
        first.setdefault(point, donors[k])
        if k < len(original) and natural[k]:
            d2 = np.sum((original[k]-center)**2)
            if not keep[k] or d2 > radius2 or (d2 >= inner**2 and rng.fraction() > F(.2)):
                continue
        # A fixed neighbour can land outside the diagram on a wide
        # mission. Retain the donor pool but prune the fringe to the
        # clipping square before building the route graph.
        if all(bounds[0] <= value <= bounds[1] for value in point):
            selected.add(point)
    routes = build_diagram(selected, bounds, routes=True)
    source = [first[point] for point in routes.sites]
    areas = {key: [painted[key][i] for i in source] for key in ("ids", "groups", "cells")}
    areas.update(flags=[0]*len(routes.edges), owners={})
    return routes, areas, rng.state
