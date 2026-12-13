"""Independent procedural SpeedTree scatter for build 25480438.

Inputs are the three preceding terrain rasters. No scene or previously generated
instances are required. The output is the procedural prefix of scatter.bin.
"""
import ctypes
from functools import lru_cache
import math
import sys

import numpy as np

from generation_scatter_rules import SANDY_DEFAULT
from generation_scatter_tables import ScatterRules


RECORD = np.dtype([("id", "<u8"), ("v", "<f4", 12)])
CELL = 16
F = np.float32


def _draw(state):
    """Vector PCG XSH RR. The first output uses the unadvanced state."""
    x = ((state ^ (state >> 18)) >> 27).astype(np.uint32)
    rot = (state >> 59).astype(np.uint32)
    with np.errstate(over="ignore"):
        return (x >> rot) | (x << ((32 - rot) & 31)), state * np.uint64(0x5851f42d4c957f2d) + np.uint64(1)


def cell_seed(x, y):
    # The signed extension of negative X intentionally overwrites the high
    # word, including Y. Masking X to 32 bits changes the western half.
    packed = np.asarray(x, np.int64).view(np.uint64) | (np.asarray(y, np.int64).view(np.uint64) << 32)
    first, state = _draw(packed)
    second, _ = _draw(state)
    return first.astype(np.uint64) | (second.astype(np.uint64) << 32)


@lru_cache(maxsize=1)
def pattern_tile():
    """Construct the periodic 32 m pattern by ten in-place relaxation sweeps."""
    y, x = np.indices((32, 32))
    seed = cell_seed(x, y)
    rx, state = _draw(seed)
    ry, _ = _draw(state)
    ox, oy = (r.astype(F) * F(2**-32) for r in (rx, ry))
    neighbours = [(F(i), F(j), i, j) for j in (-1, 0, 1) for i in (-1, 0, 1) if i or j]
    for _ in range(10):
        for row in range(32):
            for col in range(32):
                px, py = ox[row, col], oy[row, col]
                for dx, dy, i, j in neighbours:
                    neighbour = (row+j) & 31, (col+i) & 31
                    vx, vy = px - (dx + ox[neighbour]), py - (dy + oy[neighbour])
                    length2 = vx*vx + vy*vy
                    if 0 < length2 < 1:
                        length = np.sqrt(length2)
                        push = (F(1)-length)*F(.5)
                        px += (vx/length)*push
                        py += (vy/length)*push
                ox[row, col], oy[row, col] = px, py
    result = seed, x.astype(F)+ox, y.astype(F)+oy
    for data in result:
        data.flags.writeable = False
    return result


def _table(active_filter, species_rules=SANDY_DEFAULT, *, indices=None):
    # The bands are mutually exclusive within a single zone preset.
    table = np.full((32, 65536), -1, np.int8)
    for i, (key, _, _, rule_filter, bands, *_) in enumerate(species_rules):
        if rule_filter not in (0, active_filter):
            continue
        for slot, lo, hi in bands:
            if np.any(table[slot, lo:hi+1] >= 0):
                raise ValueError("Overlapping scatter bands")
            table[slot, lo:hi+1] = i if indices is None else indices[key]
    return table


def _compile(rules, palette, active_filter):
    """Share probability tables between zones while keeping registration order."""
    if rules.zone_palette != tuple(palette) or rules.active_filter != active_filter:
        raise ValueError("Scatter rules do not match the active zone palette and filter")
    indices = {key: i for i, (key, _) in enumerate(rules.species)}
    resources = np.array(list(indices), np.uint64)
    preset_ids = np.zeros(32, np.uint8)
    preset_ids[:len(palette)] = rules.indices
    shape = len(rules.presets), len(resources)
    bands = np.empty((shape[0], 32, 65536), np.int8)
    minima, maxima = np.zeros(shape, F), np.zeros(shape, F)
    upright = np.zeros(shape, bool)
    for p, rows in enumerate(rules.presets):
        bands[p] = _table(active_filter, rows, indices=indices)
        for key, low, high, _, _, rotation in rows:
            i = indices[key]
            minima[p, i], maxima[p, i] = low, high
            upright[p, i] = rotation == 1
    return preset_ids, bands, resources, minima, maxima, upright


