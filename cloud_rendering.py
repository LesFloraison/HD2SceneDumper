"""Map a captured weather state to UE 5.6's SimpleVolumetricCloud material.

UE evaluates one volumetric shell. Use its low and high cloud profiles for
the two recorded coverages. The shell thickness, cloud noise and radiometric
response are estimates, not samples of the game's GPU extinction field.
"""

import logging
import math
from pathlib import Path
import re
import subprocess

import numpy as np
from PIL import Image

from assets import _cache_version
from terrain_materials import _textures


def _component(groups, suffix):
    rows = groups.get("volumetric_clouds" + suffix)
    if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
        row = rows[0]
        entity = row.get("entity")
        valid_entity = type(entity) is int or entity in ("computed_weather", "computed_clouds")
        if valid_entity and isinstance(row.get("values"), dict):
            return row["entity"], row["values"]
    return None, {}


def _valid(x, upper=1):
    return type(x) in (int, float) and math.isfinite(x) and 0 <= x <= upper


def _offset(dynamic, low):
    """Freeze the layout at F9, interpolating wrapped offsets across the seam."""
    if low:
        a, b = dynamic.get("cloud_offset0"), dynamic.get("cloud_offset1")
        t = dynamic.get("weather_map_lerp")
        if not _valid(t):
            return [0., 0.]
    else:
        a = b = dynamic.get("high_altitude_cloud_offset")
        t = 0.
    if not all(isinstance(v, list) and len(v) == 2 and all(_valid(x) for x in v) for v in (a, b)):
        return [0., 0.]
    # The UE material subtracts placement from normalized layout coordinates.
    # Reflect the HD2 Y axis, as for the camera and directional light.
    x, y = [(u + t * math.remainder(v - u, 1.)) % 1. for u, v in zip(a, b)]
    return [-x, y]


def resolve_clouds(environment):
    """Return an optional job block. Never populate a missing, disabled or clear sky."""
    computed = environment.get("source") == "planet_settings"
    if not computed and environment.get("source") != "main_world_shading_environment":
        return None
    groups = environment.get("components", {})
    enabled_id, enabled = _component(groups, "")
    dynamic_id, dynamic = _component(groups, "_dynamic")
    light_id, light = _component(groups, "_lighting")
    shadow_id, shadow = _component(groups, "_shadows")
    if computed and (enabled_id != "computed_weather" or dynamic_id != "computed_clouds"):
        return None
    coverage = dynamic.get("cloud_coverage")
    density = dynamic.get("cloud_density_multiplier")
    height = dynamic.get("cloud_start_height")
    thickness = dynamic.get("cloud_height_mult")
    high = dynamic.get("high_alt_cloud_coverage", 0.)
    # The 25480438 scenarios author low and high coverage up to 5 and
    # 1.25 respectively. Keep the originals in the environment, saturate
    # only the UE mask inputs rather than discarding the entire sky.
    if (enabled.get("clouds_enabled") is not True or not _valid(coverage, 5.00001)
            or not _valid(density, 16) or not _valid(height, 15000)
            or not _valid(thickness, 16) or not _valid(high, 1.25001)):
        return None
    coverage, high = min(1., coverage), min(1., high)
    low = coverage * density * thickness > 0
    if not low and not high:
        return None
    atmospheres = groups.get("atmosphere", [])
    if len(atmospheres) != 1 or atmospheres[0].get("entity") != enabled_id:
        return None
    atmosphere = atmospheres[0]
    scattering = atmosphere.get("scattering", {})
    origin, top = scattering.get("origin_altitude_m"), scattering.get("atmosphere_height_km")
    if (atmosphere.get("values", {}).get("atmosphere_enabled") is not True
            or not _valid(origin, 20000) or not _valid(top, 200)):
        return None
    # UE measures from the atmosphere's planet surface, not the mission datum.
    # No cirrus altitude is present in the CPU mapping. When the lower bank
    # disappears use only a thin upper sheet, never substitute a dense low bank.
    bottom = (origin + height) / 1000 + (0 if low else 3.)
    depth = min(top - bottom, min(6., 3. * thickness) if low else 2.)
    if depth < .1:
        return None

    color = light.get("cloud_color")
    if (light_id != enabled_id or not isinstance(color, list) or len(color) != 4
            or not all(_valid(c, 16) for c in color[:3])):
        return None
    # Use the recorded linear triplet as the cloud tint. The fourth channel
    # is not UE's ambient occlusion parameter and does not scale albedo.
    rgb = [min(1., c) for c in color[:3]]
    shadow_strength = 0.
    if shadow_id == dynamic_id and shadow.get("cloud_shadows_enabled") is True:
        opacity = shadow.get("cloud_shadows_opacity")
        shadow_density = shadow.get("cloud_shadows_density")
        high_shadow = dynamic.get("high_alt_shadow_intensity")
        if low and _valid(opacity) and _valid(shadow_density, 16):
            shadow_strength = opacity * (1. - math.exp(-shadow_density))
        if high and _valid(high_shadow):
            shadow_strength = max(shadow_strength, high_shadow * high)

    # The engine material uses an additive mask bias (default -0.2) and
    # extinction scale (default 0.008). Keep both bounded near those ranges.
    sharpness = dynamic.get("high_alt_cloud_sharpness", 0.)
    if not _valid(sharpness):
        sharpness = 0.
    scale = min(2., density * 2) if low else (.4 + .2 * sharpness) * high
    bias = .6 * coverage - .5 if low else .3 * high - .2
    return dict(approximate=True, layout_source="ue_simple_volumetric_cloud",
                dynamic_entity=dynamic_id, lighting_entity=light_id,
                low_layer=low, bottom_km=bottom, depth_km=depth,
                coverage_bias=bias, extinction_scale=.008 * scale,
                layout_offset=_offset(dynamic, low), albedo=rgb, high_coverage=high,
                shadow_strength=shadow_strength)


