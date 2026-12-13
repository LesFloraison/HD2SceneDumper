"""Op 65 material weights from the active zones, before terrain patch projection."""
from pathlib import Path
import struct
import subprocess

import numpy as np

from generation_height import _extract
from generation_height_zone import zone_triangles
from generation_material import _pixels
from stingray_hash import id_string64


_NOISE = 0x49da7f203b366092
_MODES = {
    0xd45834942a4a5581: (1, ()),
    0xb6e115979b70d004: (2, ("angle_start", "angle_end", "terrain_normal_mip")),
    0x8448abc93ddacf85: (3, ("path_distance_start", "path_distance_end")),
    0x77e5a378165df76b: (4, ("height_limit_start", "height_limit_end")),
    0x11b26119177842e2: (5, ("minimum", "maximum", "terrain_properties_1_mip")),
    0xa844132fbd92fe17: (6, ("height_limit_start", "height_limit_end", "height_gradient_scale")),
    0xb01bc7148e58524c: (7, ("water_material_sharpness",)),
}
# Defaults from each material's own parameter table, used for omitted overrides.
_DEFAULTS = {(6, "noise_id"): 0., (7, "water_material_sharpness"): 8.}


def route_mask(row):
    """Op 13, +F53000. Expand the active route chains to screen-space rectangles."""
    image = np.zeros((4096, 4096), bool)
    for key, chain in row["road_segments"].items():
        i = int(key)
        if row["road_flags"][i] & 0x103 or row["road_types"][i] == 2:
            continue
        # The GUI line width is in raster pixels, each covering half a metre.
        width = row["road_widths"][i]*.25
        points = np.asarray(chain, np.float32)
        vectors = np.diff(points, axis=0)
        lengths = np.linalg.norm(vectors, axis=1)
        for a, b, v, length in zip(points[:-1], points[1:], vectors, lengths):
            if length == 0:
                continue
            delta = (v[::-1]/length) * np.array([width, -width], np.float32)
            # Preserve the float32 clip-space translation before viewport
            # rounding to 1/256 pixel. The world scale is a power of two.
            corners = np.asarray((a-delta, a+delta, b-delta, b+delta))
            p, q, r, s = (corners - np.float32(1024)) + np.float32(1024)
            for tri in ((p, q, r), (r, q, s)):
                hit = _pixels(tri, 4096, 2048)
                if hit is not None:
                    window, coverage, _ = hit
                    image[window] |= coverage
    return image


def _distance(mask):
    """Equivalent of route_distance_compute's two separable searches, clipped at 25 m."""
    x = np.where(mask, np.uint8(0), np.uint8(50))
    # Powers of two span all the horizontal offsets without a 101-tap loop.
    for i in (1, 2, 4, 8, 16, 32):
        np.minimum(x[:, i:], x[:, :-i]+i, out=x[:, i:])
        np.minimum(x[:, :-i], x[:, i:]+i, out=x[:, :-i])
    squared = x.astype("<u2")**2
    best = squared.copy()
    for i in range(1, 50):
        np.minimum(best[i:], squared[:-i]+i*i, out=best[i:])
        np.minimum(best[:-i], squared[i:]+i*i, out=best[:-i])
    return np.sqrt(best.astype("<f4")) * np.float32(.5)


def route_distance(row):
    """First R16_FLOAT distance channel in metres, origin on the north-west corner."""
    metres = _distance(route_mask(row))
    # D3D11 stores these positive half floats with truncation. NumPy's cast
    # rounds to nearest, so move rounded-up values down by one representable step.
    packed = metres.astype("<f2")
    np.nextafter(packed, np.float16(0), out=packed, where=packed > metres)
    return packed.astype("<f4")


