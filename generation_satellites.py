"""Op 142. Orbital, entry-based and structured roadside satellite stamps."""
from collections import Counter
from dataclasses import dataclass

import numpy as np

from generation_clusters import variant
from generation_exploration import _border_distance2, _forbidden
from generation_locations import Location, LocationFilter, Random, rotation, subregions
from generation_math import (F, TAU, PI, HALF_PI, _center, box_corners, cos_approx, direction_approx,
                             sin_approx, stamp_radius)
from generation_spread import Shape, placement_zone, placement_zones, spacing, zone_conflict


@dataclass
class _Candidate:
    group: int
    index: int
    record: object
    shape: Shape


@dataclass(kw_only=True)
class _Satellite(Location):
    # Original location index, before the terrain pass filters out placeholders
    # and locations without flattening. Multiple parents may share a group.
    parent_index: int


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


def _pool(config, parent, groups, allowed, zones):
    result = []
    for key in parent.array(0x100, 4):
        group = key.u32(0)
        for index, v in enumerate(groups[group]):
            if v.u8(0x1c8) != 1 or not allowed(v):
                continue
            stamp = config.stamps[v.u64(8)]
            radius = stamp_radius(stamp)
            flag, = subregions(v)
            shape = Shape(stamp, radius, radius, v.u16(0x160), F(v.f32(0x58)), F(v.f32(0x16c)), flag,
                          placement_zone(v, zones), F(v.f32(0x148)))
            result.append(_Candidate(group, index, v, shape))
    return result


def _entry_point(stamp, entry):
    spline = stamp.array(0x30, 32)[entry.u8(9)]
    return spline.array(8, 8)[entry.u8(10)]


def _position(rng, candidate, loc, parent, entries, *, roadside=False):
    v = candidate.record
    low, high = F(v.f32(0x1cc)), F(v.f32(0x1d0))
    distance = F(rng.fraction())*(high-low) + (low+candidate.shape.radius)
    rng.draw()  # +F2CA20. Even one active subregion consumes a draw.
    if not roadside and v.u8(0x1d5) & 1:
        # +F87A29 and +F29BD0. Use the parent's entry spline and heading
        # as an anchor. Rejected placements leave that entry available.
        slot = rng.index(len(entries))
        entry = entries[slot]
        angle = F(loc.angle) - HALF_PI
        x, y = _center(_entry_point(parent.stamp, entry), loc.x, loc.y, angle)
        direction = F(entry.f32(4)) + angle
    else:
        slot = None
        direction = F(rng.fraction()) * TAU
    c, s = cos_approx(direction), sin_approx(direction)
    if roadside:
        x, y = F(loc.x), F(loc.y)
    elif slot is None:
        x, y = F(loc.x)+c*parent.radius, F(loc.y)+s*parent.radius
    return x+c*distance, y+s*distance, direction, slot


def _rotation(rng, candidate, direction, parent, *, roadside=False):
    mode = candidate.record.u8(0x1d4)
    if mode in (0, 1):
        angle = direction - PI
        stamp = candidate.shape.stamp
        for entry in stamp.array(0x20, 12):
            if entry.u8(8) == 1:
                # +F88502. Face the first compatible entry toward the parent.
                p = _entry_point(stamp, entry)
                x, y = F(p.f32(0)), F(p.f32(4))
                length = np.sqrt(x*x+y*y)
                if length < F(.0001):
                    raise ValueError("Satellite entry at the stamp origin")
                heading = direction_approx(x/length, y/length)
                angle = F(float(angle) - (float(heading) - float(HALF_PI)))
                break
        return float(angle+(PI if mode == 1 else F(0)))
    if mode == 2:
        return parent.angle
    if mode == 3:
        return float(F(rng.fraction()) * TAU)
    if mode == 4:
        return rotation(candidate.shape.stamp, rng)
    if mode == 5:
        # +F886AF. Only the roadside fit replaces the initial zero heading.
        return float(direction) if roadside else 0.
    raise ValueError("Unsupported satellite rotation")


