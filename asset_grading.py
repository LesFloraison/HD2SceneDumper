"""Reconstruct the build 25480438 per-asset linear color transforms."""

import math

# CPU property keys from asset_color_grading.shading_environment_mapping.
# Rows follow c0 in build_asset_color_grading_lut (0x27b2a9c61c3d46b7),
# two float4 registers per group. Material group 0 is an explicit bypass.
_GROUPS = (
    ("terrain1", 0x76651adf, 0x07504354, 0x75a0f2f5, 0x1281168f, 0xf34c7b6d, 0x4411dcc6, 0x6141909f),
    ("terrain1_sec", 0xb1336acf, 0xc0063344, 0xf96483b6, 0x511a4d96, 0x92c92676, 0x8c4c0f2b, 0x0b3ee31b),
    ("terrain2", 0x9863eb1a, 0xe956b291, 0xf0dfc433, 0x10b59510, 0x3991150e, 0x6ecfd655, 0x2dd340b6),
    ("terrain2_sec", 0x35987d46, 0x44ad24cd, 0x41112f77, 0x510fa4d5, 0xd8de366b, 0xee532084, 0x3553e526),
    ("terrain3", 0x439d9d72, 0x32a8c4f9, 0x9fe0572f, 0xd7ecc63b, 0x0498936d, 0xf35a1cad, 0x5bbc4444),
    ("terrain3_sec", 0x53dec6e7, 0x22eb9f6c, 0xa9811bcd, 0x540db263, 0x74ff1828, 0x45618ddb, 0xcf35553f),
    ("roads", 0x583ee339, 0x290bbab2, 0xa1a058f8, 0x84062ba9, 0x49b4ce88, 0xb6caeacc, 0x5497ca47),
    ("roads_sec", 0x8e4e0f65, 0xff7b56ee, 0x88f5ef74, 0xeb5d9ec7, 0x86020c81, 0xa7231696, 0x689b9f44),
    ("rocks", 0x648a6665, 0x15bf3fee, 0x0c3315a8, 0x91036595, 0x6bea396c, 0x2b8c08ef, 0xb5b52d1d),
    ("rocks_sec", 0xeb988e6a, 0x9aadd7e1, 0xf776211e, 0x836784f0, 0x146a6f0b, 0xecd46103, 0x1c151ad7),
    ("leaves", 0xb0b5277c, 0xc1807ef7, 0x58de7c2f, 0xb922b2ad, 0xa7bfc9b9, 0xad0e9fb9, 0xa79fa676),
    ("leaves2", 0x9a660082, 0xeb535909, 0xf5ebf9ba, 0x9b76322a, 0x954d04c4, 0xc5fcb7d5, 0x7b3305cb),
    ("leaves3", 0x493c3525, 0x38096cae, 0x7cb24f4a, 0x31715499, 0x015ded95, 0xd3772873, 0x16185050),
    ("trunks", 0x708e672e, 0x01bb3ea5, 0x85482dd2, 0x84e4b9a6, 0x47ad50d9, 0xc4342dd1, 0xa1d702ab),
    ("grass", 0x5a0e36d6, 0x2b3b6f5d, 0x37c50760, 0x2040c65e, 0xfab8e848, 0xa5ed6a47, 0xe77356aa),
    ("grass2", 0xb42c035a, 0xc5195ad1, 0xaf71fe51, 0xb20e717c, 0xf851f71d, 0xd804ed83, 0x959ed325),
    ("grass3", 0x12b2daf9, 0x63878372, 0x90a876da, 0x9355a7b0, 0xa27d632f, 0x424134db, 0xc262e6f5),
    ("bushes", 0x7fa43302, 0x0e916a89, 0x3542eea2, 0xd84f14bd, 0xacda66ab, 0x7466ec6c, 0x157fc696),
    ("bushes2", 0xcc908477, 0xbda5ddfc, 0x392feb3a, 0x8efcc996, 0x037508d7, 0x5961f7d5, 0x9a899202),
    ("moss", 0x7538ecd7, 0x040db55c, 0xaeed1426, 0x6e484e50, 0xb1ecc616, 0x3c4b482a, 0x5a4b1110),
    ("moss_sec", 0xeeebcf97, 0x9fde961c, 0x2e027ae1, 0x511a878f, 0x622f9a1d, 0xf2ed155f, 0xd5456f85),
    ("pebbles", 0x2f575c61, 0x5e6205ea, 0xea454b09, 0xdbf5d796, 0xe09b1607, 0x4f57306f, 0xa64441a6),
    ("pebbles2", 0x71f44497, 0x00c11d1c, 0xeb569b7c, 0xcc6892f1, 0x7420b96c, 0x5746145f, 0x88c3c98e),
    ("vista", 0x39aa9da3, 0x489fc428, 0xdea166a0, 0x44d4a31a, 0x72047512, 0x041ac367, 0x4618cce6),
    ("generic_rock", 0x14cb6f55, 0x65fe36de, 0xe538f0c6, 0xe90ae4a8, 0x748b873f, 0x37711e75, 0x5a578971),
)
_FIELDS = ("hue", "saturation", "value", "contrast", "contrast_midpoint")
BINDINGS = {"asset_grade_enabled": (0x1898dd3a,)}
for _name, _rgb, _w, *_keys in _GROUPS:
    BINDINGS["asset_grade_color_" + _name] = (_rgb, _w)
    for _field, _key in zip(_FIELDS, _keys):
        BINDINGS[f"asset_grade_{_field}_{_name}"] = (_key,)


