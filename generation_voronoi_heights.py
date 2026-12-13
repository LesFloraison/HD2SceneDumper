"""Normal-map op 4. Evaluate height samples on the op 3 mesh in metres."""
import numpy as np
from numpy import float32 as f32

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


def cell_heights(seed, region, xy, curve, points, widths, *, mask=None,
                 world=2048, radius=680, transition=620):
    """Predict one subregion's fine cell Zs. Unknown mask-dependent values are NaN.

    points and widths refer to the merged area's boundary chains. If present,
    mask is the independently generated op 147 texture sampled at the input XYs.
    """
    xy = np.asarray(xy, f32).reshape(-1, 2)
    curve = np.asarray(curve, f32)
    if curve.ndim != 1 or len(curve) < 2:
        raise ValueError("Expected a sampled zone height curve")
    distance = boundary_distance(xy, points, widths)
    u = _unit(distance * f32(1 / 64)) / (f32(1) / f32(len(curve) - 1))
    i = np.minimum(u.astype(np.int32), len(curve) - 1)
    j = np.minimum(i + 1, len(curve) - 1)
    base = curve[i] + (curve[j] - curve[i]) * (u - i.astype(f32))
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


def _heights(seed, config, fields, routes, areas, merged, paths, widths, sites, masks, radius):
    region = config.region(fields)
    zones = config.records("zone_data")
    curves = {kind: [s.f32(0) for s in zones[kind-1].array(0xf0, 4)]
              for kind in set(areas["cells"])}
    params = config.parameters(fields)
    if params["map_type"] or params["world"] != 2048 or params["fraction"] * 1024 != 680:
        raise ValueError("Unsupported terrain extents")
    rules = {region.u32(k): region.f32(k + 8) for k in range(0x238, 0x678, 68)}
    if any(rules[i] != 1 for i in areas["ids"]):
        raise ValueError("Unsupported subregion height multiplier")
    if masks is None:
        from generation_voronoi_mask import make_mask, sample_mask

        texture = make_mask(routes, areas)
        masks = [sample_mask(texture, xy) for xy in sites]
    result, boundaries = [], {}
    for i, (xy, kind, bounds) in enumerate(zip(sites, areas["cells"], merged["merged"], strict=True)):
        start, end = bounds
        if start not in boundaries:
            active = {e for c in merged["order"][start:end] for e in routes.cells[c] if e in paths}
            points = [p for e in active for p in paths[e]]
            radii = [widths[e] for e in active for _ in paths[e]]
            boundaries[start] = (np.asarray(points, f32), np.asarray(radii, f32))
        result.append(cell_heights(seed, region, xy, curves[kind], *boundaries[start],
                                   mask=masks[i], radius=radius))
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
