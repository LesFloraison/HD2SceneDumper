"""Op 63. Fit location stamps to the first intermediate height field."""
from dataclasses import dataclass
import math
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

import numpy as np

from generation_clusters import variant
from generation_math import F, HALF_PI, TAU, _center, box_corners, cos_approx, sin_approx, stamp_radius


def _samples(quarter, points):
    """CPU height sampler. Bilinear over [0,width-1] with Y inverted."""
    uv = np.asarray(points, F).reshape(-1, 2) / F(2048)
    if not np.all((uv >= 0) & (uv <= 1)):
        raise ValueError("Out of bounds stamp sample")
    h, w = quarter.shape
    x, y = uv[:, 0]*F(w-1), (F(1)-uv[:, 1])*F(h-1)
    i, j = x.astype(np.int32), y.astype(np.int32)
    u, v = x-i.astype(F), y-j.astype(F)
    k = np.minimum(i+1, w-1)

    def line(row):
        return quarter[row, i]*(F(1)-u) + quarter[row, k]*u

    return line(j)*(F(1)-v) + line(np.minimum(j+1, h-1))*v


def _ring(radius, count):
    a = np.arange(count, dtype=F)/F(count)*TAU
    return np.array([(cos_approx(t), sin_approx(t)) for t in a], F)*radius


def _range(quarter, xy, radius):
    # +F4AE30. The separation radius/count is below four, hence LOD zero.
    offsets = _ring(radius, int(F(4)+radius*F(.25)))
    points = np.asarray(xy, F).reshape(-1, 1, 2) + offsets
    h = _samples(quarter, points).reshape(-1, len(offsets))
    return h.min(1), h.max(1)


def perimeter(stamp, p):
    """Unit-spaced rim samples, omitting points inside another primitive."""
    x, y, yaw = map(F, (p["x"], p["y"], p["yaw"]))
    circles = stamp.array(0, 20)
    rects = stamp.array(16, 28)
    samples, tags = [], []
    for i, c in enumerate(circles):
        radius = F(c.f32(8))
        count = max(1, int(radius*TAU + F(.5)))
        points = _ring(radius, count) + _center(c, x, y, yaw-HALF_PI)
        samples.extend(points)
        tags.extend([i]*count)
    for i, b in enumerate(rects):
        corners = box_corners(b, x, y, yaw)
        for a, d in zip(corners, corners[1:]+corners[:1], strict=True):
            delta = np.subtract(a, d)
            count = max(1, int(np.sqrt(np.dot(delta, delta)) + F(.5)))
            t = np.arange(count, dtype=F)[:, None]/F(count)
            samples.extend((F(1)-t)*a + t*d)
            tags.extend([~i]*count)
    xy = np.asarray(samples, F).reshape(-1, 2)
    tags = np.asarray(tags)
    take = np.ones(len(xy), bool)
    for i, c in enumerate(circles):
        d = xy-_center(c, x, y, yaw-HALF_PI)
        take &= (tags == i) | ((d*d).sum(1) >= F(c.f32(8))**2)
    for i, b in enumerate(rects):
        # +F4B40A rotates the query by the negative local box angle.
        u, v = _center(b, x, y, yaw-HALF_PI)
        s, c = F(math.sin(-b.f32(16))), F(math.cos(-b.f32(16)))
        dx, dy = (xy-(u, v)).T
        a, d = dx*c-dy*s+u, dy*c+dx*s+v
        w, h = F(b.f32(8)), F(b.f32(12))
        take &= (tags == ~i) | (a < u-w) | (a >= u+w) | (d < v-h) | (d >= v+h)
    return xy[take]


def fit(quarter, stamp, p):
    """+F4B590. Blend means of the local low and high probes in visit order."""
    xy = perimeter(stamp, p)
    if not len(xy):
        return _samples(quarter, [(p["x"], p["y"])])[0]
    lo, hi = _range(quarter, xy, F(.5))
    return (F(.625)*(np.cumsum(lo)[-1]/F(len(lo))) +
            F(.375)*(np.cumsum(hi)[-1]/F(len(hi))))


def _smooth(t):
    t = F(1) - np.clip(t, F(0), F(1))
    return (F(3)-(t+t))*(t*t)


