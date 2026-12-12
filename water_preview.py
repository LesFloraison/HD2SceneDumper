"""Prepare an independently hideable UE water surface for an offline scene."""

import hashlib
import logging
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from terrain_materials import _resource, _run
from water_surface import resolve_water, arctic_boundary
from water_material import resolve_water_material


WAVES = "content/env_shared/assets/textures/water_normal_height"


def _ponds(job):
    from mesh_visibility import POND_PARTS
    for resource, (helper, _, name, _) in POND_PARTS.items():
        info = job.get("unit_components", {}).get("SM_unit_" + resource[2:], {})
        if info.get("display_parts") != [f"0x{helper:08x}"]:
            continue
        for item in job["assets"]:
            if (item["key"] not in info["assets"] or item.get("helper") or item["parts"] != [name]
                    or len(item["materials"]) != 1):
                continue
            mat = item["materials"][0]
            if mat.get("name") == "water_mat 0xce2befb49cf24c0a" and mat.get("source") == "constant":
                yield item, info["unit_ids"]


def bind_local_water(job, report):
    """Keep independently placed elevated ponds at their captured height."""
    if not ("water" in job or "local_water_material" in job):
        return
    ponds = []
    for item, units in _ponds(job):
        mat = item["materials"][0]
        mat.update(source="local_water", approximate=True, key="M_WaterPreview")
        for entry in report["approximated_materials"]:
            if entry[:2] == [item["key"], mat["name"]]:
                entry[2] = "local_water"
        ponds.append(dict(asset=item["key"], units=units))
    if ponds:
        report["water"]["local_ponds"] = dict(asset=ponds[0]["asset"], assets=ponds,
            units=[unit for row in ponds for unit in row["units"]],
            material_source="shared_surface_preview" if "water" in job else "pond_only_preview")


def optical_preview(parameters):
    """Approximate UE volume optics from the game's linear tints.

    Use the shallow tint as a transmittance target and the deep tint as
    a diffuse reflectance. The reference depth is a preview convention
    because the game shader does not supply UE coefficients in 1/cm.
    """
    shallow = np.array(parameters["water_shallow_tint"][:3], float)
    deep = np.array(parameters["water_deep_tint"][:3], float)
    if (shallow.shape != (3,) or deep.shape != (3,)
            or not np.isfinite([deep, shallow]).all() or np.any(shallow < 0) or np.any(deep < 0)):
        return {}
    opacity = float(parameters.get("water_opacity", .5))
    if not math.isfinite(opacity):
        return {}
    distance = 65. / max(.1, min(1., opacity))
    attenuation = -np.log(np.clip(shallow, .001, .995)) / distance
    # Two-stream approximation, with a finite bound for HDR inputs.
    reflectance = np.clip(deep, 0, .99)
    ratio = 4 * reflectance / (1 + reflectance)**2
    return dict(scatter=(attenuation*ratio).tolist(), absorb=(attenuation*(1-ratio)).tolist(),
                reference_depth_cm=distance)


def wave_texture(cfg, folder):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        _run(cfg["game"], cfg["filediver"], root, "texture", _resource(WAVES),
             "--texture-format", "dds")
        src = root / (WAVES + ".dds")
        if not src.is_file():
            return None
        target = folder / ("waves_" + hashlib.sha256(src.read_bytes()).hexdigest()[:24] + ".png")
        with Image.open(src) as im:
            im.convert("RGB").save(target, compress_level=1)
        return str(target)


def vista_extent(assets, minimum):
    """Size the preview from the captured vista geometry, in metres."""
    extent = minimum
    for item in assets:
        if not any(m["source"] == "vista" for m in item["materials"]):
            continue
        vertices = int(np.fromfile(item["geometry"], "<u4", count=1)[0])
        xyz = np.fromfile(item["geometry"], "<f4", offset=8, count=vertices*8).reshape(-1, 8)[:, :3]
        transforms = np.fromfile(item["instances"], "<f4").reshape(-1, 4, 4)
        for matrix in transforms:
            xy = xyz @ matrix[:3, :2] + matrix[3, :2]
            diameter = 2 * float(np.abs(xy).max()) / 100
            if math.isfinite(diameter) and extent < diameter <= 100000:
                extent = diameter
    return extent


def prepare_water(scene, source, cfg, folder, job, report):
    data = report["water"] = resolve_water(scene, source, cfg)
    data.update(imported=False, optics_verified=False, wave_state_captured=False)
    if data["enabled"] is False:
        return
    level = data["level_m"]
    extent = 2048.
    boundary = None
    if not data.get("surface_recommended") and not data["preview_recommended"]:
        try:
            boundary = arctic_boundary(scene, source, cfg, data)
        except (ValueError, KeyError, TypeError, IndexError, OSError, OverflowError) as exc:
            data["boundary_error"] = str(exc)
    if data.get("surface_recommended"):
        from water_mesh import build_water_mesh
        if data["vista_m"] is not None and data["vista_m"] > -500:
            extent = vista_extent(job["assets"], extent)
        mesh = build_water_mesh(data["surface"], folder, vista_m=data["vista_m"], extent_m=extent)
        if mesh is None:
            return
        water = dict(mesh=mesh, extent_m=extent)
        data["mesh"] = {k: v for k, v in mesh.items() if k not in ("materials", "geometry")}
        data["method"] = "captured_height_grid"
    elif boundary is not None:
        from water_mesh import build_boundary_mesh
        extent = vista_extent(job["assets"], extent)
        mesh = build_boundary_mesh(boundary, folder, level, extent)
        water = dict(mesh=mesh, extent_m=extent)
        data["mesh"] = {k: v for k, v in mesh.items() if k not in ("materials", "geometry")}
        data["method"] = "boundary_connected_preview"
    elif data["preview_recommended"] and level is not None:
        if data["vista_m"] is not None and abs(data["vista_m"] - level) <= 1e-5:
            extent = vista_extent(job["assets"], extent)
        water = dict(level_m=level, extent_m=extent)
        data["method"] = ("regional_base_preview" if data.get("evidence", {}).get("regional_base")
                          else "flat_coastal_preview")
    elif data["enabled"] is True and (pond := next(_ponds(job), None)):
        water = dict(asset=pond[0]["key"])
        data["method"] = "pond_only_preview"
    else:
        return
    asset = resolve_water_material(scene, source, cfg)
    live = report.get("environment", {}).get("components", {}).get("water_surface", [])
    params = asset
    if len(live) == 1:
        values = live[0]["values"]
        if ("water_deep_tint" in values and "water_shallow_tint" in values
                and values.get("water_enabled") is True and level is not None
                and abs(values.get("water_z_height", math.inf) - level) <= 1e-5):
            params = dict(values, source="water_surface_cpu_component", entity=live[0]["entity"])
            if asset:
                data["asset_tints_match"] = all(np.allclose(asset[k], params[k], atol=1.e-6, rtol=0)
                                                for k in ("water_deep_tint", "water_shallow_tint"))
                data["asset_entity"] = asset["entity"]
    if params:
        data["surface_parameters"] = params
        preview = optical_preview(params)
        if preview:
            data["preview_coefficients"] = water["coefficients"] = preview
    try:
        waves = wave_texture(cfg, folder)
        if waves:
            water.update(waves=waves)
            data["preview_texture"] = WAVES
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        logging.warning("Preview water normal unavailable: %s", exc)
        data["texture_error"] = str(exc)
    if data["method"] == "pond_only_preview":
        job["local_water_material"] = water
    else:
        job["water"] = water
        data.update(imported=True, extent_m=extent)
