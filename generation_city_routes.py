"""Roads in structured urban and factory diagrams, before road assets and walls."""
import math
from dataclasses import replace

import numpy as np

from generation_footprints import _Rectangle, _rect_contact
from generation_math import F, HALF_PI, _center, box_corners
from generation_stamps import bounds
from generation_voronoi_regions import _stamp_overlaps


def _intersects(a, b, p, q):
    """+1741D70. Include the endpoints, exclude collinear pairs."""
    dx, dy = b - a
    ux, uy = q - p
    det = dx*uy - dy*ux
    if not det:
        return False
    x, y = a - p
    return 0 <= (y*dx - x*dy)/det <= 1 and 0 <= (y*ux - x*uy)/det <= 1


def _outline(stamp, loc):
    """+FB2BA0. Rotate the local zero-yaw bounds, preserving addition order."""
    l, b, r, t = map(F, bounds(stamp, 0., 0., 0.))
    angle = F(loc.angle) + HALF_PI
    c, s = F(math.cos(angle)), F(math.sin(angle))
    x, y = F(loc.x), F(loc.y)
    return np.array([((x + v*c) + u*s, (y + v*s) - u*c)
                     for u, v in ((l, b), (r, b), (r, t), (l, t))], F)


def _outline_contacts(outline, a, b):
    """+FB2D60. Test three parallel lines, even after the capsule missed."""
    d = b - a
    length = np.sqrt(np.sum(d*d, axis=1))
    normal = np.column_stack((d[:, 1], -d[:, 0]))
    normal = np.divide(normal, length[:, None], out=np.zeros_like(d), where=length[:, None] >= F(.0001))
    near = ((np.maximum(a, b) + 1 >= outline.min(axis=0)) &
            (np.minimum(a, b) - 1 <= outline.max(axis=0))).all(axis=1)
    hit = np.zeros(len(a), bool)
    for i in np.flatnonzero(near):
        for step in (-normal[i], F(0), normal[i]):
            x, y = a[i] + step, b[i] + step
            if any(_intersects(x, y, outline[j-1], outline[j]) for j in range(4)):
                hit[i] = True
                break
    return hit


def _vertex_contacts(stamp, loc, vertices):
    """+FB30DC, +FCCA50. Five-metre circle with a half-size broad phase."""
    x, y, angle = map(F, (loc.x, loc.y, loc.angle))
    l, b, r, t = map(F, bounds(stamp, x, y, angle))
    hit = np.zeros(len(vertices), bool)
    center = np.array((l+r, b+t), F)*F(.5)
    extent = np.array((r-l, t-b), F)*F(.5) + F(2.5)
    near = np.flatnonzero((abs(vertices-center) <= extent).all(axis=1))
    for row in stamp.array(0, 20):
        point = _center(row, x, y, angle-HALF_PI)
        dist = np.sqrt(np.sum((vertices[near]-point)**2, axis=1))
        hit[near] |= F(row.f32(8)) + F(5) - dist >= F(.1)
    for row in stamp.array(16, 28):
        rect = _Rectangle(box_corners(row, yaw=0), x, y, angle)
        for i in near:
            hit[i] |= _rect_contact((*vertices[i], F(5)), rect)[0] >= F(.1)
    return hit


def modify_city_routes(config, fields, routes, areas, locations, flags, widths):
    """Op 173. Consume placed mission locations only, before generating street lots."""
    if config.parameters(fields)["map_type"] != 2:
        raise ValueError("Expected a structured map")
    if len(flags) != len(routes.edges) or len(widths) != len(routes.edges):
        raise ValueError("Expected one flag and width for each route")
    a, b = np.array([e.points for e in routes.edges], F).transpose(1, 0, 2)
    vertices = np.asarray(routes.vertices, F)
    removed = np.zeros(len(a), bool)
    blocked = np.zeros(len(vertices), bool)
    radii = np.asarray(widths, F)*F(.5)
    for loc in locations:
        if not loc.stamp_id:
            continue
        stamp = config.stamps[loc.stamp_id]
        if not loc.flags & 2:
            loc = replace(loc, angle=0.)
        # The original pass uses half the current route width, with
        # an additional outline test independent of width (+FB2AB0).
        for radius in np.unique(radii):
            ids = np.flatnonzero((radii == radius) & ~removed)
            removed[ids] |= _stamp_overlaps(stamp, loc, a[ids], b[ids], radius)
        removed |= _outline_contacts(_outline(stamp, loc), a, b)
        blocked |= _vertex_contacts(stamp, loc, vertices)
    flags = [f & ~0x100 if hit else f for f, hit in zip(flags, removed, strict=True)]
    widths = np.where(removed, F(0), np.asarray(widths, F))
    if config.region(fields).u8(0x678) == 2:
        zones = config.records("zone_data")
        empty = [zones[z-1].f32(0x19c) == 0 for z in areas["cells"]]
        for i, edge in enumerate(routes.edges):
            if all(c >= 0 and empty[c] for c in edge.cells):
                widths[i] = 0
    return dict(flags=flags, widths=widths.tolist(), vertex_flags=np.where(blocked, 4, 6).tolist())
