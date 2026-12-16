"""Bind the terrain cover, snow and optional measured surface inputs."""
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess

from PIL import Image

from asset_grading import mesh_grades
from snow_zone import infer_zone
from terrain_materials import COVERING_PROGRAMS, SNOW_BLEND_PROGRAM, _cache_version, _textures


_PARAMS = ("snow_amount", "snow_per_zone_disabling", "snow_normal_mask",
           "snow_mask_tile", "snow_mask", "snow_mask_depth", "snow_mask_hardness",
           "snow_from_top", "snow_hardness_top", "snow_from_bottom", "snow_hardness_bottom")
_ERRORS = (KeyError, TypeError, ValueError, IndexError, AttributeError, OSError,
           struct.error, subprocess.SubprocessError, OverflowError)


def _scalar(value, lo=0, hi=1):
    return type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi


def _copy(path, folder):
    path = Path(path)
    target = folder / (hashlib.sha256(path.read_bytes()).hexdigest()[:32]+".png")
    if not target.exists():
        shutil.copyfile(path, target)
    return str(target)


def _snapshot_map(source, folder, kind, row):
    """Explicit linear PNGs use HD2 world metres, origin at the map centre, +Y at top."""
    if not isinstance(row, dict) or row.get("row_zero") != "+Y":
        raise ValueError("missing +Y registration")
    path = (source / row["file"]).resolve()
    if not path.is_relative_to(source.resolve()) or path.suffix.lower() != ".png":
        raise ValueError("mask must be a PNG in the capture")
    extent, center = row["world_extent_m"], row["center_xy_m"]
    if (not _scalar(extent, .01, 2048) or not isinstance(center, list) or len(center) != 2
            or not all(_scalar(n, -2048, 2048) for n in center)):
        raise ValueError("invalid mask registration")
    with Image.open(path) as im:
        if (im.format != "PNG" or im.mode not in ("L", "RGB", "RGBA")
                or not 2 <= im.width == im.height <= 8192):
            raise ValueError("unsupported mask format")
        if kind == "zone" and (im.mode == "L" or extent != 2048 or center != [0, 0]):
            raise ValueError("zone texture must include G and span the world")
        channels = list(im.mode.lower()) if kind == "zone" else ["r"]
        im.verify()
    result = dict(path=_copy(path, folder), channels=channels, inferred=False,
                  world_extent_m=extent, center_xy_m=center)
    if kind == "terrain_trample":
        # Per-draw material_index addresses trample_min_max_buf. It is not
        # the layer ID, nor can a default depth range be inferred from snow.
        bounds = row.get("min_max_by_material", {})
        if not isinstance(bounds, dict) or not bounds or not all(
                isinstance(k, str) and k in map(str, range(1, 32))
                and isinstance(v, list) and len(v) == 2 and all(_scalar(x) for x in v)
                and v[0] <= v[1] for k, v in bounds.items()):
            raise ValueError("missing or invalid trample_min_max_buf")
        result["min_max_by_material"] = bounds
    return result


def _surface_maps(source, folder, cfg, terrain, info):
    supplied = terrain.get("terrain_weather_masks", {})
    maps = {}
    for name in ("zone", "terrain_trample", "wetness", "puddles", "snow_melt"):
        entry = info["masks"][name] = {}
        if isinstance(supplied, dict) and name in supplied:
            try:
                maps[name] = _snapshot_map(source, folder, name, supplied[name])
                entry.update(status="supplied", **maps[name])
                continue
            except _ERRORS as exc:
                entry["rejected"] = str(exc)
        if name == "zone":
            try:
                maps[name] = infer_zone(source, folder, cfg, terrain, entry)
                entry["status"] = "inferred"
                continue
            except _ERRORS as exc:
                entry["reason"] = str(exc)
        entry["status"] = "unknown"
    return maps


