"""Op 142. Satellite stamps orbit existing locations on ordinary maps."""
from collections import Counter
from dataclasses import dataclass

import numpy as np

from generation_clusters import variant
from generation_exploration import _border_distance2, _forbidden
from generation_locations import Location, Random, allowed_map, eligible, rotation
from generation_math import F, TAU, PI, box_corners, cos_approx, sin_approx, stamp_radius
from generation_spread import Shape, spacing


@dataclass
class _Candidate:
    group: int
    index: int
    record: object
    shape: Shape


def _bounds(shape, loc):
    # +F2FBA0. Prefer the circle about the AABB center when no larger.
    stamp = shape.stamp
    parts = [(F(c.f32(0)), F(c.f32(4)), F(c.f32(8))) for c in stamp.array(0, 20)]
    parts.extend((x, y, F(0)) for rect in stamp.array(16, 28) for x, y in box_corners(rect))
    dx, dy = [(min(p[k]-p[2] for p in parts)+max(p[k]+p[2] for p in parts))*F(.5)
              for k in (0, 1)]
    radius = max(np.sqrt((x-dx)*(x-dx)+(y-dy)*(y-dy)) + r for x, y, r in parts)
    if radius > shape.radius:
        return F(loc.x), F(loc.y), shape.radius
    # +F2FC47/+F2FD66 use yaw zero, while local data faces +Y.
    dx, dy = dy, -dx
    c, s = cos_approx(loc.angle), sin_approx(loc.angle)
    return F(loc.x) + (dx*c-dy*s), F(loc.y) + (dy*c+dx*s), radius


def _pool(config, fields, parent, groups, maps, filters):
    planet = config.planet(fields["planet_settings"])
    result = []
    for key in parent.array(0x100, 4):
        group = key.u32(0)
        for index, v in enumerate(groups[group]):
            if v.u8(0x1c8) != 1 or not allowed_map(maps, fields["race"], planet.u32(0x2d0), v):
                continue
            if not eligible(v, fields, filters, set()):
                continue
            if v.u8(0x1d5) & 1:
                continue
            stamp = config.stamps[v.u64(8)]
            radius = stamp_radius(stamp)
            shape = Shape(stamp, radius, radius, v.u16(0x160), F(v.f32(0x58)), F(v.f32(0x16c)), 1)
            result.append(_Candidate(group, index, v, shape))
    return result


def _position(rng, candidate, loc, radius):
    v = candidate.record
    low, high = F(v.f32(0x1cc)), F(v.f32(0x1d0))
    distance = F(rng.fraction())*(high-low) + (low+candidate.shape.radius)
    rng.draw()  # +F2CA20. Even one active subregion consumes a draw.
    direction = F(rng.fraction()) * TAU
    c, s = cos_approx(direction), sin_approx(direction)
    return F(loc.x)+c*radius+c*distance, F(loc.y)+s*radius+s*distance, direction


def _rotation(rng, candidate, direction):
    mode = candidate.record.u8(0x1d4)
    if mode in (0, 1):
        if candidate.shape.stamp.u32(0x28):
            raise ValueError("Unsupported entry-relative orientation")
        return float(direction-PI+(PI if mode == 1 else F(0)))
    if mode == 3:
        return float(F(rng.fraction()) * TAU)
    if mode == 4:
        return rotation(candidate.shape.stamp, rng)
    raise ValueError("Unsupported satellite rotation")


def satellites(config, fields, seed, locations, routes, areas):
    """Return new satellite locations and pass state. Use group IDs in place of native pointers."""
    settings, = config.records("generation_settings")
    params = config.parameters(fields)
    center = F(params["world"] * .5)
    radius = center * F(params["mission_fraction"])
    groups = {r.u32(0): r.array(8, 0x1e8) for r in config.records("satellite_groups")}
    maps = {r.u8(0): r.u16(2) for r in settings.array(0x180, 4)}
    filters = {r.u32(0): r for r in settings.array(0x170, 56)}
    rng = Random(seed, "add_satellite_locations")
    placed = [Shape.read(config, loc) for loc in locations]
    bounds = np.array([_bounds(shape, loc) for shape, loc in zip(placed, locations)], F)
    forbidden = _forbidden(config.region(fields), routes, areas, center, radius)
    limits = Counter()
    result = []
    for index, parent in enumerate(locations):
        rec = variant(config, parent)
        pool = _pool(config, fields, rec, groups, maps, filters)
        placed_here = 0
        minimum = {}
        for _ in range(256):
            if placed_here == rec.u8(0x110):
                break
            i = 0
            while i < len(pool):
                v = pool[i].record
                if v.u8(0x15c) and limits[v.u64(8)] >= v.u8(0x15c):
                    pool[i] = pool[-1]
                    pool.pop()
                else:
                    i += 1
            if not pool:
                break
            candidate = rng.weighted(pool, lambda c: c.record.f32(0x68))
            v = candidate.record
            shape = candidate.shape
            sid = v.u64(8)
            x, y, direction = _position(rng, candidate, parent, placed[index].radius)
            d = np.sqrt((x-center)**2 + (y-center)**2)
            if d + shape.radius > radius - shape.radius*F(settings.f32(0x2c)):
                continue
            if sid not in minimum:
                limits_by_shape = np.asarray([spacing(settings, shape, p) for p in placed], F)
                limits_by_shape[index] *= F(1) - F(v.f32(0x1d8))
                minimum[sid] = limits_by_shape
            distances = np.sqrt((x-bounds[:, 0])**2 + (y-bounds[:, 1])**2)
            if np.any(distances - (shape.radius + bounds[:, 2]) < minimum[sid]):
                continue
            if _border_distance2(x, y, forbidden) < shape.radius**2:
                continue
            angle = _rotation(rng, candidate, direction)
            loc = Location(candidate.group, 0, candidate.index, float(x), float(y), 0, 1, 2, sid, angle)
            result.append(loc)
            placed.append(shape)
            limits[sid] += 1
            placed_here += 1
            bounds = np.vstack((bounds, _bounds(shape, loc)))
            minimum.clear()
    return result, rng.state
