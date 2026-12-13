"""Ordinary two-endpoint convoy routing and retry criterion (build 25480438)."""
from dataclasses import replace

import numpy as np

from generation_clusters import variant
from generation_math import F, stamp_radius
from generation_voronoi_priority import select_endpoint
from generation_voronoi_regions import route_path


def _d2(xy, other):
    dx = xy[..., 0] - other[..., 0]
    dy = xy[..., 1] - other[..., 1]
    return dx*dx + dy*dy


def _intersections(a, b, centers, radii):
    """+F25740 tests segment roots, excluding segments wholly inside a circle."""
    dx, dy = (b - a)[:, None, :].transpose(2, 0, 1)
    sx, sy = (a[:, None, :] - centers).transpose(2, 0, 1)
    length2 = dx*dx + dy*dy
    dot = F(2) * (sx*dx + sy*dy)
    disc = dot*dot - F(4)*length2*(sx*sx + sy*sy - radii*radii)
    root = np.sqrt(np.maximum(disc, F(0)))
    u = F(1) / np.where(length2 > 0, F(2)*length2, F(1))
    t, v = (root-dot)*u, (-dot-root)*u
    return np.any((length2 > 0) & (disc >= 0) &
                  (((t >= 0) & (t <= 1)) | ((v >= 0) & (v <= 1))), axis=1)


def _costs(routes, flags, world, circles, locations):
    """+FC5EF0 mode 0x1470. The distance from the map center is directional."""
    a, b = np.asarray([e.points for e in routes.edges], F).transpose(1, 0, 2)
    inside = np.zeros(len(a), bool)
    for x, y, radius in circles:
        c = np.array((x, y), F)
        r2 = F(radius) * F(radius)
        inside |= (_d2(a, c) <= r2) & (_d2(b, c) <= r2)
    inside &= ((a >= 32) & (b >= 32) & (a <= world-32) & (b <= world-32)).all(axis=1)
    centers = np.asarray([(t.x, t.y) for t, _ in locations], F)
    radii = np.asarray([r for _, r in locations], F)
    inside &= ~_intersections(a, b, centers, radii)
    # Segment clipping uses the pre-weld endpoints. Costs use the welded
    # vertex coordinates, including both ends of the midpoint calculation.
    a, b = np.asarray(routes.vertices, F)[[e.vertices for e in routes.edges]].transpose(1, 0, 2)
    edges = np.asarray(flags)
    base = np.sqrt(_d2(a, b))
    base[((edges & 3) != 0) & ((edges & 32) == 0)] *= F(5)
    active = np.array([bool(t.flags & 1) for t, _ in locations])
    mid = (a + b) * F(.5)
    near = np.sqrt(_d2(mid[:, None, :], centers[active]).min(axis=1))
    penalty = near*near
    xy = np.asarray(routes.vertices, F)
    center = np.full(2, world*.5, F)
    bias = F(1) + F(.1)*np.sqrt(_d2(xy, center))

    def cost(edge, start, end):
        return (base[edge]*bias[start])*penalty[edge]

    return set(np.flatnonzero(inside)), cost


def convoy(config, world, grid, owners, routes, flags, locations):
    """Op 135. Return the pair, path and retry decision without consuming RNG."""
    candidates, footprint = [], []
    half = F(world * .5)
    circles = [(half, half, half)]
    for loc in locations:
        if not loc.stamp_id:
            continue
        shape = config.stamps[loc.stamp_id]
        radius = stamp_radius(shape)
        footprint.append((loc, radius))
        if loc.flags & 1:
            template = variant(config, loc)
            if template.u16(0x160) & 2:
                candidates.append(loc if loc.flags & 2 else replace(loc, angle=0.))
                circles.append((loc.x, loc.y, (radius + F(template.f32(0x16c))) * F(1.33)))
    if len(candidates) < 2:
        return dict(retry=False, vertices=[], path=[])
    if len(candidates) > 2:
        raise ValueError("Multiple convoy destinations require a second routing pass")
    ends = []
    for i, source in enumerate(candidates):
        exit_point = select_endpoint(config, grid, routes, owners, flags, source, candidates[1-i], world)
        ends.append(exit_point[1] if exit_point else None)
    path = []
    if None not in ends and ends[0] != ends[1]:
        allowed, cost = _costs(routes, flags, world, circles, footprint)
        path = route_path(routes, *ends, allowed=allowed, cost_fn=cost)[::-1]
    return dict(retry=not path, vertices=ends, path=path)
