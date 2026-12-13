"""Op 167. Structured building lots, decoupled from road mesh rendering."""
from functools import lru_cache
import math

import numpy as np

from generation_city_heights import _midpoints, fan_height, lot_polygon
from generation_math import F, HALF_PI, cos_approx, direction_approx, sin_approx
from generation_routes import _Stream
from generation_stamps import Stamp, bounds


@lru_cache(maxsize=256)
def _spiral(w, h, outward):
    """+F99E25. Type 3 starts at the center, type 4 traces the perimeter first."""
    if not 1 <= w <= 64 or not 1 <= h <= 64:
        raise ValueError("Invalid city search grid")
    result = []
    if outward:
        x, y, step, direction = w//2, h//2, 1, 0
        while len(result) < w*h:
            dx, dy = ((1, 0), (0, 1), (-1, 0), (0, -1))[direction]
            for _ in range(step):
                if 0 <= x < w and 0 <= y < h:
                    result.append((x, y))
                x, y = x+dx, y+dy
            direction = (direction+1) % 4
            if direction in (0, 2):
                step += 1
    else:
        l, b, r, t = 0, 0, w-1, h-1
        while l <= r and b <= t:
            result.extend((i, b) for i in range(l, r+1))
            b += 1
            result.extend((r, j) for j in range(b, t+1))
            r -= 1
            if b <= t:
                result.extend((i, t) for i in range(r, l-1, -1))
                t -= 1
            if l <= r:
                result.extend((l, j) for j in range(t, b-1, -1))
                l += 1
    return np.asarray(result, F)/np.array([w, h], F)


def _sites(poly, size, group, outward):
    inset = min(size)*F(.5)
    lo, hi = poly.min(axis=0)+inset, poly.max(axis=0)-inset
    step, limit = F(group.f32(0x64)), group.u32(0x60)
    if step <= 0 or not 0 < limit <= 64:
        raise ValueError("Invalid city lot search spacing")
    nx, ny = np.minimum(np.ceil((hi-lo)/step).astype(int), limit)
    if nx <= 0 or ny <= 0:
        return np.empty((0, 2), F)
    t = _spiral(int(nx), int(ny), outward)
    return np.floor((lo*(F(1)-t) + hi*t)*F(100))/F(100)


def _angles(poly, xy, longest):
    """Use either the longest frontage or the nearest projected segment."""
    delta = np.roll(poly, -1, axis=0)-poly
    length = np.sum(delta*delta, axis=1)
    angles = np.array([direction_approx(x, y) if x or y else F(0) for x, y in delta], F)
    if longest:
        return np.full(len(xy), angles[length.argmax()], F)
    d = xy[:, None, :]-poly
    proj = np.divide(np.sum(d*delta, axis=2), length, where=length > 0,
                     out=np.zeros((len(xy), len(poly)), F))
    residual = xy[:, None, :] - (poly + np.clip(proj, 0, 1)[..., None]*delta)
    return angles[np.sum(residual*residual, axis=2).argmin(axis=1)]


def _box(xy, angle, size):
    """+F97BD0. Return the two local axes and the four lot corners."""
    c, s = cos_approx(angle), sin_approx(angle)
    axes = np.array(((c, s), (s, -c)), F)
    u, v = axes*(np.asarray(size, F)[:, None]*F(.5))
    return axes, np.array((xy+u+v, xy+u-v, xy-u-v, xy-u+v), F)


def _overlaps(axes, corners, obstacle):
    """+F98320. Touching edges are allowed. Compare both pairs of axes."""
    other, box = obstacle
    check = np.concatenate((axes, np.broadcast_to(other, axes.shape)), axis=1)

    def interval(vertices):
        dots = (vertices[..., 0, None]*check[:, None, :, 0] +
                vertices[..., 1, None]*check[:, None, :, 1])
        return dots.min(axis=1), dots.max(axis=1)
    lo, hi = interval(corners)
    left, right = interval(box)
    return ((left < hi) & (lo < right)).all(axis=1)