def _zone_index(words, roll):
    a, b = (words >> 12) & 31, (words >> 7) & 31
    return np.where((a != 0) & (roll <= a), words >> 27,
                    np.where((b != 0) & (roll <= a+b), words >> 22, words >> 17)) & 31


def _material_index(words, roll):
    b, c = (words >> 8) & 255, words & 255
    a = (255 - b - c) & 255
    return np.where(roll <= a, words >> 26, np.where(roll <= a+b, words >> 21, words >> 16)) & 31


def _nearest(data, u, v):
    h, w = data.shape
    return data[h-1-(v*F(h-1)).astype(np.int32), (u*F(w-1)).astype(np.int32)]


def _surface(data, u, v):
    """Bilinear lookup and centred differences in game float32 operation order."""
    h, w = data.shape

    def sample(s, t):
        px, py = np.clip(s, 0, 1)*F(w-1), np.clip(t, 0, 1)*F(h-1)
        i, j = px.astype(np.int32), py.astype(np.int32)
        fx, fy = px-i.astype(F), py-j.astype(F)
        k = np.minimum(i+1, w-1)
        row = h-1-j

        def line(r):
            lo, hi = data[r, i].astype(F)/F(65535), data[r, k].astype(F)/F(65535)
            return lo*(F(1)-fx) + hi*fx

        return line(row)*(F(1)-fy) + line(np.maximum(row-1, 0))*fy

    du, dv = F(1/w), F(1/h)
    sx, sy = F(1000)/(F(2048)*du), F(1000)/(F(2048)*dv)
    dx = sample(u-du, v)*sx - sample(u+du, v)*sx
    dy = sample(u, v-dv)*sy - sample(u, v+dv)*sy
    length = np.sqrt(dx*dx + dy*dy + F(4))
    return sample(u, v)*F(1000)-F(500), (dx/length, dy/length, F(2)/length)


