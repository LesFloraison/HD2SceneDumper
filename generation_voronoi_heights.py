"""Op 4. Evaluate height samples on the op 3 mesh in metres."""
import numpy as np
from numpy import float32 as f32

from generation_border import _zone_rule
from generation_voronoi_regions import _permutation, _simplex, region_noise


def _unit(x):
    return np.clip(x, f32(0), f32(1))


def _distance2(xy, world):
    return np.sum((np.asarray(xy, f32).reshape(-1, 2) - f32(world / 2))**2, axis=1)


def boundary_distance(xy, points, widths):
    """+F647A0 uses distances to discrete chain points, with squared widths."""
    xy = np.asarray(xy, f32).reshape(-1, 2)
    points = np.asarray(points, f32).reshape(-1, 2)
    widths = np.broadcast_to(np.asarray(widths, f32), (len(points),))
    if not len(points) or np.any(widths < 0):
        raise ValueError("Expected nonempty boundary with nonnegative widths")
    result = np.empty(len(xy), f32)
    step = max(1, 1_000_000 // len(points))
    for lo in range(0, len(xy), step):
        sample = xy[lo:lo + step]
        x = sample[:, None, 0] - points[:, 0]
        y = sample[:, None, 1] - points[:, 1]
        distance2 = x*x + y*y - widths*widths
        result[lo:lo + step] = np.sqrt(np.maximum(f32(0), distance2.min(axis=1)))
    return result


def segment_distance(xy, segments):
    """Minimum distance in metres, using +F25860's float32 projection order."""
    xy = np.asarray(xy, f32).reshape(-1, 2)
    segments = np.asarray(segments, f32).reshape(-1, 2, 2)
    if not len(segments) or not np.isfinite(segments).all():
        raise ValueError("Expected finite boundary segments")
    a, b = segments.transpose(1, 0, 2)
    v = b - a
    length2 = (v*v).sum(axis=-1)
    inv = np.divide(f32(1), length2, out=np.zeros_like(length2), where=length2 > 0)
    result = np.empty(len(xy), f32)
    step = max(1, 250_000 // len(a))
    for lo in range(0, len(xy), step):
        pts = xy[lo:lo+step, None, :]
        t = _unit(((pts-a)*v).sum(axis=-1) * inv)[..., None]
        delta = pts - (b*t + a*(f32(1)-t))
        result[lo:lo+step] = np.sqrt((delta*delta).sum(axis=-1).min(axis=1))
    return result


def _offset(seed, region, xy):
    """+F64C20. Two independently shuffled simplex fields before mask application."""
    weights = np.array([region.f32(k) for k in (24, 20, 16, 12)], f32)
    if np.any(weights < 0) or not weights.sum():
        raise ValueError("Invalid height group weights")
    threshold = weights[0] / weights.sum() * f32(1.15)
    a = region_noise(seed, xy, region.f32(0x1c))
    b = _simplex(_permutation(seed + 0x1c17), xy, region.f32(0x28) * .001)
    b = (b + f32(1)) * f32(.5)
    t = _unit((a - threshold) / np.clip(f32(1) - threshold, f32(.001), f32(1)))
    return t * f32(region.f32(0x30)) + (t * b) * f32(region.f32(0x2c))


def cell_heights(seed, region, xy, curve, points, widths, *, mask=None, structured=False,
                 world=2048, radius=680, transition=620, multiplier=1.):
    """Predict one subregion's fine cell Zs. Unknown mask-dependent values are NaN.

    points and widths refer to the merged area's boundary chains. If present,
    mask is the independently generated op 147 texture sampled at the input XYs.
    """
    xy = np.asarray(xy, f32).reshape(-1, 2)
    curve = np.asarray(curve, f32)
    # +F653B5 skips both the height samples and the incident corners of
    # cells without a height curve or with a disabled height contribution.
    if curve.ndim != 1 or len(curve) == 1:
        raise ValueError("Expected a sampled zone height curve")
    if not len(curve) or multiplier == 0:
        return np.zeros(len(xy), f32)
    if not np.isfinite(multiplier):
        raise ValueError("Expected a sampled zone height curve")
    # +F64988..+F649E5 takes the length of the residual, ignoring
    # road width. +F64A31 then takes the common square root again.
    distance = (np.sqrt(segment_distance(xy, points)) if structured
                else boundary_distance(xy, points, widths))
    u = _unit(distance * f32(1 / 64)) / (f32(1) / f32(len(curve) - 1))
    i = np.minimum(u.astype(np.int32), len(curve) - 1)
    j = np.minimum(i + 1, len(curve) - 1)
    base = curve[i] + (curve[j] - curve[i]) * (u - i.astype(f32)) * f32(multiplier)
    extra = _offset(seed, region, xy)
    if mask is None:
        extra[extra != 0] = np.nan
    else:
        values = np.broadcast_to(np.asarray(mask, f32), (len(xy),))
        extra *= f32(1) - _unit((values.astype(np.float64) * 2 * 1.05).astype(f32))
    z = base + extra
    d2 = _distance2(xy, world)
    fade = f32(1) - _unit(abs(np.sqrt(d2) - f32(transition)) / f32(32))
    fade = fade * fade * (f32(3) - f32(2) * fade)
    z = np.maximum(z, (f32(1) - fade) * z + fade * f32(region.f32(0x34)))
    z[d2 >= f32(radius) * f32(radius)] = 0
    return z


def site_heights(seed, config, fields, routes, areas, merged, paths, widths, sites, *, masks=None):
    """Return one float32 array per route. Use the widths before convoy generation."""
    return _heights(seed, config, fields, routes, areas, merged, paths, widths, sites, masks, 680)


def _multipliers(region, fields, areas):
    # +F6522E calls +F28820 to apply the faction override before testing
    # the height multiplier and assigning incident vertices.
    return {key: _zone_rule(region, key, fields["race"]).f32(8)
            for key in set(areas["ids"])}


def _heights(seed, config, fields, routes, areas, merged, paths, widths, sites, masks, radius):
    region = config.region(fields)
    zones = config.records("zone_data")
    curves = {kind: [s.f32(0) for s in zones[kind-1].array(0xf0, 4)]
              for kind in set(areas["cells"])}
    params = config.parameters(fields)
    # +F64F3E..+F64F4E. Both type 0 and type 1 sample the discrete
    # route points. Only type 2 switches to segment projection.
    structured = params["map_type"] == 2
    if (params["map_type"] not in (0, 1, 2, 3) or params["world"] != 2048
            or params["fraction"] * 1024 != 680):
        raise ValueError("Unsupported terrain extents")
    rules = _multipliers(region, fields, areas)
    if masks is None:
        from generation_voronoi_mask import make_mask, sample_mask

        texture = make_mask(routes, areas)
        masks = [sample_mask(texture, xy) for xy in sites]
    result, boundaries = [], {}
    for i, (xy, kind, bounds) in enumerate(zip(sites, areas["cells"], merged["merged"], strict=True)):
        start, end = bounds
        if start not in boundaries:
            edges = {e for c in merged["order"][start:end] for e in routes.cells[c]}
            if structured:
                boundaries[start] = (np.asarray([routes.edges[e].points for e in edges], f32), None)
            else:
                active = [e for e in edges if e in paths]
                points = [p for e in active for p in paths[e]]
                radii = [widths[e] for e in active for _ in paths[e]]
                boundaries[start] = (np.asarray(points, f32), np.asarray(radii, f32))
        result.append(cell_heights(seed, region, xy, curves[kind], *boundaries[start],
                                   mask=masks[i], radius=radius, structured=structured,
                                   multiplier=rules[areas["ids"][i]]))
    return result


def _incident_vertices(sites, mesh, inside):
    """+F655C0. First in-range cell owns a welded vertex, even outside the disk."""
    if len(mesh.cells) != len(inside):
        raise ValueError("Expected one fine mesh cell per height site")
    seen = bytearray(len(mesh.vertices))
    offset = 0
    for points in sites:
        ids = []
        for i in range(offset, offset + len(points)):
            if inside[i]:
                for edge in mesh.cells[i]:
                    for v in mesh.edges[edge].vertices:
                        if not seen[v]:
                            seen[v] = 1
                            ids.append(v)
        yield ids
        offset += len(points)


def mesh_heights(seed, config, fields, routes, areas, merged, paths, widths, sites, mesh):
    """Return site heights by route and vertex heights by ID in metres (op 4)."""
    inside = _distance2([p for points in sites for p in points], 2048) < f32(680 * 680)
    region = config.region(fields)
    zones = config.records("zone_data")
    rules = _multipliers(region, fields, areas)
    eligible = [rules[code] != 0 and bool(zones[cell-1].u32(0xf8))
                for code, cell in zip(areas["ids"], areas["cells"], strict=True)]
    inside &= np.repeat(eligible, [len(points) for points in sites])
    owners = list(_incident_vertices(sites, mesh, inside))
    samples = [[*points, *(mesh.vertices[v] for v in ids)]
               for points, ids in zip(sites, owners, strict=True)]
    values = _heights(seed, config, fields, routes, areas, merged, paths, widths,
                      samples, None, np.inf)
    cells = []
    vertices = np.zeros(len(mesh.vertices), f32)
    offset = 0
    for row, points, ids in zip(values, sites, owners, strict=True):
        count = len(points)
        cells.append(np.where(inside[offset:offset+count], row[:count], f32(0)))
        vertices[ids] = row[count:]
        offset += count
    return cells, vertices
