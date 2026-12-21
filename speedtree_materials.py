"""Decode near-mesh foliage materials for the build 25480438 shader families."""

from functools import cache
import json
import math
from pathlib import Path

import numpy as np


@cache
def _families():
    # The GLB exposes the child ID but not the parent shader. Index *all*
    # children of supported programs, including planet replacement materials.
    data = json.loads(Path(__file__).with_name("foliage_materials.json").read_bytes())
    if data["build"] != "25480438":
        raise ValueError("Unexpected foliage material catalogue version")
    result = {}
    for parent, row in data["parents"].items():
        for material in row["materials"]:
            if material in result:
                raise ValueError(f"Ambiguous foliage material {material}")
            result[material] = (row["family"], parent)
    return result


def material_family(material_id):
    return _families().get(material_id, (None, None))[0]


_SNOW = "0x073c15ebb30e0ebc"  # PS 0x8ac281ea, no atlas or SRASM
_WORLD_MASK = {"0xc7ca726ae72f5218", "0xe183904a20a75a0d", "0xa9effeb4ea1cd335", "0xd6d188bbd5e536d0"}


def prepare_snow_scatter(source, cfg, cache, report):
    from snow_resources import resolve_snow

    report["snow_scatter_instances"] = 0
    confirmed = {v.get("projector") for v in report.get("terrain_materials", {}).values() if v.get("verified")}
    snow = resolve_snow(source, cfg["game"], cfg["filediver"], cache, confirmed=confirmed)
    if snow:
        report["snow_resources"] = {k: snow[k] for k in
                                    ("control_entity", "resource_entity", "texture", "shader")}
    return snow


def _snow_params(extra):
    fields = ("snow_index", "snow_tiling", "snow_normal_intensity")
    for key in fields:
        v = extra.get(key)
        if not isinstance(v, list) or len(v) != 1 or type(v[0]) not in (int, float):
            return None
    layer, tiling, intensity = (extra[k][0] for k in fields)
    if layer not in range(4) or not 0 < tiling < 256 or not 0 <= intensity <= 1:
        return None
    return dict(layer=int(layer), tiling=tiling, intensity=intensity)


def bind_snow_scatter(item, snow, count, report):
    """Bind only the snow-set material, using its own shader parameters."""
    import hashlib
    import json

    bound = False
    for rec in item["materials"]:
        if not snow or "snow_params" not in rec or rec.get("source") != "constant":
            continue
        params = rec.pop("snow_params")
        rec.update(source="snow_scatter", approximate=True,
                   snow_scatter=dict(**params, **snow["shader"], glints=snow["glints"],
                                     pnrb=snow["pnrb"][params["layer"]]))
        rec.pop("key", None)
        rec["key"] = "M_" + hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()[:24]
        bound = True
    if bound:
        report["snow_scatter_instances"] += count


def _orm(pixels, strength, *, unit=False):
    """Undo Filediver's interpretation of SRASM alpha as metallic."""
    # Filediver v0.7.74 stores the original B, G, A bytes as R, G, B.
    data = np.empty((*pixels.shape[:2], 4), dtype=np.uint8)
    data[:, :, 0] = pixels[:, :, 0]
    # The native G-buffer reserves the bottom 4.5% of the roughness range.
    data[:, :, 1] = np.rint(pixels[:, :, 1] * .955 + 255 * .045).astype(np.uint8)
    data[:, :, 2] = 0
    if unit:
        # Unit foliage (including destructible trees) reads the full alpha.
        # Its fractional low-bit term only contributes to normal_pull_up.
        subsurface = pixels[:, :, 2] * (strength / 255.)
        subsurface[subsurface <= .01] = 0
    else:
        subsurface = (pixels[:, :, 2] >> 2) * (strength / 63.)
    data[:, :, 3] = np.rint(255 * np.clip(subsurface, 0, 1)).astype(np.uint8)
    return data


