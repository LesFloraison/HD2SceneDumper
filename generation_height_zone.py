"""Static textures, coverage geometry and noise layers for ordinary maps."""
from pathlib import Path
import struct
import subprocess

import numpy as np

from generation_height import _extract
from generation_material import _barycentric, _pixels
from generation_voronoi_mask import scalar_field
from stingray_hash import id_string64


F = np.float32
_ARRAY = id_string64("core/stingray_renderer/lookup_tables/noise_array")
_HEIGHT = 0xeae9e1102d6797d4  # 25480438: material 7edbf2fa87be099e, offset 0x8c


def _texture(settings, key, size, dxgi, layers, mips, layer=0):
    if not 0 <= layer < layers:
        raise ValueError("Invalid texture layer")
    raw = _extract({key}, "texture", settings)[key]
    dds = raw[".main"][192:]
    if (len(dds) < 148 or dds[:4] != b"DDS " or
            struct.unpack_from("<II", dds, 12) != (size, size) or
            struct.unpack_from("<I", dds, 28)[0] != mips or
            struct.unpack_from("<I", dds, 128)[0] != dxgi or
            struct.unpack_from("<I", dds, 140)[0] != layers):
        raise ValueError(f"Unexpected texture descriptor {key:016x}")
    stride = sum((size >> i)**2 for i in range(mips))
    data = np.frombuffer(raw[".gpu"], "<u2" if dxgi == 56 else "u1")
    if data.size != stride * layers:
        raise ValueError(f"Unexpected texture payload {key:016x}")
    return data[layer*stride:layer*stride + size*size].reshape(size, size)


def stamp_noise(settings, layer=3):
    """Base mip of the R8 stamp noise array."""
    return _texture(settings, _ARRAY, 128, 61, 4, 8, layer)


def zone_noise(settings):
    """R16 elevation noise bound by Durgen's zone brushes."""
    return _texture(settings, _HEIGHT, 2048, 56, 1, 1)


def flattening_mask(routes, ids, region, *, world=2048):
    """+F3D660. Emit coverage before the op 148 filtering pass."""
    # +F3D677..+F3D698 reads the original key, without the op 4 remap.
    rules = {region.u32(k): region.u8(k+33) for k in range(0x238, 0x678, 68)}
    image = np.zeros((1024, 1024), bool)
    for site, links, kind in zip(routes.sites, routes.cells, ids, strict=True):
        if rules[kind] & 4:
            continue
        for link in links:
            projected = _pixels((site, *routes.edges[link].points), 1024, world)
            if projected is not None:
                window, pixels, _ = projected
                image[window] |= pixels
    return image.reshape(512, 2, 512, 2).any(axis=(1, 3))


def flattening_lookup(routes, ids, region, *, world=2048):
    """Build the 512² R8 field used by the analytic stamp shaders."""
    return scalar_field(flattening_mask(routes, ids, region, world=world))


def noise_layers(config, zone):
    """Read the array of height brushes from +0x80 of a 1-based zone record."""
    names = ("noise_scale", "power", "amplitude", "low_value")
    ids = [id_string64(name) >> 32 for name in names]
    for brush in config.records("zone_data")[zone-1].array(0x80, 24):
        if brush.u64(0) != 0x7edbf2fa87be099e:
            raise ValueError("Unsupported zone height material")
        values = {v.u32(0): v.f32(4) for v in brush.array(8, 28) if v.u32(24) == 0}
        if values.keys() != set(ids) or values[ids[0]] <= 0:
            raise ValueError("Unsupported height brush parameters")
        yield tuple(values[i] for i in ids)


def zone_triangles(grid, labels, *, world=2048, centered=False):
    """Return zone UV and weight triples, or centered XY for material projection."""
    if len(labels) != len(grid.vertices) or not 0 < world <= 65536:
        raise ValueError("Invalid zone labels or world extent")
    points = np.asarray(grid.vertices, F)
    buckets = {}
    for i, (x, y) in enumerate((points / F(world) * F(95)).astype(int)):
        buckets.setdefault((x, y), []).append(i)

    def nearest(x, y):
        # +FC7900. The 94 query and 95 insertion multipliers deliberately
        # differ. The first candidate wins ties at the center of a square.
        i, j = int(x / F(world) * F(94)), int(y / F(world) * F(94))
        for radius in range(1, 96):
            best = None
            minimum = np.inf
            for bx in range(max(0, i-radius), min(95, i+radius)+1):
                for by in range(max(0, j-radius), min(95, j+radius)+1):
                    for v in buckets.get((bx, by), ()):
                        dx, dy = points[v, 0]-x, points[v, 1]-y
                        d = dx*dx + dy*dy
                        if d < minimum:
                            minimum, best = d, v
            if best is not None:
                return best
        raise ValueError("Empty grid")

    uv = points / F(world)
    if centered:
        uv -= F(.5)
    else:
        uv[:, 1] = F(1)-uv[:, 1]
    groups = {}
    for edges in grid.cells:
        if not edges:
            continue
        x, y = F(0), F(0)
        pairs = [grid.edges[e].vertices for e in edges]
        for a, b in pairs:
            x += (points[a, 0] + points[b, 0]) * F(.5)
            y += (points[a, 1] + points[b, 1]) * F(.5)
        x /= F(len(pairs))
        y /= F(len(pairs))
        label = labels[nearest(x, y)]
        if centered:
            center = x / F(world) - F(.5), y / F(world) - F(.5)
        else:
            center = x / F(world), F(1) - y / F(world)
        for a, b in pairs:
            kinds = label, labels[a], labels[b]
            if min(kinds) <= 0:
                continue
            for zone in dict.fromkeys(kinds):
                groups.setdefault(zone, []).extend((
                    (*center, int(zone == label)), (*uv[a], int(zone == labels[a])),
                    (*uv[b], int(zone == labels[b]))))
    return {key: np.asarray(rows, "<f4") for key, rows in sorted(groups.items())}