def _scalar(v):
    return type(v) in (int, float) and math.isfinite(v)


def matrix(values, index):
    """Four rows for [linear R, G, B, 1] times the game's affine LUT."""
    if type(index) is not int or not 1 <= index <= len(_GROUPS):
        return None
    name = _GROUPS[index-1][0]
    color = values.get("asset_grade_color_" + name)
    # SettingType_VectorScalar preserves a separate scalar in the capture.
    # For 25480438, both the shader library's binding table and DXBC RDEF
    # specify 12 bytes of color per group. The next 4 hold hue, not color.w.
    # See docs/asset_grading.md for offsets and original shader checks.
    if (not isinstance(color, list) or len(color) != 4
            or not all(_scalar(v) and 0 <= v <= 1 for v in color[:3])
            or not _scalar(color[3]) or color[3] < 0):
        return None
    params = [values.get(f"asset_grade_{k}_{name}") for k in _FIELDS]
    if not all(_scalar(x) for x in params):
        return None
    hue, sat, value, contrast, mid = params
    if not (abs(hue) <= 1 and 0 <= sat <= 2 and 0 <= value <= 4 and 0 <= contrast <= 4 and 0 <= mid <= 1):
        return None

    # The compute shader rotates about the neutral axis, expands the upper
    # half of the saturation slider 3x, then applies contrast and RGB gain.
    theta = math.tau * hue
    c, s = math.cos(theta), math.sin(theta) / math.sqrt(3)
    a = (1-c)/3
    basis = (c+a, a+s, a-s)
    sat = sat + 2*max(0., sat-1)
    gain = [v*value for v in color[:3]]
    rows = []
    for i in range(3):
        row = basis[-i:] + basis[:-i]
        gray = sum(v*w for v, w in zip(row, (.3086, .6094, .082)))
        rows.append([(gray + sat*(x-gray))*contrast*g for x, g in zip(row, gain)])
    rows.append([.5*(1-contrast)*max(.001, mid)*g for g in gain])
    return rows


def mesh_grades(report):
    """Resolve the one enabled main-world component for the verified LUT layout."""
    env = report.get("environment") or {}
    if str(report.get("build")) != "25480438":
        return {}
    if env.get("source") != "main_world_shading_environment" and not (
            env.get("source") == "planet_settings" and env.get("asset_grading_entity")):
        return {}
    rows = env.get("components", {}).get("asset_color_grading")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return {}
    values = rows[0].get("values")
    if not isinstance(values, dict) or values.get("asset_grade_enabled") is not True:
        return {}
    return {i: m for i in range(1, len(_GROUPS)+1) if (m := matrix(values, i)) is not None}


def bind_grade(target, grades, extra, secondary=None):
    """Read group IDs from the final material after any mission overrides."""
    if not grades:
        return
    ids = []
    for key in ("grading_group_id", secondary) if secondary else ("grading_group_id",):
        v = extra.get(key)
        if not isinstance(v, list) or len(v) != 1 or not _scalar(v[0]) or v[0] != int(v[0]):
            return
        ids.append(int(v[0]))
    if any(ids) and all(i == 0 or i in grades for i in ids):
        target.update(color_grade=[grades.get(i, []) for i in ids], asset_grade_groups=ids)


def terrain_grades(terrain, report):
    """Attach only complete grading triplets to verified ground blend layers."""
    matrices = mesh_grades(report)
    if not matrices or not report.get("terrain_blend", {}).get("enabled"):
        return
    applied = {}
    for layer in terrain["layers"]:
        slot = str(layer["slot"])
        item = report["terrain_materials"][slot]
        if not (item.get("verified") and layer.get("tiling_verified") and layer.get("blend_mode") in (0, 1)):
            continue
        shading = item.get("shading", {})
        ids = [shading.get("grading_group_id"+suffix) for suffix in ("", "_secondary_color", "_masked_details")]
        if not any(ids) or any(type(i) is not int for i in ids):
            continue
        grades = [matrices.get(i) if i else [] for i in ids]
        if None in grades:
            continue
        # GroundBlend samples the original displacement .ba and grades the
        # final linear albedo after UV blending. Never bake into shared PNGs.
        layer["color_grade"] = grades
        applied[slot] = ids
    if applied:
        rows = report["environment"]["components"]["asset_color_grading"]
        report["terrain_shading"].update(asset_color_grading_applied=True, asset_grade_entity=rows[0]["entity"],
                                         asset_grade_groups=applied, live_gpu_lut_verified=False)
