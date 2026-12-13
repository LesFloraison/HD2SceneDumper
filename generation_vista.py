"""Op 53 height samples for the flat centre of the sandy vista in build 25480438."""
from itertools import product
import struct

import numpy as np

from decal_bindings import _levels, _pose, _u32
from generation_entities import vista_units
from generation_height import _extract
from stingray_hash import id_string64


_CENTER = id_string64("g_center") >> 32


def _flat_center(unit, transform):
    """Bound the visible floor in world space using the authored mesh and bind transform."""
    if len(unit) < 116 or _u32(unit, 0x2c) != 10800438:
        raise ValueError("Unknown vista unit version")
    joints, meshes = _u32(unit, 0x34), _u32(unit, 0x64)
    n, m = _u32(unit, joints), _u32(unit, meshes)
    if (min(joints, meshes) < 116 or joints+16+136*n > len(unit)
            or meshes+4+8*m > len(unit)):
        raise ValueError("Invalid vista unit")
    for i in range(m):
        if _u32(unit, meshes+4+4*(m+i)) != _CENTER:
            continue
        offset = meshes + _u32(unit, meshes+4+4*i) + 8
        node = _u32(unit, offset+36)
        if (node >= n or _u32(unit, offset+32) != _CENTER
                or _u32(unit, joints+16+132*n+4*node) != _CENTER):
            raise ValueError("Inconsistent vista node")
        matrix = np.frombuffer(unit, "<f4", count=16, offset=joints+16+64*(n+node)).reshape(4, 4)
        low, high = np.asarray(struct.unpack_from("<6f", unit, offset)).reshape(2, 3)
        corners = np.array([(*xyz, 1) for xyz in product(*zip(low, high))])
        world = corners @ matrix @ transform
        if not np.isfinite(world).all() or not np.allclose(world[:, 3], 1):
            raise ValueError("Invalid vista centre pose")
        # A separate, smaller centre mesh is used by the decorative ring.
        # The desert floor must span the whole footprint plus the cubic taps.
        radius = 1024 + 2*40000/2048
        if np.any(world[:, :2].min(0) > -radius) or np.any(world[:, :2].max(0) < radius):
            continue
        depth = np.rint((world[:, 2]/20000 + .5)*65535)
        if not (0 <= depth[0] <= 65535 and np.all(depth == depth[0])):
            raise ValueError("Nonuniform vista floor requires full orthographic projection")
        return int(depth[0])
    return None


def vista_parameters(config, fields, row, settings):
    """Resolve the seeded prefab, project its centre and read both blend radii."""
    variant, _, _ = config.selection(fields)
    if not variant.u64(0x18):
        return None
    key = f"0x{variant.u64(0x18):016x}"
    raw = _levels({key}, settings)[key]
    poses = [(int(u["hash"], 16), _pose(u["pose"])) for u in vista_units(raw, row["seed"])
             if u["pose"][12:14] == [0., 0.]]
    units = _extract({k for k, _ in poses}, "unit", settings)
    samples = [z for k, t in poses if (z := _flat_center(units[k][".main"], t)) is not None]
    if len(samples) != 1:
        raise ValueError("Expected one flat sandy vista floor")
    table, = config.records("generation_settings")
    radius = row["parameters"]["world"] * .5
    start = table.f32(8)*radius
    return start, table.f32(12)*radius-start, samples[0]