def _maps(dynamic, job):
    """Identify only the textures contributing at this point in the transition."""
    t = dynamic.get("weather_map_lerp")
    if not _valid(t):
        return []
    maps = []
    for suffix, weight in (("0", 1. - t), ("1", t)):
        if not weight:
            continue
        if job["low_layer"]:
            maps.append(("bank", weight, dynamic.get("volumetric_cloud_weather_map" + suffix),
                         dynamic.get("cloud_offset" + suffix)))
        if job["high_coverage"]:
            maps.append(("cirrus", weight, dynamic.get("volumetric_high_altitude_clouds" + suffix),
                         dynamic.get("high_altitude_cloud_offset")))
            maps.append(("coverage", weight, dynamic.get("volumetric_high_altitude_weather_map" + suffix),
                         dynamic.get("high_altitude_cloud_coverage_offset")))
    for _, _, resource, uv in maps:
        if (not isinstance(resource, str) or not re.fullmatch(r"0x[0-9a-f]{16}", resource)
                or not isinstance(uv, list) or len(uv) != 2 or not all(_valid(c) for c in uv)):
            return []
    return maps


def _sample(path, offset, placement):
    """Resample data channels with periodic bilinear filtering at pixel centres."""
    with Image.open(path) as image:
        if image.mode not in ("L", "RGB", "RGBA") or max(image.size) > 2048:
            raise ValueError("unsupported weather texture")
        data = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.
    # UE samples (X,Y)-placement. Apply each relative shift here, flipping
    # Y once, so both HD2 weather maps can be sampled with that shared UV.
    coords = (np.arange(512, dtype=np.float32) + .5) / 512
    height, width = data.shape[:2]
    x = (coords + offset[0] + placement[0]) * width - .5
    y = (-coords + offset[1] - placement[1]) * height - .5
    ix, iy = np.floor(x).astype(int), np.floor(y).astype(int)
    sx, sy = (x - ix).astype(np.float32)[:, None], (y - iy).astype(np.float32)[:, None, None]
    rows = data[:, ix % width] * (1 - sx) + data[:, (ix + 1) % width] * sx
    return rows[iy % height] * (1 - sy) + rows[(iy + 1) % height] * sy