def _cover(layer, item, info, maps, weather, snow, masks, grades, folder):
    params = item.get("shading") or {}
    base = params.get("base_material")
    if base not in (*COVERING_PROGRAMS, SNOW_BLEND_PROGRAM):
        return
    result = info["layers"][str(layer["slot"])] = dict(
        parent=base, material=item.get("material"), source=item.get("original_material", item.get("material")),
        snow_mask_texture=params.get("snow_mask_texture"), kind="snow" if base == SNOW_BLEND_PROGRAM else "cover")
    if not item.get("verified") or layer.get("blend_mode") not in (0, 1):
        result["status"] = "unverified_layer"
        return
    if not all(_scalar(params.get(k), 0, 64) for k in _PARAMS):
        result["status"] = "incomplete_parameters"
        return
    if params["snow_amount"] == 0:
        result["status"] = "disabled"
        return
    if params["snow_per_zone_disabling"] != 1 and "zone" not in maps:
        result["status"] = "missing_zone"
        return
    if params.get("snow_mask_texture") not in masks:
        result["status"] = "missing_mask"
        return
    record = {k: params[k] for k in _PARAMS}
    record["mask"] = masks[params["snow_mask_texture"]]
    if base == SNOW_BLEND_PROGRAM:
        index = params.get("snow_index")
        if (not snow or type(index) is not int or not 0 <= index < len(snow["pnrb"])
                or params.get("glints") != "0x91a1cd28100d6a82"):
            result["status"] = "missing_snow_resources"
            return
        record["pnrb"] = _copy(snow["pnrb"][index], folder)
        layer["snow"] = dict(snow["shader"], glints=_copy(snow["glints"], folder))
        result["slice"] = index
    else:
        if not (_scalar(weather.get("weathering_tile"), .00001, 32)
                and weather.get("covering_albedo") and weather.get("covering_normal")):
            result["status"] = "missing_environment_textures"
            return
        record.update(albedo=_copy(weather["covering_albedo"], folder),
                      normal=_copy(weather["covering_normal"], folder), tile=weather["weathering_tile"])
        group = weather.get("weathering_grading_index")
        result["grading_group"] = group
        if _scalar(group, 1, 25) and int(group) == group and group in grades:
            record["color_grade"] = [grades[group]]
        result["grading_applied"] = "color_grade" in record
    layer["weather_cover"] = record
    result["status"] = "bound"


def prepare_terrain_weathering(source, folder, cfg, report, terrain, weather, snow):
    """Prepare both capture paths. Non-terrain shaders can reuse the returned G mask."""
    if not terrain or str(report.get("build")) != "25480438":
        return None
    source, folder = Path(source), Path(folder).resolve()
    info = report["terrain_weathering"] = dict(
        masks={}, layers={}, live_variant_verified=False,
        response="Approximate UE roughness and normals for wetness, puddles and footprints. "
                 "No temporal accumulation or geometry deformation.")
    try:
        raw = json.loads((source/"terrain.json").read_bytes())
        maps = _surface_maps(source, folder, cfg, raw, info)
    except _ERRORS as exc:
        info["error"] = str(exc)
        return None
    zone = maps.get("zone")
    if snow and zone:
        details = info["masks"]["zone"]
        report["snow_zone"] = dict(**details, target="generated_zone_material_input.g",
                                   runtime_palette=raw.get("zone_palette"), snow_weights=details.get("weights"))
    if not report.get("terrain_blend", {}).get("enabled"):
        info["status"] = "height_blend_unavailable"
        return zone
    weather = weather or {}
    materials = report.get("terrain_materials", {})
    requested = {(m.get("shading") or {}).get("snow_mask_texture") for m in materials.values()}
    ids = {h for h in requested if isinstance(h, str) and re.fullmatch("0x[0-9a-f]{16}", h)}
    masks = {}
    if ids:
        try:
            game, fd = Path(cfg["game"]).resolve(), Path(cfg["filediver"]).resolve()
            root = Path(__file__).resolve().parent/".cache"/"terrain"/_cache_version(game, fd)/"terrain"
            root.mkdir(parents=True, exist_ok=True)
            for key, path in _textures(ids, game, fd, root).items():
                with Image.open(path) as im:
                    if im.width != im.height or im.width < 4 or im.mode not in ("L", "RGB", "RGBA"):
                        continue
                    im.verify()
                masks[key] = _copy(path, folder)
        except _ERRORS as exc:
            info["texture_error"] = str(exc)
    grades = mesh_grades(report)
    for layer in terrain["layers"]:
        slot = str(layer["slot"])
        material = materials.get(slot, {})
        try:
            _cover(layer, material, info, maps, weather, snow, masks, grades, folder)
        except _ERRORS as exc:
            info["layers"][slot] = dict(status="unavailable", reason=str(exc))
        p = material.get("shading") or {}
        if p.get("use_trample") == 1:
            index = str(material.get("shader_material_index"))
            bounds = maps.get("terrain_trample", {}).get("min_max_by_material", {}).get(index)
            if bounds:
                layer["trample_range"] = bounds
            else:
                info.setdefault("missing_trample_ranges", []).append(slot)
    if not any(layer.get("trample_range") for layer in terrain["layers"]):
        maps.pop("terrain_trample", None)
    if not any(layer.get("weather_cover") for layer in terrain["layers"]):
        maps.pop("zone", None)
    if maps:
        terrain["weather_masks"] = maps
    info["bound_masks"] = sorted(maps)
    info["mixed_snow_layers"] = [row["slot"] for row in terrain["layers"]
                                 if "pnrb" in row.get("weather_cover", {})]
    wetness = weather.get("material_wetness")
    if _scalar(wetness):
        terrain["material_wetness"] = wetness
        info["material_wetness"] = wetness
    info["status"] = "prepared"
    info["bound_layers"] = [k for k, v in info["layers"].items() if v["status"] == "bound"]
    return zone
