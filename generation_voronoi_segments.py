"""Route boundary subdivision and association, normal-map ops 14 and 2."""
import numpy as np
from numpy import float32 as f32

from generation_passes import pass_seed
from generation_routes import poisson_rectangle
from generation_voronoi import Diagram
from generation_voronoi_regions import _LATTICE, _Stream, _contains, _simplex


def _norm(vectors):
    return np.sqrt(vectors[:, 0] * vectors[:, 0] + vectors[:, 1] * vectors[:, 1])


def route_segments(routes: Diagram, active):
    """Sample noise-displaced chains for the ordinary terrain edges selected by op 19.

    active contains the edge IDs still visible after merging. Cubic curves
    generated for road connections follow a different algorithm.
    """
    indices = sorted(set(active))
    if any(i < 0 or i >= len(routes.edges) for i in indices):
        raise ValueError("Invalid route edge ID")
    if not indices:
        return {}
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
        shift = (abs(noise) * f32(2) - f32(1)) * f32(2.8)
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


def height_spacing(config, areas):
    """One Poisson interval per route, in metres. Zone IDs are one-based."""
    zones = config.records("zone_data")
    result = []
    for kind in areas["cells"]:
        if not 1 <= kind <= len(zones):
            raise ValueError("Unknown subregion zone type")
        zone = zones[kind - 1]
        if zone.u8(0x170) & 1:
            raise ValueError("Fixed-grid subregion sampling is unsupported")
        result.append(zone.f32(0x18c) * .25)
    return result


def height_sites(seed, routes: Diagram, paths, spacing, *, stats=None):
    """Yield the op 3 site lists in order. Input is the post-merge route geometry.

    spacing is the zone's route interval at +0x18c divided by four in the
    ordinary Poisson variant. A single stream is shared by all polygons.
    """
    rng = _Stream(pass_seed(seed, "generate_subregion_voronoi"))
    for i, step in enumerate(spacing):
        polygon = height_polygon(routes, i, paths)
        x, y = zip(*polygon)
        points = poisson_rectangle(rng, f32(step), (min(x), min(y), max(x), max(y)))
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
