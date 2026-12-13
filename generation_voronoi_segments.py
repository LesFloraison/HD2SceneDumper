"""Route boundary subdivision, association and fine height samples."""
from dataclasses import dataclass

import numpy as np
from numpy import float32 as f32

from generation_passes import pass_seed
from generation_routes import poisson_rectangle
from generation_voronoi import Diagram
from generation_voronoi_regions import _LATTICE, _Stream, _contains, _simplex


def _norm(vectors):
    return np.sqrt(vectors[:, 0] * vectors[:, 0] + vectors[:, 1] * vectors[:, 1])


def route_segments(routes: Diagram, active, *, subregions=None, map_type=0):
    """Sample noise-displaced chains for the ordinary terrain edges selected by op 19.

    active contains the edge IDs still visible after merging. Cubic curves
    generated for road connections follow a different algorithm.
    """
    indices = sorted(set(active))
    if any(i < 0 or i >= len(routes.edges) for i in indices):
        raise ValueError("Invalid route edge ID")
    if not indices:
        return {}
    if subregions is not None and len(subregions) != len(routes.cells):
        raise ValueError("Expected one subregion per route cell")
    # +F38B00. Special subregions 1..6 damp the displacement on either
    # side of an edge. Cities retain the same sample count on straight edges.
    special = [subregions is not None and any(c >= 0 and 1 <= subregions[c] <= 6
                                             for c in routes.edges[i].cells) for i in indices]
    amplitude = np.where(special, f32(1), f32(2.8))
    a = np.asarray([routes.edges[i].points[0] for i in indices], f32)
    b = np.asarray([routes.edges[i].points[1] for i in indices], f32)
    length = _norm(b - a)
    if np.any(length <= 0):
        raise ValueError("Degenerate route edge")
    steps = (length / f32(5) + f32(1)).astype(np.int32)
    distance = length / steps.astype(f32)
    direction = (b - a) / length[:, None]
    normal = np.column_stack((-direction[:, 1], direction[:, 0]))
    paths = {i: [routes.edges[i].points[0]] for i in indices}
    # +F38D80..+F38F16. All chains use the same unshuffled noise field.
    # Step toward the endpoint, then offset along the original edge normal.
    permutation = np.asarray(_LATTICE, np.int32)
    previous = a.copy()
    for k in range(1, steps.max()):
        which = np.flatnonzero(k < steps)
        last = previous[which]
        delta = b[which] - last
        noise = _simplex(permutation, last, f32(.013) * f32(.5))
        shift = (abs(noise) * f32(2) - f32(1)) * amplitude[which]
        if map_type in (1, 2):
            shift.fill(0)
        remaining = (steps[which] - k).astype(f32)
        shift *= np.where(remaining < 3, f32(1) - f32(1) / remaining, f32(1))
        length = _norm(delta)
        step = np.divide(delta, length[:, None], out=np.zeros_like(delta),
                         where=length[:, None] >= f32(.0001))
        xy = last + step * distance[which, None] + shift[:, None] * normal[which]
        xy = np.clip(xy, f32(0), f32(2048))
        previous[which] = xy
        for index, point in zip(which, xy, strict=True):
            paths[indices[index]].append((float(point[0]), float(point[1])))
    for i in indices:
        paths[i].append(routes.edges[i].points[1])
    return paths


def expanded_bounds(routes: Diagram, paths):
    """Update each cell's original bounds to include all curved segments."""
    result = []
    for links in routes.cells:
        x, y = zip(*(pt for i in links for pt in paths.get(i, routes.edges[i].points)))
        result.append((min(x), min(y), max(x), max(y)))
    return result


def order_edges(routes: Diagram, links):
    """+F93270 and +F93310 move the next connecting edge into each successive slot."""
    ordered = list(links)
    for i in range(1, len(ordered)):
        endpoints = routes.edges[ordered[i-1]].vertices
        for j in range(i, len(ordered)):
            a, b = routes.edges[ordered[j]].vertices
            if a in endpoints or b in endpoints:
                ordered[i], ordered[j] = ordered[j], ordered[i]
                break
        else:
            break
    return ordered