def noise_mips(settings):
    """256² RGBA8 noise bound by the zone material brushes, all nine mips."""
    raw = _extract({_NOISE}, "texture", settings)[_NOISE]
    dds = raw[".main"][192:]
    if (len(dds) < 148 or dds[:4] != b"DDS " or
            struct.unpack_from("<II8xI", dds, 12) != (256, 256, 9) or
            struct.unpack_from("<I8xI", dds, 128) != (28, 1) or
            len(raw[".gpu"]) != 349524):
        raise ValueError("Unexpected material noise texture")
    return raw[".gpu"]


def brushes(zone):
    """Decode the +0x60 brush sequence in front-to-back draw order."""
    for brush in zone.array(0x60, 24):
        key = brush.u64(0)
        if key not in _MODES:
            raise ValueError(f"Unsupported zone brush {key:016x}")
        mode, names = _MODES[key]
        entries = {p.u32(0): p.f32(4) for p in brush.array(8, 28) if p.u32(24) == 0}

        def read(name):
            i = id_string64(name) >> 32
            if i not in entries and (mode, name) in _DEFAULTS:
                return _DEFAULTS[mode, name]
            if i not in entries:
                raise ValueError(f"Missing brush parameter {name}")
            return entries[i]

        noise = ((1, 0, 0, 0) if mode == 5 else
                 tuple(map(read, ("noise_scale", "noise_id", "noise_bias", "noise_sharpness"))))
        limits = tuple(map(read, names)) + (0,)*(3-len(names))
        if mode == 2 and limits[2] not in (0, 1, 2, 3):
            raise ValueError("Unsupported terrain normal mip")
        if mode == 6 and limits[2] <= 0:
            raise ValueError("Invalid height gradient scale")
        yield mode, read("material"), *noise, *limits


def render_weights(height, distance, noise, groups, gpu):
    height = np.asarray(height, "<f4")
    distance = np.asarray(distance, "<f4")
    if (height.shape != (4096, 4096) or distance.shape != (4096, 4096) or
            not np.isfinite(height).all() or not np.isfinite(distance).all() or len(noise) != 349524):
        raise ValueError("Expected 4096² height and distance fields and RGBA noise")
    chunks = [struct.pack("<I", len(groups)), height.tobytes(), distance.tobytes(), noise]
    for points, layers in groups:
        points = np.asarray(points, "<f4")
        params = np.asarray(layers, "<f4")
        if (points.ndim != 2 or points.shape[1] != 3 or len(points) % 3 or
                params.ndim != 2 or params.shape[1] != 9 or not np.isfinite(points).all() or
                not np.isfinite(params).all() or not np.all((params[:, 1] >= 1) & (params[:, 1] < 32))
                or not np.all(params[:, 2] > 0)):
            raise ValueError("Invalid material geometry or brush parameters")
        chunks.extend((struct.pack("<2I", len(points), len(params)), points.tobytes(), params.tobytes()))
    result = subprocess.run([str(Path(gpu).resolve(strict=True))], input=b"".join(chunks),
                            check=True, stdout=subprocess.PIPE)
    return np.frombuffer(result.stdout, "u1").reshape(8, 4096, 4096, 4)


def material_weights(config, settings, grid, labels, height, distance, gpu):
    """Prepare eight RGBA8 arrays from the post-patch, pre-vista R32 surface."""
    zones = config.records("zone_data")
    # +F4FF7E. Combine equal default IDs at the vertex before interpolation.
    # Independently quantizing two half-strength contributions loses a byte.
    ids = [zones[i-1].u32(0x90) for i in labels]
    groups = [(points, [(0, material, 1, 0, 0, 0, 0, 1, 0)])
              for material, points in zone_triangles(grid, ids, centered=True).items()]
    for i, points in zone_triangles(grid, labels, centered=True).items():
        # _terrain_region only admits the clear_water_material_replace pass.
        # Mode 7 multiplies both draws by saturate(lookup.r * sharpness * 8),
        # which is identically zero for this cleared lookup.
        layers = tuple(layer for layer in brushes(zones[i-1]) if layer[0] != 7)
        if layers:
            groups.append((points, layers))
    return render_weights(height, distance, noise_mips(settings), groups, gpu)
