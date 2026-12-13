"""Independent zone lookup raster and material calculations."""
import math
from pathlib import Path
import struct
import subprocess

import numpy as np


F = np.float32


def zone_palette(labels):
    """Active one-based ZoneSettings IDs in the order used by the packed raster."""
    ids = tuple(sorted(set(labels)))
    if not 1 <= len(ids) <= 32 or any(i <= 0 for i in ids):
        raise ValueError("Expected 1 to 32 distinct positive zone IDs")
    return ids


def zone_triangles(grid, labels, palette=None):
    """Op 76 emits a fan anchored at the first endpoint of the first edge."""
    if palette is None:
        palette = zone_palette(labels)
    if len(labels) != len(grid.vertices) or not 1 <= len(palette) <= 32:
        raise ValueError("Invalid zone vertices or palette")
    lookup = {label: i for i, label in enumerate(palette)}
    if len(lookup) != len(palette):
        raise ValueError("Duplicate zone ID")
    if not set(labels).issubset(lookup):
        raise ValueError("Zone missing from the active palette")
    ids = [lookup[zone] for zone in labels]
    for links in grid.cells:
        if not links:
            continue
        a = grid.edges[links[0]].vertices[0]
        for edge in links[1:]:
            b, c = grid.edges[edge].vertices
            if a in (b, c):
                continue
            indices = ids[a], ids[b], ids[c]
            yield (grid.vertices[a], grid.vertices[b], grid.vertices[c]), indices


def pack_zone(ids, u, v):
    """Shader 0xf193603a64297814. Fold repeated IDs before sorting by ID."""
    a, b, c = ids
    u, v = np.clip(u, F(0), F(1)), np.clip(v, F(0), F(1))
    total = u + v
    denom = np.maximum(total, F(1))
    x, y, z = F(1) - np.minimum(total, F(1)), u/denom, v/denom
    if a == b:
        x, b, y = x+y, 0, F(0)
    if a == c:
        x, c, z = x+z, 0, F(0)
    if b == c:
        y, c, z = y+z, 0, F(0)
    # The strict comparisons also swap equal IDs. This affects which of
    # the two zero-index slots receives the nonzero weight.
    if c >= b:
        c, b, z, y = b, c, y, z
    if b >= a:
        b, a, y, x = a, b, x, y
    if c >= b:
        c, b, z, y = b, c, y, z
    w0 = (np.clip(z, F(0), F(1))*F(31)).astype(np.uint32)
    w1 = (np.clip(y, F(0), F(1))*F(31)).astype(np.uint32)
    return np.uint32((c << 27) | (b << 22) | (a << 17) | 127) | (w0 << 12) | (w1 << 7)


def _pixels(points, size, world):
    # D3D coverage uses the top-left fill convention and eight fractional
    # bits of screen-space vertex precision. UVs interpolate at pixel centers.
    vertices = [(float(F(x)*F(size/world)), float(size-F(y)*F(size/world))) for x, y in points]
    p = [(round(x*256), round(y*256)) for x, y in vertices]
    xmin, ymin = map(min, zip(*p))
    xmax, ymax = map(max, zip(*p))
    x0, x1 = max(0, math.ceil(xmin/256-.5)), min(size, math.floor(xmax/256+.5))
    y0, y1 = max(0, math.ceil(ymin/256-.5)), min(size, math.floor(ymax/256+.5))
    if x0 >= x1 or y0 >= y1:
        return
    x = np.arange(x0, x1, dtype=np.int64)[None, :] * 256 + 128
    y = np.arange(y0, y1, dtype=np.int64)[:, None] * 256 + 128
    (ax, ay), (bx, by), (cx, cy) = p
    area = (bx-ax)*(cy-ay) - (by-ay)*(cx-ax)
    if area == 0:
        return

    def inside(i, j):
        (sx, sy), (ex, ey) = (p[i], p[j]) if area > 0 else (p[j], p[i])
        d = (ex-sx)*(y-sy) - (ey-sy)*(x-sx)
        return d >= 0 if ey < sy or (ey == sy and ex > sx) else d > 0

    mask = inside(0, 1) & inside(1, 2) & inside(2, 0)
    return (slice(y0, y1), slice(x0, x1)), mask, vertices


def _barycentric(vertices, window):
    (ax, ay), (bx, by), (cx, cy) = vertices
    wy, wx = window
    x = np.arange(wx.start, wx.stop, dtype=F)[None, :] + F(.5-ax)
    y = np.arange(wy.start, wy.stop, dtype=F)[:, None] + F(.5-ay)
    area = F((bx-ax)*(cy-ay) - (by-ay)*(cx-ax))
    return (x*F(cy-ay)-y*F(cx-ax))/area, (y*F(bx-ax)-x*F(by-ay))/area


def _zone_gpu(triangles, size, world, gpu):
    vertices = [(x, y, *indices, i == 1, i == 2)
                for points, indices in triangles for i, (x, y) in enumerate(points)]
    if not vertices:
        return np.full((size, size), 0x1f07f, "<u4")
    data = np.asarray(vertices, dtype="<f4")
    data[:, :2] = data[:, :2] * F(2/world) - F(1)
    payload = struct.pack("<II", size, len(data)) + data.tobytes()
    result = subprocess.run([str(Path(gpu).resolve(strict=True))], input=payload, check=True,
                            stdout=subprocess.PIPE)
    return np.frombuffer(result.stdout, dtype="<u4").reshape(size, size)


def zone_lookup(grid, labels, *, palette=None, size=4096, world=2048, gpu=None):
    """Render zone IDs and weights, before later density changes."""
    if not 0 < size <= 8192 or not 0 < world <= 65536:
        raise ValueError("Unexpected zone raster dimensions")
    triangles = zone_triangles(grid, labels, palette)
    if gpu is not None:
        return _zone_gpu(triangles, size, world, gpu)
    output = np.full((size, size), 0x1f07f, "<u4")
    for points, indices in triangles:
        result = _pixels(points, size, world)
        if result is None:
            continue
        window, mask, vertices = result
        if indices[0] == indices[1] == indices[2]:
            output[window][mask] = (indices[0] << 17 | 127) if indices[0] else 0x1f07f
        else:
            u, v = _barycentric(vertices, window)
            output[window][mask] = pack_zone(indices, u[mask], v[mask])
    return output