def satellites(config, fields, seed, locations, routes, areas):
    """Return new satellite locations and pass state. Use group IDs in place of native pointers."""
    settings, = config.records("generation_settings")
    params = config.parameters(fields)
    center = F(params["world"] * .5)
    radius = center * F(params["mission_fraction"])
    groups = {r.u32(0): r.array(8, 0x1e8) for r in config.records("satellite_groups")}
    allowed = LocationFilter(config, fields)
    zones = placement_zones(config, fields)
    rng = Random(seed, "add_satellite_locations")
    placed = [Shape.read(config, loc, zones) for loc in locations]
    bounds = np.array([_bounds(shape, loc) for shape, loc in zip(placed, locations)], F)
    forbidden = _forbidden(config.region(fields), routes, areas, center, radius)
    limits = Counter()
    result = []
    lots = None
    roadside_indices = set()
    for index, parent in enumerate(locations):
        rec = variant(config, parent)
        pool = _pool(config, rec, groups, allowed, zones)
        entries = list(placed[index].stamp.array(0x20, 12))
        placed_here = 0
        minimum = {}
        for _ in range(256):
            if placed_here == rec.u8(0x110):
                break
            i = 0
            while i < len(pool):
                v = pool[i].record
                if ((v.u8(0x15c) and limits[pool[i].group, pool[i].index] >= v.u8(0x15c))
                        or (v.u8(0x1d5) & 1 and not entries)):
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
            roadside = params["map_type"] == 2 and bool(v.u8(0x1d5) & 2)
            x, y, direction, slot = _position(rng, candidate, parent, placed[index], entries, roadside=roadside)
            if roadside:
                from generation_city_placement import RoadsideLots
                if lots is None:
                    lots = RoadsideLots(routes, locations, center, radius)
                choice = lots.find((x, y), sid, shape.stamp)
                if choice is None:
                    continue
                cell, (x, y, direction) = choice
            d = np.sqrt((x-center)**2 + (y-center)**2)
            if d + shape.radius > radius - shape.radius*F(settings.f32(0x2c)):
                continue
            if sid not in minimum:
                limits_by_shape = np.asarray([spacing(settings, shape, p) for p in placed], F)
                limits_by_shape[index] *= F(1) - F(v.f32(0x1d8))
                minimum[sid] = limits_by_shape
            distances = np.sqrt((x-bounds[:, 0])**2 + (y-bounds[:, 1])**2)
            clearance = distances - (shape.radius + bounds[:, 2])
            if roadside and roadside_indices:
                # +F87D00. Occupied roadside lots are already excluded.
                clearance[list(roadside_indices)] = np.inf
            if np.any(clearance < minimum[sid]):
                continue
            if any(zone_conflict(shape, other, px-x, py-y, gap)
                   for other, (px, py, _), gap in zip(placed, bounds, clearance)):
                continue
            if _border_distance2(x, y, forbidden) < shape.radius**2:
                continue
            angle = _rotation(rng, candidate, direction, parent, roadside=roadside)
            if roadside:
                from generation_subregion_stamps import _Shape, _contact
                lots.used.add(cell)
                anchor = _Shape(parent.stamp_id, placed[index].stamp).body(F(parent.x), F(parent.y), parent.angle, 1)
                child = _Shape(sid, shape.stamp).body(x, y, angle, 1)
                if _contact(anchor, child)[0] > np.finfo(F).eps:
                    continue
                roadside_indices.add(len(placed))
            loc = _Satellite(candidate.group, 0, candidate.index, float(x), float(y), 0,
                             shape.subregion, 0x102 if roadside else 2, sid, angle,
                             parent_index=index)
            result.append(loc)
            placed.append(shape)
            limits[candidate.group, candidate.index] += 1
            if slot is not None:
                entries[slot] = entries[-1]
                entries.pop()
            placed_here += 1
            bounds = np.vstack((bounds, _bounds(shape, loc)))
            minimum.clear()
    return result, rng.state