def _sincos(half):
    # Single precision trig is implementation-dependent. The ordinary Windows
    # C math library agrees with this build. NumPy's double-precision functions
    # are a portable fallback, with possible last-bit changes in the right axis.
    if sys.platform != "win32":
        return np.sin(half.astype(float)).astype(F), np.cos(half.astype(float)).astype(F)
    crt = ctypes.CDLL("ucrtbase.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    angles = half.tolist()

    def evaluate(func):
        func.argtypes = [ctypes.c_float]
        func.restype = ctypes.c_float
        return np.fromiter(map(func, angles), dtype=F, count=len(angles))

    return evaluate(crt.sinf), evaluate(crt.cosf)


def _right(up, roll):
    """Rotate normalize(Y cross up) by a quaternion around the surface normal."""
    ux, uy, uz = up
    half = (roll.astype(float) * (float(F(math.tau))*2**-32)).astype(F) * F(.5)
    sine, w = _sincos(half)
    x, y, z = ux*sine, uy*sine, uz*sine
    norm = np.sqrt(uz*uz + ux*ux)
    i, j, k = uz/norm, ux*F(0)-uz*F(0), (uy*F(0)-ux)/norm
    # q * (i,j,k,0) * conjugate(q). Factoring the sums changes rounding.
    a = w*i + x*F(0) + y*k - z*j
    b = w*j + y*F(0) + z*i - x*k
    c = w*k + z*F(0) + x*j - y*i
    d = w*F(0) - x*i - y*j - z*k
    return (d*(-x) + w*a + b*(-z) - c*(-y),
            d*(-y) + w*b + c*(-x) - a*(-z),
            d*(-z) + w*c + a*(-y) - b*(-x))


def _batch(height, material, zone, cell_x, cell_y, radius2, tier, zones, compiled):
    preset_ids, bands, resources, minima, maxima, upright = compiled
    seeds, tx, ty = pattern_tile()
    px, py = cell_x[:, None]*CELL, cell_y[:, None]*CELL
    point = np.arange(CELL*CELL)
    loc = (py + point//CELL) & 31, (px + point%CELL) & 31
    x, y = (px & -32).astype(F) + tx[loc], (py & -32).astype(F) + ty[loc]
    u, v = x*F(1/2048) + F(.5), y*F(1/2048) + F(.5)
    r0, state = _draw(seeds[loc] ^ cell_seed(cell_x, cell_y)[:, None])
    ok = ((x*x+y*y < radius2) & (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
          & ((r0 & 7) <= (2, 4, 7, 7)[tier]))
    x, y, u, v, r0, state = (a[ok] for a in (x, y, u, v, r0, state))
    r1, state = _draw(state)
    word = _nearest(zone, u, v)
    passed = ((r0 >> 5) & 127) <= (word & 127)
    zone_index = _zone_index(word, r0 & 31)
    if np.any(zone_index[passed] >= len(zones)):
        raise ValueError("Zone sample outside the active palette")
    slot = _material_index(_nearest(material, u, v), r1 & 255)
    preset = preset_ids[zone_index]
    species = bands[preset, slot, (r1 >> 8) & 65535]
    keep = passed & (species >= 0)
    x, y, u, v, state, species, preset = (a[keep] for a in (x, y, u, v, state, species, preset))
    yaw, state = _draw(state)
    scale, _ = _draw(state)
    z, up = _surface(height, u, v)
    right = _right(up, yaw)
    low, high = minima[preset, species], maxima[preset, species]
    records = np.zeros(len(species), RECORD)
    records["id"] = resources[species]
    values = records["v"]
    values[:, :3] = np.column_stack((x, y, z))
    values[:, 4:7] = np.column_stack(up)
    values[:, 8:11] = np.column_stack(right)
    # Mode 1 (upright swamp plants) never draws a yaw word. The third
    # random word thus becomes the scale roll instead of the fourth.
    fixed = upright[preset, species]
    if fixed.any():
        values[fixed, 4:7] = (0, 0, 1)
        values[fixed, 8:11] = (1, 0, 0)
        scale[fixed] = yaw[fixed]
    values[:, 3] = low.astype(float) + (high-low).astype(float) * (scale.astype(float)*2**-32)
    return species, records


def generate(height, material, zone, *, radius_m=680, density_tier=2, active_filter=3,
             zone_palette=(51, 53, 54), species_rules=SANDY_DEFAULT):
    """Generate the procedural prefix in species, cell and candidate order.

    For a generated scene pass rules_for(...) from generation_scatter_tables.
    Legacy five-field rows describe a single sandy/default preset.
    """
    for array, dtype in ((height, "<u2"), (material, "<u4"), (zone, "<u4")):
        if array.dtype != np.dtype(dtype) or array.ndim != 2 or not 2 <= min(array.shape) <= max(array.shape) <= 8192:
            raise ValueError(f"Expected a 2D {dtype} raster")
    if type(density_tier) is not int or density_tier not in range(4) or not 0 <= radius_m <= 1024:
        raise ValueError("Invalid density or radius")
    if not isinstance(species_rules, ScatterRules):
        if not 1 <= len(zone_palette) <= 32 or set(zone_palette) - {51, 53, 54}:
            raise ValueError("Supply scatter presets for this zone palette")
        if not 1 <= len(species_rules) <= 128:
            raise ValueError("Expected between 1 and 128 species")
        species = tuple((r[0], r[3] in (0, active_filter)) for r in species_rules)
        rows = tuple((*r, 3) for r in species_rules)
        species_rules = ScatterRules("sandy", tuple(zone_palette), active_filter, species,
                                     (rows,), (0,) * len(zone_palette))
    compiled = _compile(species_rules, zone_palette, active_filter)
    radius2 = F(radius_m)*F(radius_m)
    limit = math.ceil(radius_m/CELL + .5)
    axis = np.arange(-limit, limit+1, dtype=np.int32)
    # The early cell test is centred even though point enumeration uses
    # (cx*16, cy*16) as a corner. Preserve the asymmetry.
    gap2 = np.maximum(np.abs(axis)*CELL - CELL//2, 0)**2
    j, i = np.nonzero(gap2[:, None] + gap2 < radius2)
    if not len(i):
        return np.empty(0, RECORD)
    batches = [_batch(height, material, zone, axis[i[n:n+512]], axis[j[n:n+512]],
                      radius2, density_tier, zone_palette, compiled)
               for n in range(0, len(i), 512)]
    species, records = (np.concatenate(chunks) for chunks in zip(*batches))
    return records[np.argsort(species, kind="stable")]
