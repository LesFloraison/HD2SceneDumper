"""Static SpeedTree atlas decoding for shaders verified in local missions."""

import numpy as np


# Group by matching pixel shader bytecode, not resource names or sampler names.
# In particular the spore cluster uses the bush PS despite "scatter" in its name.
_SCATTER = {  # PS 0xd622685d
    "0xc0805d208adddec5", "0x932a529f69533fd2", "0x6bce0ae1de964e30", "0xf69a0c572abbf487",
    "0xf61dd4a7a918d02c", "0xfe4a470826cdbd65",  # grassland bush atlas and bark
    "0x538664a93823ec62", "0x777989c6378ab295",  # dry branches, ground clovers
    "0xf5332944fc830c00", "0x45efda5a903e6e8e",  # red grass, primordial coral
    "0x5d9cea2ac2211853",  # bug cluster
    "0xe5f466a93294a7af", "0x64ff7b1551df0566", "0x046e7e3888621796",  # snowy berry, pine and bark
    "0xc102e8e1a4e4e0e2", "0x9b46d04b61985737",  # snowy branches and frozen flowers
    # Planet replacements with the same compiled pixel program (25480438).
    "0x03fb5f5c896cc7df", "0x253c85b9eb5e91d9", "0x25cbc71839494daf", "0x26ff7cdeba76a685",
    "0x54fc9998414603c4", "0x8db54fb5902cdfb6", "0x98431909d906dafa", "0x9c941e7b6f6a01e7",
    "0xa1515ade8de0763e", "0xd6f5bd4bd8f0c29c", "0xe6282fbe4a963406", "0xef62d5b9c3425e54",
    "0xf1e3f8ee45d13c8d",
}
_BUSH = {
    # PS 0xcd8099aa
    "0x1fa306b6eec6f68f", "0x1717af61077dedfd",  # heather and pine atlases
    "0xe2fe87c6bae113a1", "0x6163ebc13383a1fa",  # spore cluster, bug goo
    "0x179805dda1288663", "0x3551065a732c93f5", "0x03de26d406621a87",  # colony plastic bush and bark
    "0x0caf1613f0cc08a2", "0x2560068e8e857530", "0x2e0751fc2b61db94", "0x468d8a7b81a82498",
    "0x47023938afb6a23c", "0x681bfe78ace6ae80", "0xc8e4b34939881dda", "0xe4367a00150da604",
    # PS 0xa6fcf827
    "0x6a455be89d1f98b4", "0x2875c594059a0cec",  # heather and pine bark
    "0x1c055875571e3a7f", "0x8dba0300c14352fe", "0x90cccfe57ae80066", "0xd38610c33f30236e",
    "0xe3f1badca1b8d970", "0xed5b3d0b126c1c16",
}
_PEBBLE = {  # PS 0x0802c350
    "0xa475eab91492a3eb", "0x2175d89f335fad99", "0x78ad54fd30d7f4ae", "0x550d6bd70fd1c9f8",
}
_SNOW = "0x073c15ebb30e0ebc"  # PS 0x8ac281ea, no atlas or SRASM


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


def _orm(pixels, strength):
    """Undo Filediver's interpretation of SRASM alpha as metallic."""
    # Filediver v0.7.74 stores the original B, G, A bytes as R, G, B.
    # The shader uses the upper six alpha bits for subsurface intensity.
    data = np.empty((*pixels.shape[:2], 4), dtype=np.uint8)
    data[:, :, :2] = pixels[:, :, :2]
    data[:, :, 2] = 0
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


def apply_speedtree(model, rec, extra, directory, *, grades=None):
    """Patch a verified GLB SpeedTree material before computing the UE key."""
    from glb import write_png
    from asset_grading import bind_grade
    from terrain_materials import _resource

    name = extra.get("filediver_material_name")
    if not name:
        return False
    material = _resource(name)
    if material == _SNOW and rec.get("source") == "constant":
        params = _snow_params(extra)
        if params:
            # The per-mission resources are resolved separately from the GLB.
            rec["snow_params"] = params
        return False
    if (material not in _SCATTER | _BUSH | _PEBBLE or
            not rec.get("normal") or not rec.get("orm") or not rec.get("ao")):
        return False
    if not all(type(extra.get(k)) is int for k in ("tex1", "tex2")):
        return False
    if extra.get("normal_pull_up", [0]) != [0]:
        return False
    strength = extra.get("ss_intensity_mult", [1])[0]
    intensity = extra.get("normal_intensity", [1])[0]
    normal = model._read_image(extra["tex1"])
    orm = model._read_image(extra["tex2"])
    if any(a.ndim != 3 or a.shape[2] < 3 or a.dtype != np.uint8 for a in (normal, orm)):
        return False
    packed = _orm(orm, strength)
    decoded = _normal(normal, intensity, material in _SCATTER)
    rec.update(orm=write_png(packed, directory), normal=write_png(decoded, directory),
               metallic=0, source="speedtree_srasm", approximate=True)
    bind_grade(rec, grades, extra, "grading_group_id_trunk" if material in _BUSH else None)
    if material not in _PEBBLE and rec.get("two_sided") and np.any(packed[:, :, 3]):
        rec["foliage_ss"] = True
    return True