@dataclass
class _Location:
    stamp: object
    pose: dict
    record: object
    radius: F
    height: F
    parent: int | None = None
    weight: F = F(0)
    distance: F = F(0)


def _locations(config, row, quarter):
    satellite_groups = {g.u32(0): g.array(8, 0x1e8) for g in config.records("satellite_groups")}
    locs = (r for r in row["locations"] if int(r["stamp_id"], 16))
    result = []
    for loc, p in zip(locs, row["location_stamps"], strict=True):
        if loc["stamp_id"] != p["stamp_id"]:
            raise ValueError("Mismatched location and stamp lists")
        stamp = config.stamps[int(p["stamp_id"], 16)]
        satellite = loc["group"] in satellite_groups
        rec = (satellite_groups[loc["group"]][loc["variant"]] if satellite else
               variant(config, SimpleNamespace(**loc)))
        if not rec.u16(0x160) & 0x400:
            continue
        r = _Location(stamp, p, rec, stamp_radius(stamp), fit(quarter, stamp, p))
        if satellite and rec.f32(0x1d8):
            parents = [j for j, item in enumerate(result)
                       if any(t.u32(0) == loc["group"] for t in item.record.array(0x100, 4))]
            if len(parents) != 1:
                raise ValueError("A height-linked satellite requires one unambiguous parent")
            r.parent, = parents
            parent = result[r.parent]
            dx, dy = (F(p[k])-F(parent.pose[k]) for k in ("x", "y"))
            r.distance = np.sqrt(dx*dx + dy*dy)
            low, high = F(rec.f32(0x1dc)), F(rec.f32(0x1e0))
            t = (r.distance-parent.radius-r.radius-low)/(high-low)
            r.weight = _smooth(t)*F(rec.f32(0x1d8))
        result.append(r)
    return result


def _margin(r, settings):
    return F(math.log(float(F(1)+r))*settings.f32(0x3c))


def _adjust(items, zone, settings, quarter):
    """+F4D340. Couple satellite heights and adapt each skirt to local relief."""
    for i, r in enumerate(items):
        total = F(1)
        for child in items:
            if child.parent == i:
                total += child.weight
                r.height += child.weight*child.height
        r.height /= total
        current = zone[i]
        if current.f32(0x204) != np.finfo(F).max:
            r.height = F(current.f32(0x204))
        r.height += F(current.f32(0x158))
        if r.parent is not None:
            a = items[r.parent]
            distance = (r.distance-a.radius)/((_margin(a.radius, settings)+a.radius)-a.radius)
            w = _smooth(distance)
            h = r.height*(F(1)-w) + a.height*w
            r.height = h*(F(1)-r.weight) + a.height*r.weight
        r.height = max(r.height, F(current.f32(0xe4))+F(settings.f32(0x4c)))
        low, high = _range(quarter, [(r.pose["x"], r.pose["y"])], r.radius)
        scale = min(F(1), np.log(F(1)+r.radius*F(settings.f32(0x54))))
        diff = max(high[0], r.height)-low[0]
        yield (F(1)-scale) + scale*min(F(1), diff/F(settings.f32(0x50)))


@dataclass
class Patch:
    """GPU dimensions in half-metre pixels, height in metres, angle in radians."""
    rect: bool
    center: tuple
    extent: tuple
    height: F
    angle: F
    weight: F
    skirt: tuple
    points: np.ndarray
    bounds: tuple