def height_polygon(routes: Diagram, cell, paths):
    """Reconstruct the op 3 local clipping polygon in route-cell edge order."""
    order = order_edges(routes, routes.cells[cell])
    a, b = routes.edges[order[0]].vertices
    last = routes.edges[order[-1]].vertices
    v = a if a in last else (b if b in last else last[1])
    points = []

    def add(point):
        if not any((x-point[0])**2 + (y-point[1])**2 < .0001 for x, y in points):
            points.append(point)

    if order[0] not in paths:
        add(routes.vertices[v])
    for i in order:
        a, b = routes.edges[i].vertices
        if i in paths:
            if min(len(routes.vertex_edges[a]), len(routes.vertex_edges[b])) <= 1:
                continue
            for point in paths[i] if v == a else reversed(paths[i]):
                add(point)
        elif v not in (a, b):
            continue
        v = b if v == a else a
        add(routes.vertices[v])
    return points


@dataclass(frozen=True)
class FixedGrid:
    step: float


def height_spacing(config, areas):
    """Select the op 3 sampler and interval from each route's ZoneSettings."""
    zones = config.records("zone_data")
    result = []
    for kind in areas["cells"]:
        if not 1 <= kind <= len(zones):
            raise ValueError("Unknown subregion zone type")
        zone = zones[kind - 1]
        # +F941CE..+F9421B. The divisor is 2 for fixed grids, 4 for Poisson.
        size = zone.f32(0x18c)
        if not np.isfinite(size) or size <= 0:
            raise ValueError("Expected a positive zone height sampling interval")
        result.append(FixedGrid(size * .5) if zone.u8(0x170) & 1 else size * .25)
    return result


def _fixed_grid(step, bounds):
    """+C126F2..+C12936. X varies fastest, with a half step even for odd counts."""
    x0, y0, x1, y1 = map(f32, bounds)
    step = f32(step)
    if not np.isfinite(step) or step <= 0 or x1 <= x0 or y1 <= y0:
        raise ValueError("Invalid height grid bounds or spacing")

    def axis(lo, hi):
        count = int(np.ceil((hi-lo) / step))
        center = lo + (hi-lo)*f32(.5)
        return (np.arange(count, dtype=f32) - f32(count // 2))*step + step*f32(.5) + center

    xs, ys = axis(x0, x1), axis(y0, y1)
    return [(x, y) for y in ys for x in xs]


def height_sites(seed, routes: Diagram, paths, spacing, *, stats=None):
    """Yield the op 3 site lists in order. Input is the post-merge route geometry.

    Poisson polygons share one stream. Fixed grids consume no random draws
    and use the same polygon clipping and removal order.
    """
    rng = _Stream(pass_seed(seed, "generate_subregion_voronoi"))
    for i, step in enumerate(spacing):
        polygon = height_polygon(routes, i, paths)
        x, y = zip(*polygon)
        bounds = min(x), min(y), max(x), max(y)
        # The 10 m fine-site spacing may span more than 64 bins in a
        # large outer cell. A 1,362 m world clip fits within 193 bins.
        points = (_fixed_grid(step.step, bounds) if isinstance(step, FixedGrid)
                  else poisson_rectangle(rng, f32(step), bounds, grid_limit=256))
        if points:
            x, y = np.asarray(points, dtype=f32).T
            valid = _contains(polygon, x, y).tolist()
            j = 0
            while j < len(points):
                if valid[j]:
                    j += 1
                else:
                    points[j], valid[j] = points[-1], valid[-1]
                    points.pop()
                    valid.pop()
        yield [(float(x), float(y)) for x, y in points]
    if stats is not None:
        stats.update(draws=rng.draws, end_state=rng.state)
