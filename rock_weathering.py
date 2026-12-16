"""Bind rock and log weathering for build 25480438."""

from pathlib import Path

from asset_grading import bind_grade


def _vector(value, size, low=0, high=32):
    return (isinstance(value, list) and len(value) == size
            and all(type(x) in (int, float) and low <= x <= high for x in value))


def _file(value):
    if isinstance(value, Path):
        value = str(value)
    return value if isinstance(value, str) and value.strip() and "\0" not in value else None


def _dirt(params):
    # PS 0x5a5677966cb2bc29 indices 3, 5. Gradient endpoints can both be negative
    # or in descending order. dirt_intensity and dirt_sharpness are unused.
    dirt = {}
    for key in ("dirt_ao", "dirt_ao_sharpness", "dirt_detail_ao", "dirt_detail_sharpness",
                "dirt_detail_mask", "weathering_on_dirt_amount", "dirt_roughness",
                "dirt_roughness_blend", "dirt_metallic"):
        if not _vector(params.get(key), 1):
            return None
        dirt[key] = params[key][0]
    for key in ("gradient_dirt_minheight", "gradient_dirt_maxheight", "bottom_dirt_value", "top_dirt_value"):
        if not _vector(params.get(key), 1, -4096, 4096):
            return None
        dirt[key] = params[key][0]
    if (dirt["gradient_dirt_minheight"] == dirt["gradient_dirt_maxheight"]
            and dirt["bottom_dirt_value"] != dirt["top_dirt_value"]):
        return None
    if not _vector(params.get("dirt_color"), 3):
        return None
    dirt["color"] = params["dirt_color"]
    return dirt


def bind_rock_detail(layer, params):
    """Dirt, local base-color tint and cover fade have independent heights."""
    dirt = _dirt(params)
    if dirt:
        layer["dirt"] = dirt
    bottom, top = params.get("bottom_color_tint"), params.get("top_color_tint")
    distance, curve = params.get("up_fade_distance"), params.get("up_fade_curve")
    if (_vector(bottom, 3) and _vector(top, 3) and (bottom != [1]*3 or top != [1]*3)
            and _vector(distance, 1, 0, 4096) and _vector(curve, 1)):
        layer["height_tint"] = dict(bottom=bottom, top=top, distance=distance[0], curve=curve[0])
    if "pnrb" in layer:
        height, power = params.get("weathering_height"), params.get("weathering_height_curve")
        if _vector(height, 1, 0, 4096) and _vector(power, 1):
            layer.update(height=height[0], height_curve=power[0])


def bind_rock(data, params, textures, grades, zone):
    """Mutate a single rock job before computing its material key.

    The caller resolves the final material and both redirected texture paths.
    Zone data is optional. Never substitute global platform coverage, a raw
    zone index or a snow slice for the rock shader's local parameters.
    """
    if "vista" in data or not isinstance(params, dict) or not _vector(params.get("weathering_variant"), 1):
        return "unsupported_variant"
    if params["weathering_variant"] == [1] or "pnrb" in data.get("cover", {}):
        return "snow"
    if params["weathering_variant"] != [0]:
        return "unsupported_variant"

    bind_grade(data, grades, params, "grading_secondary_group_id")
    cover = {"kind": "weathering"}
    for name in ("coverage", "coverage_multiplier", "ao_amount", "ao_cutoff", "tiling",
                 "thickness", "normal_mult", "height", "height_curve"):
        v = params.get("weathering_" + name)
        if not _vector(v, 1, 0, 4096 if name == "height" else 32):
            return "invalid_parameters"
        cover[name] = v[0]
    if not cover["tiling"]:
        return "invalid_parameters"
    if (cover["coverage_multiplier"] and isinstance(zone, dict)
            and isinstance(zone.get("channels"), (list, tuple)) and "g" in zone["channels"]
            and (path := _file(zone.get("path")))):
        cover.update(zone=path, zone_inferred=bool(zone.get("inferred")))

    sources = textures if isinstance(textures, dict) else {}
    albedo = _file(sources.get("weathering_albedo"))
    nar = _file(sources.get("weathering_nar"))
    if not albedo or not nar:
        # The dirt term precedes the optional coverage texture lookup.
        bind_rock_detail(data, params)
        return "missing_textures"
    cover.update(albedo=albedo, nar=nar)
    bind_rock_detail(cover, params)
    group = params.get("grading_group_id_weathering")
    if _vector(group, 1, 0, 25) and group[0] == int(group[0]):
        cover["grading_group_id"] = int(group[0])
        bind_grade(cover, grades, {"grading_group_id": group})
    data["cover"] = cover
    return "bound"