def _patches(item, factor, settings):
    p = item.pose
    x, y, yaw = map(F, (p["x"], p["y"], p["yaw"]))
    c = F(item.record.f32(0x58))
    for circle in item.stamp.array(0, 20):
        if not circle.u8(16) & 1:
            continue
        u, v = _center(circle, x, y, yaw-HALF_PI)
        r = F(circle.f32(8))
        outer = _margin(r, settings)*factor+r
        points = np.asarray([(u-outer, v-outer), (u-outer, v+outer),
                             (u+outer, v+outer), (u+outer, v-outer)], F)
        # Candidate bounds use the unscaled centre and a pixel-scaled radius.
        d = F(2)*outer
        yield Patch(False, (u*2, v*2), (r*2, r*2), item.height, F(0), F(circle.f32(12))*c,
                    (d, d), points*F(2), (u-d, v-d, u+d, v+d))
    for b in item.stamp.array(16, 28):
        if not b.u8(24) & 1:
            continue
        u, v = _center(b, x, y, yaw-HALF_PI)
        angle = yaw-HALF_PI+F(b.f32(16))
        a, d = F(b.f32(8)), F(b.f32(12))
        w, h = _margin(a, settings)*factor, _margin(d, settings)*factor
        co, si = cos_approx(angle), sin_approx(angle)
        points = np.array([(u+(i*co-j*si), v+(i*si+j*co)) for i, j in
                           ((-a-w, -d-h), (-a-w, d+h), (a+w, d+h), (a+w, -d-h))], F)
        yield Patch(True, (u*2, v*2), (a*2, d*2), item.height, -angle, F(b.f32(20))*c,
                    (w, h), points*F(2), (*points.min(0), *points.max(0)))


def recipes(config, row, quarter):
    """Location-only branch. The sandy map has no op 43 terrain flattening flags."""
    from generation_grid import predict_grid
    from generation_voronoi import build_diagram
    from generation_voronoi_regions import link_locations

    params = row["parameters"]
    if params["region_name"] != "region_sandy_mountain_islands" or params["world"] != 2048:
        raise ValueError("Unsupported stamp height settings")
    settings, = config.records("generation_settings")
    zones = config.records("zone_data")
    if any(t.u16(96) & 1 for k in set(row["final_cell_types"])
           for g in zones[k-1].array(16, 112) for t in g.array(0, 104)):
        raise ValueError("Terrain stamps with additional analytic height masks")
    items = _locations(config, row, quarter)
    bounds, sites = predict_grid(params["world"], params["spacing"], params["fraction"])
    links = link_locations(build_diagram(sites, bounds), row["route_owners"],
                           [(p.pose["x"], p.pose["y"]) for p in items])
    zone = [zones[row["final_cell_types"][j]-1] for j in links]
    factors = list(_adjust(items, zone, settings, quarter))
    patches = [p for item, t in zip(items, factors, strict=True) for p in _patches(item, t, settings)]
    return sorted(patches, key=lambda p: not p.rect)


def _geometry(patches):
    vertices = np.zeros((len(patches), 6, 7), "<f4")
    shapes = np.zeros((len(patches), 12), "<f4")
    indices = []
    for i, p in enumerate(patches):
        a, b, c, d = p.bounds
        start = len(indices)
        for j, q in enumerate(patches):
            if q.height == p.height:
                continue
            u, v, w, h = q.bounds
            if c >= u and w >= a and d >= v and h >= b:
                indices.append(j)
        shapes[i] = (*p.center, *p.extent, p.height, p.angle, p.weight, p.rect,
                     *p.skirt, start, len(indices))
        xy = p.points[[0, 1, 2, 0, 2, 3]]
        vertices[i, :, :2] = xy/F(2048)-F(1)
        vertices[i, :, 2] = i
        vertices[i, :, 5:] = xy
    if not np.isfinite(shapes).all() or not np.isfinite(vertices).all():
        raise ValueError("Non-finite stamp geometry")
    return vertices, shapes, np.array(indices, "<u4")


def stamp_height(config, row, base, quarter, lookup, noise, gpu):
    """Return R32 metres after rectangular and circular stamp passes."""
    def data(array, size, dtype):
        if array.shape != (size, size) or array.dtype != dtype or not np.isfinite(array).all():
            raise ValueError(f"Expected finite {size} squared {dtype} raster")
        return array.tobytes()

    patches = recipes(config, row, quarter)
    if not patches:
        return base.copy()
    vertices, shapes, indices = _geometry(patches)
    payload = b"".join((struct.pack("<II", 4096, len(patches)*6), vertices.tobytes(),
                        shapes.tobytes(), struct.pack("<I", len(indices)), indices.tobytes(),
                        data(base, 4096, F), data(quarter, 1024, F),
                        data(lookup, 512, np.uint8), data(noise, 128, np.uint8)))
    result = subprocess.run([str(Path(gpu).resolve(strict=True)), "stamp"], input=payload,
                            stdout=subprocess.PIPE, check=True)
    return np.frombuffer(result.stdout, dtype="<f4").reshape(4096, 4096)
