"""Op 139. Place stamps in radius order using per-cluster Poisson candidates."""
from dataclasses import dataclass, replace
import math

import numpy as np

from generation_clusters import variant
from generation_grid import grid_bounds
from generation_locations import Random, rotation, subregions
from generation_math import F, TAU, box_corners, stamp_distance, stamp_radius
from generation_routes import poisson_rectangle


class _Sampler:
    """The active point list uses the high u32 of the stream."""

    def __init__(self, rng):
        self.rng = rng

    def draw(self):
        return self.rng.draw() >> 32

    def fraction(self):
        return F(self.rng.fraction())


def sites(params, rng):
    lo, hi, _ = grid_bounds(params["world"], params["fraction"])
    half = F(params["world"] * .5)
    cutoff = half * F(params["mission_fraction"])
    # +F7C697, fixed spacing of 16m, distinct from the route graph spacing.
    pts = np.asarray(poisson_rectangle(_Sampler(rng), F(16), (lo, lo, hi, hi),
                                       grid_limit=256), dtype=np.float32)
    return pts[np.sum((pts - half)**2, axis=1) < cutoff*cutoff]


def ordered(items, key):
    """+C04470 partitions at the middle element. Equal radii can swap."""
    items = list(items)
    if len(items) <= 1:
        return items
    pivot = key(items[len(items)//2])
    i, j = -1, len(items)
    while True:
        j -= 1
        while pivot < key(items[j]):
            j -= 1
        i += 1
        while key(items[i]) < pivot:
            i += 1
        if i >= j:
            return ordered(items[:i], key) + items[i:j+1] + ordered(items[j+1:], key)
        items[i], items[j] = items[j], items[i]


def outer_radius(stamp):
    """+F2FBA0. Radius around the AABB center, capped by the origin radius."""
    parts = [(F(c.f32(0)), F(c.f32(4)), F(c.f32(8))) for c in stamp.array(0, 20)]
    parts.extend((x, y, F(0)) for rect in stamp.array(16, 28) for x, y in box_corners(rect))
    if not parts:
        return F(0)
    cx, cy = [(min(p[k]-p[2] for p in parts)+max(p[k]+p[2] for p in parts))*F(.5)
              for k in (0, 1)]
    return min(stamp_radius(stamp), max(np.sqrt((x-cx)*(x-cx)+(y-cy)*(y-cy)) + r
                                        for x, y, r in parts))


@dataclass
class Shape:
    stamp: object
    radius: F
    extent: F
    flags: int
    weight: F
    margin: F
    subregion: int

    @classmethod
    def read(cls, config, loc):
        rec = variant(config, loc)
        stamp = config.stamps[loc.stamp_id]
        return cls(stamp, stamp_radius(stamp), outer_radius(stamp), rec.u16(0x160),
                   F(rec.f32(0x58)), F(rec.f32(0x16c)), subregions(rec)[-1])

    def order(self):
        return (-int(bool(self.flags & 0x100)), -self.subregion, -self.radius)


def spacing(settings, a, b):
    base, factor = F(settings.f32(0x1c)), F(settings.f32(0x20))
    if a.flags & b.flags & 0x400:
        t = max(a.weight, b.weight)
        base = t*base + (F(1)-t)*F(settings.f32(0x24))
        factor = t*factor + (F(1)-t)*F(settings.f32(0x28))
    ra, rb = factor*a.radius, factor*b.radius
    return F(.5)*max(ra, rb) + F(.25)*(ra+rb) + base


def collides(settings, a, x, y, yaw, others):
    for b, loc in reversed(others):
        limit = spacing(settings, a, b)
        if (x-loc.x)**2 + (y-loc.y)**2 > (a.radius+b.radius+limit+1)**2:
            continue
        dist = stamp_distance(a.stamp, x, y, yaw, b.stamp, loc.x, loc.y, loc.angle)
        if dist < limit:
            return True
    return False


def _unit(dx, dy):
    d = np.sqrt(dx*dx + dy*dy)
    return (dx/d, dy/d) if d >= F(.0001) else (F(0), F(0))


def _rotate(u, v, angle):
    # The edge placement branch uses the double precision CRT, rounded before
    # multiplication. It does not use the approximations for stamp geometry.
    c, s = F(math.cos(float(angle))), F(math.sin(float(angle)))
    return u*c - v*s, u*s + v*c


def _edge(center, radius, previous, rng):
    if previous is None:
        u, v = _rotate(F(1), F(0), F(rng.fraction()) * TAU)
    else:
        t = F(rng.fraction())
        arc = ((F(1)-t)*F(60) + t*F(140))*F(math.pi/180)*F(.5)
        t = F(rng.fraction())
        angle = arc*t - arc*(F(1)-t)
        u, v = _rotate(*_unit(center-previous[0], center-previous[1]), angle)
    return center + u*radius, center + v*radius


def clamp(settings, shape, xy, center, radius):
    x, y = xy
    u, v = x-center, y-center
    d = np.sqrt(u*u + v*v)
    if shape.margin == np.finfo(np.float32).max:
        max_dist = radius - (shape.extent*F(settings.f32(0x2c)) + F(settings.f32(0x30)))
        delta = min(F(0), max_dist - (d + shape.extent))
    else:
        delta = max(F(0), shape.margin + radius - (d - shape.extent))
    u, v = _unit(u, v)
    return x + delta*u, y + delta*v


def spread(config, fields, seed, locations, groups):
    """spread_locations_1. Input locations and clusters are left untouched."""
    return _spread(config, fields, seed, locations, groups, None)


def _spread(config, fields, seed, locations, groups, secondary):
    settings, = config.records("generation_settings")
    params = config.parameters(fields)
    rng = Random(seed, "spread_locations_1" if secondary is None else "spread_locations_2")
    grid = sites(params, rng)
    center = F(params["world"]*.5)
    radius = center * F(params["mission_fraction"])
    shapes = [Shape.read(config, loc) for loc in locations]
    anchors = {j: (F(g.x), F(g.y)) for g in groups for j in g.members}
    previous = None
    placed = []
    result = list(locations)
    for j in ordered(range(len(locations)), lambda i: shapes[i].order()):
        shape = shapes[j]
        if locations[j].flags & 2:
            placed.append((shape, locations[j]))
            continue
        if j not in anchors:
            raise ValueError("Missing anchor for unfrozen location")
        anchor = anchors[j]
        distances = np.sum((grid - anchor)**2, axis=1)
        indices = np.argsort(distances)
        for attempt in range(len(indices)):
            if shape.flags & 2:
                xy = _edge(center, radius, previous, rng)
            else:
                xy = anchor if attempt == 0 else grid[indices[attempt-1]]
            x, y = clamp(settings, shape, xy, center, radius)
            yaw = rotation(shape.stamp, rng)
            if not collides(settings, shape, x, y, yaw, placed):
                if shape.flags & 2:
                    previous = x, y
                result[j] = replace(locations[j], x=float(x), y=float(y), angle=yaw)
                placed.append((shape, result[j]))
                break
        else:
            raise ValueError(f"Could not spread location {j}")
    if secondary is not None:
        _queue(config, secondary, result, groups, rng, grid, settings, center, radius)
    return result, rng.state


def _queue(config, secondary, result, groups, rng, grid, settings, center, radius):
    from generation_exploration import _border_distance2

    queue, forbidden = secondary
    placed = [(Shape.read(config, loc), loc) for loc in result]
    sums = [F(g.radius) for g in groups]
    for loc in queue:
        shape = Shape.read(config, loc)
        eligible = [j for j, g in enumerate(groups) if g.subregion == loc.subregion]
        parent = min(eligible, key=lambda j: sums[j])
        anchor = F(groups[parent].x), F(groups[parent].y)
        indices = np.argsort(np.sum((grid-anchor)**2, axis=1))
        for attempt in range(len(indices)):
            xy = anchor if attempt == 0 else grid[indices[attempt-1]]
            x, y = clamp(settings, shape, xy, center, radius)
            yaw = rotation(shape.stamp, rng)
            if collides(settings, shape, x, y, yaw, placed):
                continue
            if _border_distance2(x, y, forbidden) < shape.radius*shape.radius:
                continue
            added = replace(loc, x=float(x), y=float(y), angle=yaw)
            result.append(added)
            placed.append((shape, added))
            sums[parent] += shape.radius
            break


def spread_secondary(config, fields, seed, locations, groups, routes, areas):
    """Reposition movable edge locations and attempt each queued outpost once."""
    from generation_exploration import _forbidden
    from generation_outposts import secondary_outposts

    params = config.parameters(fields)
    center = F(params["world"]*.5)
    blocked = _forbidden(config.region(fields), routes, areas, center,
                         center * F(params["mission_fraction"]))
    queue = secondary_outposts(config, fields, seed)
    return _spread(config, fields, seed, locations, groups, (queue, blocked))


def freeze_and_link(config, locations):
    """Ops 152/123. Edge targets remain movable, each linked location gains bit 7."""
    return [replace(loc, flags=loc.flags | 0x80 | (0 if variant(config, loc).u16(0x160) & 2 else 2))
            for loc in locations]