def render_noise(base, texture, layers, gpu):
    """Op 61, initial render with uniform route distance 25 and full coverage."""
    base = np.asarray(base, "<f4")
    texture = np.asarray(texture)
    if (base.ndim != 2 or base.shape[0] != base.shape[1] or not 0 < len(base) <= 4096 or
            not np.isfinite(base).all() or texture.dtype != np.uint16 or texture.shape != (2048, 2048)):
        raise ValueError("Expected a square height field and a 2048 by 2048 R16 noise texture")
    chunks = []
    for params, points in layers:
        data = np.asarray(points, "<f4")
        if (len(params) != 4 or params[0] <= 0 or not np.isfinite(params).all() or
                data.ndim != 2 or data.shape[1] != 3 or len(data) % 3 or not np.isfinite(data).all()):
            raise ValueError("Expected height layer and triangle UVs with coverage")
        if len(data):
            chunks.append(struct.pack("<I4f", len(data), *params) + data.tobytes())
    if not chunks:
        return base.copy()
    header = struct.pack("<II", len(base), len(chunks))
    result = subprocess.run([str(Path(gpu).resolve(strict=True))], check=True,
                            input=b"".join((header, base.tobytes(), texture.tobytes(), *chunks)),
                            stdout=subprocess.PIPE)
    return np.frombuffer(result.stdout, "<f4").reshape(base.shape)


def zone_height(config, settings, grid, labels, base, gpu):
    groups = zone_triangles(grid, labels)
    layers = ((p, points) for key, points in groups.items() for p in noise_layers(config, key))
    return render_noise(base, zone_noise(settings), layers, gpu)


def _water_level(meters):
    normalized = F(meters)*F(.001) + F(.5)
    return np.uint16(np.rint(np.clip(normalized, F(0), F(1))*F(65535)))


def water_atlas(config, fields, grid, labels, *, world=2048):
    """Rasterize the op 58 zone water planes to the 1024² R16_UNORM lookup."""
    background = _water_level(config.region(fields).f32(0x44))
    atlas = np.full((1024, 1024), background, "<u2")
    zones = config.records("zone_data")
    batches = zone_triangles(grid, labels, world=world)
    # BACK_FRONT submission reverses the zone palette. At a weight of
    # exactly .5 both fragments survive, so the first palette entry wins.
    for key in reversed(batches):
        batch = batches[key]
        zone = zones[key-1]
        # +F6C74C..+F6C758. Both -500 and -501 skip drawing entirely.
        # Writing zero here would introduce a false discontinuity at the
        # edge of an otherwise uniform regional water plane.
        height = zone.f32(0xe4)
        if height <= -500:
            continue
        level = _water_level(height)
        cutoff = F(zone.f32(0xe8))
        batch[:, 1] = F(1)-batch[:, 1]
        for tri in batch.reshape(-1, 3, 3):
            projection = _pixels(tri[:, :2]*F(world), 1024, world)
            if projection is None:
                continue
            window, mask, vertices = projection
            a, b, c = tri[:, 2]
            if a != b or a != c:
                u, v = _barycentric(vertices, window)
                mask &= a + (b-a)*u + (c-a)*v >= cutoff
            elif a < cutoff:
                continue
            atlas[window][mask] = level
    return atlas


def fix_water_height(base, atlas, gpu):
    """Op 12. Smooth discontinuities in the water lookup and raise low shore pixels."""
    base = np.asarray(base, "<f4")
    atlas = np.asarray(atlas)
    if (base.shape != (4096, 4096) or not np.isfinite(base).all() or
            atlas.shape != (1024, 1024) or atlas.dtype != np.uint16):
        raise ValueError("Expected 4096² terrain and 1024² R16 water levels")
    payload = struct.pack("<II", len(base), 0) + base.tobytes() + atlas.tobytes()
    result = subprocess.run([str(Path(gpu).resolve(strict=True)), "water"], check=True,
                            input=payload, stdout=subprocess.PIPE)
    return np.frombuffer(result.stdout, "<f4").reshape(base.shape)