def _remove_collisions(keep, axes, corners, low, high, obstacle):
    box = obstacle[1]
    ids = np.flatnonzero(keep & ((high >= box.min(0)) & (low <= box.max(0))).all(axis=1))
    if len(ids):
        keep[ids] &= ~_overlaps(axes[ids], corners[ids], obstacle)


def _obstacles(config, stamps):
    for p in stamps:
        stamp = config.stamps[int(p["stamp_id"], 16)]
        x, y, yaw = F(p["x"]), F(p["y"]), F(p["yaw"])
        l, b, r, t = map(F, bounds(stamp, 0., 0., 0.))
        center = np.array((x, y), F)
        c, s = cos_approx(yaw), sin_approx(yaw)
        axes = np.array(((c, s), (-s, c)), F)
        mid = center + ((l+r)*F(.5)*axes[0]+(b+t)*F(.5)*axes[1])
        yield _box(mid, yaw, (r-l, t-b))
        for entry in stamp.array(0x20, 12):
            point = stamp.array(0x30, 32)[entry.u8(9)].array(8, 8)[entry.u8(10)]
            u, v = F(point.f32(0)), F(point.f32(4))
            # +F9C3B2 rotates the original point by yaw - pi/2, then
            # reserves an 8 metre square around the entrance.
            a, b = cos_approx(yaw-HALF_PI), sin_approx(yaw-HALF_PI)
            yield _box(center + np.array((u*a-v*b, v*a+u*b), F), yaw, (F(8), F(8)))


def _choices(config, group):
    entries = []
    total = F(0)
    for rec in group.array(0, 104):
        key = rec.u64(8)
        weight = F(rec.f32(0x54))
        if rec.f32(0x5c) or weight < 0:
            raise ValueError("Unsupported city lot spacing or weight")
        total += weight
        angles = tuple(F(r.f32(4)) for r in config.stamps[key].array(0x20, 12))
        entries.append((weight, rec, angles))
    if not entries:
        raise ValueError("No city lot templates")
    return entries, total


def _draw(rng, choices, total):
    ticket = rng.fraction()*total
    for weight, rec, rotations in choices:
        ticket -= weight
        if ticket <= 0:
            break
    else:
        _, rec, rotations = choices[0]
    index = rng.draw() % len(rotations) if len(rotations) > 1 else 0
    return rec, rotations[index] if rotations else F(0)