def _normal(pixels, intensity, flip_x):
    """Decode the source hemispherical octahedral map into UE tangent normals."""
    # Filediver preserves R and inverts G. The game's XY after the inverse
    # 45-degree rotation are therefore (R-G, R+G-1) in Filediver UNORM.
    rg = pixels[:, :, :2].astype(np.float32) / 255
    x, y = rg[:, :, 0] - rg[:, :, 1], rg[:, :, 0] + rg[:, :, 1] - 1
    z = np.maximum(0, 1 - np.abs(x) - np.abs(y))
    # Only the scatter foliage shader negates local X before the TBN transform.
    xyz = np.stack(((-intensity if flip_x else intensity) * x, intensity * y, z), axis=2)
    length = np.linalg.norm(xyz, axis=2, keepdims=True)
    xyz /= np.maximum(length, 1e-8)
    xyz[:, :, 2] = np.where(length[:, :, 0] > 1e-8, xyz[:, :, 2], 1)
    return np.rint(np.clip(xyz * 127.5 + 127.5, 0, 255)).astype(np.uint8)


def _strength(extra, key):
    values = extra.get(key, [1])
    if (isinstance(values, list) and len(values) == 1 and type(values[0]) in (int, float)
            and math.isfinite(values[0]) and values[0] >= 0):
        return values[0]
    return None


def _height_tint(extra):
    bottom, top = (extra.get(k) for k in ("bottom_color_tint", "top_color_tint"))
    if bottom == top == [1, 1, 1]:
        return None
    for color in (bottom, top):
        if (not isinstance(color, list) or len(color) != 3 or
                not all(type(c) in (float, int) and math.isfinite(c) and 0 <= c <= 1 for c in color)):
            return None
    if "up_fade_distance" in extra and "up_fade_curve" in extra:
        distance, curve = (_strength(extra, k) for k in ("up_fade_distance", "up_fade_curve"))
        if distance is not None and curve:
            return dict(bottom=bottom, top=top, distance_m=distance, curve=curve)
    return None


def apply_speedtree(model, rec, extra, directory, *, grades=None, decoded_maps=None):
    """Decode the final shader after redirects and before computing the UE key."""
    from glb import write_png
    from asset_grading import bind_grade
    from terrain_materials import _resource

    name = extra.get("filediver_material_name")
    if not isinstance(name, str) or not name:
        return False
    material = _resource(name)
    if material == _SNOW and rec.get("source") == "constant":
        params = _snow_params(extra)
        if params:
            # The per-mission resources are resolved separately from the GLB.
            rec["snow_params"] = params
        return False
    family, parent = _families().get(material, (None, None))
    if family is None or not rec.get("normal") or not rec.get("orm") or not rec.get("ao"):
        return False
    if not all(type(extra.get(k)) is int and extra[k] >= 0 for k in ("tex1", "tex2")):
        return False
    strength = _strength(extra, "ss_intensity_mult")
    intensity = _strength(extra, "normal_intensity")
    if strength is None or intensity is None or extra.get("normal_pull_up", [0]) != [0]:
        return False
    unit = family == "unit"
    # Input paths are content-addressed *after* texture redirects. Reuse
    # only decoded maps within this job, never the per-material LUT binding.
    key = (rec["normal"], rec["orm"], family, strength, intensity)
    maps = decoded_maps.get(key) if decoded_maps is not None else None
    if maps is None:
        normal = model._read_image(extra["tex1"])
        orm = model._read_image(extra["tex2"])
        if any(a.ndim != 3 or a.shape[2] < 3 or a.dtype != np.uint8 for a in (normal, orm)):
            return False
        packed = _orm(orm, strength, unit=unit)
        decoded = _normal(normal, intensity, family in ("scatter", "scatter_dual"))
        maps = write_png(packed, directory), write_png(decoded, directory), bool(np.any(packed[:, :, 3]))
        if decoded_maps is not None:
            decoded_maps[key] = maps
    rec.update(orm=maps[0], normal=maps[1],
               metallic=0, source="unit_srasm" if unit else "speedtree_srasm",
               srasm_family=family, approximate=True)
    # The scatter PS declares the trunk parameter but normally doesn't read it.
    dual = family in ("bush", "scatter_dual")
    bind_grade(rec, grades, extra, "grading_group_id_trunk" if dual else None)
    if parent in _WORLD_MASK:
        rec["main_world_grade_only"] = True
    # The height tint follows the LUT and also applies to group-zero assets.
    if family in ("bush", "scatter", "scatter_dual") and (tint := _height_tint(extra)):
        rec["foliage_height_tint"] = tint
    if family != "pebble" and rec.get("two_sided") and maps[2]:
        rec["foliage_ss"] = True
    return True
