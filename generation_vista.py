"""Op 53 vista height projection in build 25480438."""
from itertools import product
import json
from pathlib import Path
import struct

import numpy as np

from decal_bindings import _levels, _u32
from generation_entities import vista_poses
from generation_height import _extract
from stingray_hash import id_string64


_CENTER = id_string64("g_center") >> 32
_WATER = "core/stingray_renderer/shading_environment_components/water_surface"
_RADIUS = 1024 + 2*40000/2048  # Full map plus two cubic lookup taps.


def vista_water_height(config, fields, settings):
    """An unset region override leaves the planet's Water Surface entity intact."""
    # +13D37F6..+13D385F only writes vista_water_height for non-FLT_MAX values.
    level = config.region(fields).f32(0x48)
    if level == float(np.finfo(np.float32).max):
        key = config.planet(fields["planet_settings"]).u64(0x368)
        doc = json.loads(_extract({key}, "entity", settings)[key][".json"])
        rows = [component["data"] for info in doc["infos"] for component in info["components"]
                if component.get("categories") == ["shading_environment", "water_surface"]]
        if len(rows) != 1 or rows[0]["0x8e63db56"]["data"].rstrip("\0") != _WATER:
            raise ValueError("Missing or ambiguous Water Surface entity")
        prop = rows[0]["0x3e55a6b4"]
        if (prop["shader_name"], prop["shader_index"], prop["type"]) != (
                "vista_water_height", 0, "SettingType_F32"):
            raise ValueError("Unexpected vista water property")
        level = prop["data"]
    if type(level) not in (int, float) or not np.isfinite(level):
        raise ValueError("Invalid vista water height")
    return float(np.float32(level))


def _vista_depth(floor, water):
    # clear_vista_heightmap initializes the R16 target before the mesh depth test.
    z = np.float32(water)*np.float32(.00005) + np.float32(.5)
    return max(floor, round(float(np.clip(z, 0, 1))*65535))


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
        # The floor must span the whole footprint plus the cubic taps.
        if np.any(world[:, :2].min(0) > -_RADIUS) or np.any(world[:, :2].max(0) < _RADIUS):
            continue
        depth = np.rint((world[:, 2]/20000 + .5)*65535)
        if not (0 <= depth[0] <= 65535 and np.all(depth == depth[0])):
            return None
        return int(depth[0])
    return None


def _vista_triangles(model, transform, depth):
    """Bound the opaque triangles that can contribute to the sampled depth."""
    seen = False
    for _, part, matrix in model.parts("unit"):
        seen = True
        # Do not project the full quads of masked foliage as solid ground.
        if "material" in part and model.doc["materials"][part["material"]].get("alphaMode", "OPAQUE") != "OPAQUE":
            continue
        positions = model.array(part["attributes"]["POSITION"])
        xyz = positions @ matrix[:3, :3].T + matrix[:3, 3]
        xyz[:, 1] *= -1  # Undo GLB reader's UE reflection before the level transform.
        xyz = xyz @ transform[:3, :3] + transform[3, :3]
        if "indices" in part:
            xyz = xyz[model.array(part["indices"]).ravel()]
        triangles = xyz.reshape(-1, 3, 3)
        if not len(triangles) or not np.isfinite(triangles).all():
            raise ValueError("Invalid vista geometry")
        # Include crossing triangles even when all three vertices lie outside.
        xy = triangles[:, :, :2]
        hit = (xy.min(1) <= _RADIUS).all(1) & (xy.max(1) >= -_RADIUS).all(1)
        hit &= (triangles[:, :, 2].max(1)/20000 + .5)*65535 >= depth
        if hit.any():
            yield np.asarray(triangles[hit], dtype="<f4")
    if not seen:
        raise ValueError("Missing vista geometry")


def _projected_meshes(poses, settings, depth):
    from assets import resolve_assets
    from glb import Model

    cache = Path(__file__).resolve().parent / ".cache" / "models"
    ids = {f"0x{k:016x}" for k, _ in poses}
    models = resolve_assets(ids, set(), settings["game"], settings["filediver"], cache)
    parts = []
    for key, matrix in poses:
        path = models.get(("unit", f"0x{key:016x}"))
        if not path:
            raise ValueError(f"Missing vista model 0x{key:016x}")
        parts.extend(_vista_triangles(Model(path), matrix, depth))
    return np.concatenate(parts) if parts else None


def vista_parameters(config, fields, row, settings):
    """Resolve the seeded prefab, project its centre and read both blend radii."""
    variant, _, _ = config.selection(fields)
    if not variant.u64(0x18):
        return None
    key = f"0x{variant.u64(0x18):016x}"
    raw = _levels({key}, settings)[key]
    all_poses = list(vista_poses(raw, row["seed"], settings, config, fields))
    if not all_poses:
        raise ValueError(f"Missing vista geometry for {key}")
    poses = [(k, t) for k, t in all_poses if not t[3, :2].any()]
    units = _extract({k for k, _ in poses}, "unit", settings)
    samples = [z for k, t in poses if (z := _flat_center(units[k][".main"], t)) is not None]
    water = vista_water_height(config, fields, settings)
    depth = _vista_depth(max(samples, default=0), water)
    triangles = None if len(samples) == 1 else _projected_meshes(all_poses, settings, depth)
    table, = config.records("generation_settings")
    radius = row["parameters"]["world"] * .5
    start = table.f32(8)*radius
    result = start, table.f32(12)*radius-start, depth
    return (*result, triangles) if triangles is not None else result