def _build(poly, area, zone, group, clearance, rng, config, occupied, center, radius):
    size = np.array((group.f32(16), group.f32(20)), F)
    if min(size) <= 0:
        raise ValueError("Invalid city lot dimensions")
    quota = math.floor(float(area*F(group.f32(28))/(size[0]*size[1])))
    # +F9C54E..+F9C55A passes +14 along (cos,sin) and +10 on
    # its perpendicular. Keep the original Y,X order for op 170.
    padded = size[::-1]+clearance
    xy = _sites(poly, padded, group, zone.u32(0x1a8) == 3)
    d = xy-center
    xy = xy[np.sqrt(np.sum(d*d, axis=1)) - radius < F(group.f32(84))]
    if not len(xy):
        return
    choices, total = _choices(config, group)
    # Every in-range site draws its template and entrance before testing
    # the polygon. Skip the geometry for sites too close to any side.
    delta = np.roll(poly, -1, axis=0)-poly
    normals = np.column_stack((delta[:, 1], -delta[:, 0]))
    lengths = np.sqrt(np.sum(normals*normals, axis=1))
    normals = np.divide(normals, lengths[:, None], out=np.zeros_like(normals), where=lengths[:, None] > 0)
    d = xy[:, None]-poly
    gaps = d[:, :, 0]*normals[:, 0] + d[:, :, 1]*normals[:, 1]
    possible = (gaps >= min(padded)*F(.5)-F(.01)).all(axis=1)
    # A group has at most 4096 trials. Keep each post-draw state to
    # restore the exact prefix if the placement quota stops it early.
    draws = [(*_draw(rng, choices, total), rng.state, rng.draws) for _ in xy]
    ids = np.flatnonzero(possible)
    if not len(ids):
        return
    xy = xy[ids]
    facing = _angles(poly, xy, zone.u32(0x1ac) == 1)
    extra = np.array([draws[i][1] for i in ids], F)
    yaw = np.floor((facing+extra)*F(100))/F(100)
    angles, inverse = np.unique(yaw, return_inverse=True)
    axes = np.array([_box(np.zeros(2, F), angle, padded)[0] for angle in angles])[inverse]
    u = axes[:, 0]*(padded[0]*F(.5))
    v = axes[:, 1]*(padded[1]*F(.5))
    corners = np.stack((xy+u+v, xy+u-v, xy-u-v, xy-u+v), axis=1)
    keep = np.ones(len(xy), bool)
    for point, normal in zip(poly, normals, strict=True):
        relative = corners-point
        keep &= (relative[..., 0]*normal[0] + relative[..., 1]*normal[1] >= 0).all(axis=1)
    low, high = corners.min(axis=1), corners.max(axis=1)
    for obstacle in occupied:
        if not keep.any():
            return
        _remove_collisions(keep, axes, corners, low, high, obstacle)
    while keep.any():
        i = int(keep.argmax())
        body = axes[i], corners[i]
        occupied.append(body)
        rec, _, state, draw_count = draws[ids[i]]
        key = rec.u64(8)
        x, y = map(float, xy[i])
        yield Stamp(key, x, y, float(yaw[i]), bounds(config.stamps[key], x, y, yaw[i])), rec, size
        # +F99F20 checks the quota after accepting a placement.
        quota -= 1
        if quota <= 0:
            rng.state, rng.draws = state, draw_count
            break
        keep[i] = False
        _remove_collisions(keep, axes, corners, low, high, body)


def city_lots(config, fields, row, routes, heights, quarter):
    """Return provisional block poses and the MMIX state, before factory wall placement."""
    params = row["parameters"]
    center = F(params["world"])*F(.5)
    radius = center*F(params["boundary_fraction"])
    zones = config.records("zone_data")
    rng = _Stream(row["seed"], "generate_city_roads")
    factory = config.region(fields).u8(0x678) == 2
    initial = list(_obstacles(config, row["location_stamps"] + row["road_stamps"]))
    low = np.array([box[1].min(0) for box in initial], F).reshape(-1, 2)
    high = np.array([box[1].max(0) for box in initial], F).reshape(-1, 2)
    result = []
    for cell, kind in enumerate(row["final_cell_types"]):
        zone = zones[kind-1]
        if not zone.u8(0x170) & 2:
            continue
        if zone.u32(0x1a8) not in (3, 4):
            raise ValueError("Unsupported urban block search pattern")
        margin, _, clearance = heights.parameters[cell]*F(2)
        poly, area = lot_polygon(routes, cell, row["road_widths"], margin)
        if len(poly) < 3 or not area:
            continue
        near = ((low <= poly.max(0)) & (high >= poly.min(0))).all(axis=1)
        occupied = [initial[i] for i in np.flatnonzero(near)]
        for group in zone.array(16, 112):
            if group.u16(36) & 0x402:
                continue
            mask = group.u16(88)
            lower, upper = mask >> 1 & 15, mask >> 5 & 15
            if ((lower != 15 and fields["difficulty"] < lower)
                    or (upper != 15 and fields["difficulty"] > upper)):
                continue
            for placed, rec, size in _build(poly, area, zone, group, clearance, rng, config,
                                            occupied, center, radius):
                item = placed.record(params["world"])
                if factory:
                    z = _midpoints(quarter, [(placed.x, placed.y)], 1)[0]
                else:
                    z = fan_height(heights.regions[cell], (placed.x, placed.y))
                item.update(city_size=size.tolist(), city_cell=cell, city_height=float(z),
                            city_weight=rec.f32(0x58) if rec.u8(0x60) & 1 else 0.)
                result.append(item)
    return result, rng.state