def _pattern(maps, paths, job):
    """Pack the two banks into the engine's linear cloud-profile lookup.

    The recorded weather maps and blend are real. HD2 does not use UE's four
    cloud types. Approximate lower coverage with the day map's R (white in
    overcast_day) modulated by its A, and use G for additional middle cloud.
    The high mask has separate greyscale coverage and detail textures. Empty
    transition endpoints are valid and fade their contribution to zero.
    """
    layers = {}
    for role, weight, resource, offset in maps:
        sample = _sample(paths[resource], offset, job["layout_offset"])
        if role != "bank":
            sample = sample[:, :, 0]
        layers[role] = layers.get(role, 0.) + weight * sample
    result = np.zeros((512, 512, 4), dtype=np.float32)
    if "bank" in layers:
        bank = layers["bank"]
        result[:, :, 0] = bank[:, :, 0] * bank[:, :, 3]
        result[:, :, 1] = bank[:, :, 0] * bank[:, :, 1]
    if "cirrus" in layers:
        upper = layers["cirrus"] * layers["coverage"]
        # In mixed skies the global bias already represents the lower bank.
        # In high-only skies the same bias carries the high coverage instead.
        result[:, :, 2] = upper * (job["high_coverage"] if "bank" in layers else 1.)
        if "bank" not in layers:
            result[:, :, 1] = upper
    # T_Profile_08 has wrap addressing. Keep the coverage lookup inside
    # its valid rows even for solid overcast texels.
    return np.minimum(254., np.rint(result * 255.)).astype(np.uint8)


def bind_cloud_pattern(job, environment, cfg, cache, folder):
    """Add a local pattern only when the complete contributor set is usable."""
    _, dynamic = _component(environment["components"], "_dynamic")
    maps = _maps(dynamic, job)
    if not maps:
        job["pattern_fallback"] = "missing_weather_inputs"
        return
    ids = {resource for _, _, resource, _ in maps}
    try:
        game, fd = Path(cfg["game"]), Path(cfg["filediver"])
        root = Path(cache).resolve() / _cache_version(game, fd) / "clouds"
        root.mkdir(parents=True, exist_ok=True)
        paths = _textures(ids, game, fd, root)
        if not ids <= paths.keys():
            job["pattern_fallback"] = "missing_weather_textures"
            return
        pixels = _pattern(maps, paths, job)
        if not pixels.any():
            job["pattern_fallback"] = "empty_weather_textures"
            return
        target = Path(folder).resolve() / "cloud_pattern.png"
        Image.fromarray(pixels).save(target, compress_level=1)
    except (KeyError, OSError, ValueError, SyntaxError, Image.DecompressionBombError,
            subprocess.SubprocessError) as exc:
        logging.warning("Weather texture preview unavailable: %s", exc)
        job["pattern_fallback"] = "weather_texture_error"
        return
    # Keep approximately the default angular pattern size. The UE material
    # repeats every 256 km at a default 5-15 km cloud layer, far above HD2.
    origin = environment["components"]["atmosphere"][0]["scattering"]["origin_altitude_m"]
    repeat_factor = 25.6
    if not job["low_layer"]:
        # The upper profiles are thin and their mask multiplies two data
        # textures. Use smaller features and stronger extinction for this
        # case only, preserving the original cloud bottom and placement.
        repeat_factor = 10.
        job["extinction_scale"] = min(.016, job["extinction_scale"] * 9.)
    repeat = max(8., repeat_factor * (job["bottom_km"] - origin / 1000 + .5 * job["depth_km"]))
    source = "computed_weather_maps" if environment.get("source") == "planet_settings" else "captured_weather_maps"
    job.update(layout_source=source, pattern=str(target), pattern_ids=sorted(ids),
               pattern_mapping="estimated_profile_masks", layout_scale_km=repeat)
