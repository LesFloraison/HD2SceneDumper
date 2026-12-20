"""Static 25480438 ground volume textures for volumetric_fog_calculate t4/t5.

Rebuild the large weather plane and authored zone brushes. Their GPU outputs
are weighted sums. Convert them to UNORM only after combining the sources.
Particle injection, live wind/noise phase and local effects are unavailable.
"""
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess

import numpy as np

from generation_config import GenerationConfig
from generation_weather import _blend, _color, _controls, _lerp, _phase, _schedule


_ROOT = Path(__file__).resolve().parent
_SIZE = 512
_NOISE = 0x49da7f203b366092
_ARRAY = 0x9644ce7ba2fa4f84
_PLANE = "0x8c32a3b5c1c02873"
_ZONE_MAT = 0xa83d3585a225f045
_ERRORS = (OSError, AttributeError, KeyError, ValueError, IndexError, TypeError, ArithmeticError,
           struct.error, subprocess.SubprocessError)


def _verify(path, digest):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {path.name}")


def _inputs(source, cfg, report, info):
    root = Path(cfg.get("independent_config", _ROOT/"build/independent-config"))
    manifest = json.loads((root/"inputs.json").read_bytes())
    if str(manifest["build"]) != "25480438" or str(report["build"]) != "25480438":
        raise ValueError("Unsupported zone fog build")
    for name in ("zone_data", "planet_data", "weather_settings", "weather_color_set_settings", "scenario_settings"):
        path = f"data/generated_{name}.dl_bin"
        _verify(root/path, manifest["sha256"][path])
    tables = GenerationConfig(root/"data")
    terrain = json.loads((source/"terrain.json").read_bytes())
    if (terrain["row_zero"] != "+Y" or terrain["extent_m"] != 2048
            or terrain["zone_width"] != 4096 or terrain["zone_height"] != 4096):
        raise ValueError("Unsupported zone grid")
    env = report["environment"]
    if env["source"] == "planet_settings":
        meta = json.loads((source/"independent.json").read_bytes())
        if str(meta["build"]) != "25480438":
            raise ValueError("Unsupported generation metadata")
        for name in ("terrain.json", "zone.u32", "sky.json"):
            _verify(source/name, meta["sha256"][name])
        fields = meta["fields"]
        info["provenance"] = "independent_metadata"
    elif env["source"] == "main_world_shading_environment":
        from weathering_resources import _capture_fields
        fields = _capture_fields(source, cfg, _ROOT)
        if not fields:
            raise ValueError("No matching captured mission seed")
        info["provenance"] = "f9_seed"
    else:
        raise ValueError("Unknown environment source")
    planet = tables.planet(fields["planet_settings"])
    variant = fields["flag_c5"]
    if planet.u32(8) != fields["planet_name_id"] or variant not in (0, 1):
        raise ValueError("Invalid planet palette")
    palette = {row.u32(0): row for row in tables.records("weather_color_set_settings")[0].array(0, 0xd4)}
    offset = 0xd8 + 0x100*variant
    planet_set = planet.u32(offset), planet.inline(offset+4, 0xd4)
    info.update(planet_settings=fields["planet_settings"], variant=variant,
                planet_color_set=f"0x{planet_set[0]:08x}", zone_palette=terrain["zone_palette"])
    return tables, planet.u64(0x2b0 + variant*8), palette, planet_set


def _plane_controls(row, palette, planet_set):
    # The archived weather uploader at +D496DD passes EC..FC, E0 to
    # +D5C940. Its material parameter IDs match the current shader.
    color = _color(row, 0xe0, 0x34, palette, planet_set)
    if color is None:
        raise ValueError("Unknown weather volume color")
    return [row.f32(k) for k in range(0xec, 0x100, 4)] + color


def _weather_plane(tables, scenario, palette, planet_set, env, fog, info):
    """Recover the active controls by replaying only the planet's own scenario.

    Generated scenes retain the timed pair and pre-modulation night amount.
    F9 cloud map banks may be swapped. Require the resulting fog and cloud
    controls to agree with the snapshot and all surviving candidates to agree
    on the plane. No guess at the mission clock or the planet's weather.
    """
    groups = env["components"]
    tod, = groups["time_of_day_utility"]
    clouds, = groups["volumetric_clouds_dynamic"]
    night = tod["values"]["night_amount"]
    dynamic = clouds["values"]
    weight = dynamic["weather_map_lerp"]
    row, = (q for q in tables.records("scenario_settings") if q.u64(0) == scenario)
    steps = _schedule(row)
    pairs = zip(steps, steps[1:] + steps[:1])
    weights = sorted({weight, 1. - weight})
    if env.get("source") == "planet_settings" and "weather_phase" in env:
        timed = env["weather_phase"]
        seconds = timed["phase_seconds"]
        if timed["scenario_id"] != f"0x{scenario:016x}" or not 0. <= seconds < math.inf:
            raise ValueError("Inconsistent generated weather scenario")
        index, t = _phase(steps, seconds)
        a, b = steps[index], steps[(index+1) % len(steps)]
        if (a["index"] != timed["step_index"] or b["index"] != timed["next_step_index"]
                or t != timed["transition_amount"] or t != weight):
            raise ValueError("Inconsistent generated weather transition")
        night = timed["night_amount"]
        pairs, weights = [(a, b)], [t]
    if not (0. <= night <= 1. and 0. <= weight <= 1.):
        raise ValueError("Invalid weather phase")
    weather = {q.u64(0): q for q in tables.records("weather_settings")}
    observed = [*fog["fog_parameters"], fog["near_ground_fog_height"], fog["near_ground_fog_curve"],
                fog["near_ground_fog_density"], fog["near_ground_fog_noise_amount"],
                fog["fog_shadow_intensity"], fog["fog_noise_amount"], dynamic["cloud_density_multiplier"],
                dynamic["cloud_coverage"], dynamic["cloud_start_height"], *fog["near_ground_fog_color"][:3]]

    def pair(a, b, t):
        controls = _blend(_controls(a, palette, planet_set), _controls(b, palette, planet_set), t)
        plane = [_lerp(x, y, t) for x, y in zip(_plane_controls(a, palette, planet_set),
                                               _plane_controls(b, palette, planet_set))]
        return controls, plane

    matches = []
    for current, following in pairs:
        for t in weights:
            def phase(name):
                return pair(weather[int(current[name], 16)], weather[int(following[name], 16)], t)
            values, plane = phase("day")
            if night:
                other, night_plane = phase("night")
                values = _blend(values, other, night)
                plane = [_lerp(x, y, night) for x, y in zip(plane, night_plane)]
            height = 300. - 250.*np.clip(values[0xb4]/2.5, 0., 1.)
            expected = [height, height*.693147-values[0xb0], values[0x98], values[0x13c], values[0x140],
                        values[0x144]*.1, values[0x148], values[0xb8], values[0xac], values[0x28],
                        values[0x2c], values[0x34], *values[0x130]]
            # Independent GPU banks and the CPU weather row can come
            # from adjacent frames. Bound their relative error to .05%.
            if np.allclose(observed, expected, rtol=5e-4, atol=2e-5):
                matches.append(plane)
    if not matches or not np.allclose(matches, matches[0], rtol=2e-5, atol=2e-5):
        info["weather_plane_unresolved"] = "unknown or ambiguous weather controls"
        return None
    density, height, curve, lerp, dust, *color = matches[0]
    if not (0. <= density <= 10. and 0. <= height <= 1000. and 0. <= curve <= 10.
            and 0. <= lerp <= 1. and 0. <= dust <= 1. and all(0. <= c <= 8. for c in color)):
        raise ValueError("Invalid weather plane controls")
    return dict(density=density, height_m=height, curve=curve, albedo_lerp=lerp, dustiness=dust, color=color)


def _sample(image, uv):
    """Bilinear wrap, one scalar channel. Input coordinates are pixel centres."""
    x = uv*len(image) - .5
    i = np.floor(x).astype(np.int32)
    t = x-i
    a = image[:, i % len(image)]*(1.-t) + image[:, (i+1) % len(image)]*t
    return a[i % len(image)]*(1.-t[:, None]) + a[(i+1) % len(image)]*t[:, None]


def _noise(cfg):
    from generation_height import _extract
    textures = _extract({_ARRAY, _NOISE}, "texture", cfg)
    for key, width, fmt, layers, size in ((_ARRAY, 128, 61, 4, 87380), (_NOISE, 256, 28, 1, 349524)):
        data = textures[key]
        dds = data[".main"][192:]
        if (dds[:4] != b"DDS " or struct.unpack_from("<II", dds, 12) != (width, width)
                or struct.unpack_from("<I8xI", dds, 128) != (fmt, layers) or len(data[".gpu"]) != size):
            raise ValueError("Unknown noise texture layout")
    # 0xe732884d8be3e1f3 samples slice 1 in core/stingray_renderer/lookup_tables/noise_array.
    plane = np.frombuffer(textures[_ARRAY][".gpu"], "u1", 128*128, 21845).reshape(128,128)
    noise = np.frombuffer(textures[_NOISE][".gpu"], "u1", 256*256*4).reshape(256,256,4)
    return plane.astype("f4")/255., noise[:, :, 0].astype("f4")/255.


def _edge(uv):
    r = 2.*uv-1.
    falloff = 1. - np.clip((np.hypot(r[:, None], r) - .707107)*math.pi, 0., 1.)
    return falloff*falloff*(3. - 2.*falloff)


def _encode(density, color_sum, param_sum, noise):
    """finalize_fog_volumes 0xd00f8516a9c85077. No per-frame blue-noise jitter."""
    weight = np.maximum(.0001, density)[..., None]
    n = np.abs(noise)**1.5
    alpha = np.sqrt(np.clip(density*.2, 0., 1.)*(.7+.3*n))
    rgba = np.concatenate((color_sum / weight, alpha[..., None]), axis=-1)
    params = param_sum / weight
    params[..., 0] *= (.6+.5*n)/40.
    params[..., 1] /= 6.
    return tuple(np.rint(255.*np.clip(a, 0., 1.)).astype(np.uint8) for a in (rgba, params))


def _brushes(zones, ids, palette, planet_set):
    """ZoneSettings+40 has 24-byte draws and 32-byte property rows (not +20's 28)."""
    if (not 1 <= len(ids) <= 32 or len(set(ids)) != len(ids)
            or any(type(i) is not int or not 1 <= i <= len(zones) for i in ids)):
        raise ValueError("Invalid zone palette")
    key, inline = planet_set
    colors = palette[key] if key else inline
    result = []
    for slot, index in enumerate(ids):
        for draw in zones[index-1].array(0x40, 24):
            if draw.u64(0) != _ZONE_MAT:
                raise ValueError("Unrecognized zone fog program")
            props = draw.array(8, 32)
            data = {p.u32(0): p.f32(4) for p in props}
            if len(data) != len(props) or not all(map(math.isfinite, data.values())):
                raise ValueError("Invalid zone fog properties")
            low, high = data[0x88b59066], data[0x65330240]
            if low == high == 0.:
                continue
            if min(low, high) < 0. or max(low, high) > 10. or data[0xd1935ea1] <= 0.:
                raise ValueError("Invalid zone fog density or scale")
            color, = (p for p in props if p.u32(0) == 0xae157c82)
            bank = color.u32(28)
            if not 1 <= bank <= 5:
                raise ValueError("Unrecognized zone fog color bank")
            rgb = [colors.f32(0x68 + 12*(bank-1) + 4*i) for i in range(3)]
            if not all(0. <= c <= 8. for c in rgb):
                raise ValueError("Invalid zone fog color")
            result.append(dict(slot=slot, low=low, high=high, scale=data[0xd1935ea1], color=rgb,
                               albedo_lerp=data.get(0x2b732d60, 0.), desat=data.get(0xfed55543, 0.),
                               height_m=data[0x60852f5b], curve=data.get(0x0c1b9a7f, 3.),
                               wind=data.get(0x6f2ac11b, .5), dust=data.get(0x3ee30462, 0.)))
    return result


def _grid(path):
    if path.stat().st_size != 4096**2*4:
        raise ValueError("Wrong packed grid size")
    return np.memmap(path, "<u4", mode="r", shape=(4096, 4096))


def _weights(grid, slots, size):
    """Average each slot's 5-bit barycentric weights inside a zone texel."""
    stride = len(grid)//size
    result = {s: np.empty((size, size), dtype="f4") for s in slots}
    for y in range(0, size, 32):
        block = grid[y*stride:(y+32)*stride]
        a, b = (block >> 12) & 31, (block >> 7) & 31
        if (a+b > 31).any():
            raise ValueError("Invalid packed zone coefficients")
        candidates = [((block >> shift) & 31, weight) for shift, weight in
                      ((27, a), (22, b), (17, 31-a-b))]
        for slot, out in result.items():
            w = sum(np.where(k == slot, v, 0) for k, v in candidates)
            w[block == 0x1f07f] = 0
            out[y:y+32] = w.reshape(-1, stride, size, stride).mean((1,3))/31.
    return result


def _albedo(source, report, info):
    """Approximate the missing generated albedo mip with slot-average material RGB."""
    from PIL import Image
    info["assumptions"].append("terrain_albedo_from_mean_slot_colors")
    layers = report.get("terrain_materials", {})
    colors = np.full((32, 3), .5, dtype="f4")
    present = np.zeros(32, bool)
    for key, item in layers.items():
        if not item.get("albedo"):
            continue
        try:
            with Image.open(item["albedo"]) as im:
                mean = im.convert("RGB").resize((1, 1), Image.Resampling.BOX)
                colors[int(key)] = np.asarray(mean)[0, 0]/255.
                present[int(key)] = True
        except OSError:
            continue
    grid = _grid(source/"material.u32")
    # Average one material sample per metre in each four-metre zone texel.
    words = grid[1::2, 1::2]
    out = np.zeros((_SIZE, _SIZE, 3), dtype="f4")
    b, c = (words >> 8) & 255, words & 255
    if (b+c > 255).any():
        raise ValueError("Invalid terrain material weights")
    missing = set()
    for shift, weight in ((26, 255-b-c), (21, b), (16, c)):
        slot = (words >> shift) & 31
        missing.update(np.unique(slot[(weight != 0) & ~present[slot]]).tolist())
        for channel in range(3):
            value = colors[slot,channel]*weight.astype("f4")
            out[..., channel] += value.reshape(_SIZE, 4, _SIZE, 4).mean((1,3))/255.
    if missing:
        info["neutral_albedo_slots"] = sorted(missing)
    return out**2


def _add_zones(density, rgb, params, brushes, grid, uv, edge, tint, albedo, noise):
    # Material 0xa83d3585a225f045. Average coverage comes from zone.u32
    # in place of the original interpolated mesh-vertex alpha.
    weights = _weights(grid, {b["slot"] for b in brushes}, len(uv))
    zone_density = np.zeros_like(density)
    zone_rgb = np.zeros_like(rgb)
    zone_params = np.zeros_like(params)
    for b in brushes:
        n = _sample(noise, uv*2048./b["scale"])
        w = (b["low"] + n*(b["high"]-b["low"]))*edge*weights[b["slot"]]
        color = np.asarray(b["color"])
        if b["albedo_lerp"]:
            gray = (albedo @ [.3, .6, .1])[..., None]
            local = albedo + (gray - albedo)*b["desat"]
            color = color + (local - color)*b["albedo_lerp"]
        zone_density += w
        zone_rgb += w[..., None]*color
        zone_params += w[..., None]*[b["height_m"], b["curve"], b["wind"], b["dust"]]
    # finalize_fog_volumes scales the sum using mean wind response.
    # With zero wind and mean blue noise, r0.x = saturate(2*response).
    # Its RGB multiplier (r0.y) includes zone alpha a second time.
    scale = np.clip(2.*zone_params[..., 2]/np.maximum(zone_density, .0001), 0., 1.)
    density += zone_density*scale
    rgb += zone_rgb*tint*(zone_density*scale)[..., None]
    params += zone_params*scale[..., None]


def _render(plane, brushes, grid, tint, albedo, textures):
    uv = (np.arange(_SIZE) + .5)/_SIZE
    edge = _edge(uv)
    pattern, noise = textures
    density = np.zeros_like(edge)
    rgb = np.zeros((*edge.shape, 3))
    params = np.zeros((*edge.shape, 4))
    if plane and plane["density"] > 0.:
        # The plane spans +/-1 in local coordinates and scales by 2048 m.
        # Its unknown animated UV offset is held at the authored origin.
        amplitude = .5+.5*_sample(pattern, (.5*uv+.25)*1.5)
        density += edge * amplitude * plane["density"]
        c = np.asarray(plane["color"])
        if plane["albedo_lerp"]:
            c = c + (albedo[_SIZE//2, _SIZE//2] - c)*plane["albedo_lerp"]
        rgb += density[..., None]*c
        params[..., 0] = density * amplitude * plane["height_m"]
        params[..., 1:] = density[..., None]*[plane["curve"], .5, plane["dustiness"]]
    if brushes:
        _add_zones(density, rgb, params, brushes, grid, uv, edge, tint, albedo, noise)
    return _encode(density, rgb, params, _sample(noise, uv*3.))


def prepare_zone_fog(source, folder, cfg, report):
    """Return absolute linear RGBA8 t4/t5 paths or None for missing or inactive data.

    Row 0 faces game +Y (UE -Y). Sample at UE metres.xy/2048+.5. Decode
    density as t4.a²/6 per metre, height as 40*t5.r and exponent as 6*t5.g.
    The game applies these in addition to its separate near-ground profile.
    """
    info = report.setdefault("lighting", {})["zone_fog"] = dict(
        approximate=True, enabled=False, live_gpu_verified=False, material=f"0x{_ZONE_MAT:016x}",
        weather_material="0xe732884d8be3e1f3", finalize="0xd00f8516a9c85077",
        assumptions=["weather_binding_inferred_from_run37", "static_noise_phase", "no_particle_injection",
                     "no_live_wind_field", "zone_weights_from_grid"])
    source, folder = Path(source), Path(folder).resolve()
    try:
        env = report["environment"]
        fog, = (r["values"] for r in env["components"]["fog"] if r["entity"] == env["fog_reference_entity"])
        if fog["fog_enabled"] is not True:
            info["reason"] = "fog_disabled"
            return None
        tables, scenario, palette, planet_set = _inputs(source, cfg, report, info)
        plane = _weather_plane(tables, scenario, palette, planet_set, env, fog, info)
        if plane and env["source"] == "main_world_shading_environment":
            scene = json.loads((source/"scene.json").read_bytes())
            rows = [u for u in scene["units"] if u["hash"] == _PLANE]
            if len(rows) != 1 or not np.allclose(rows[0]["pose"], np.diag([2048., 2048., 2048., 1.]).ravel()):
                plane = None
                info["weather_plane_unresolved"] = "unknown plane transform"
        info["weather_plane"] = plane
        brushes = _brushes(tables.records("zone_data"), info["zone_palette"], palette, planet_set)
        info["active_zone_brushes"] = len(brushes)
        if not brushes and not (plane and plane["density"] > 0. and plane["height_m"] > 0.):
            info["reason"] = "no_confirmed_density"
            return None
        grid = _grid(source/"zone.u32") if brushes else None
        albedo = None
        if (plane and plane["density"] and plane["albedo_lerp"]) or any(b["albedo_lerp"] for b in brushes):
            albedo = _albedo(source, report, info)
        tint = np.asarray(fog["zone_fog_tint"][:3], dtype=float)
        if tint.shape != (3,) or not np.isfinite(tint).all() or tint.min() < 0 or tint.max() > 8:
            raise ValueError("Invalid zone tint")
        color, params = _render(plane, brushes, grid, tint, albedo, _noise(cfg))
        active = (color[..., 3] != 0) & (params[..., 0] != 0)
        if not active.any():
            info["reason"] = "empty_volume"
            return None
        cpath, ppath = folder/"zone_fog_color.rgba", folder/"zone_fog_parameters.rgba"
        color.tofile(cpath)
        params.tofile(ppath)
        info.update(enabled=True, active_pixels=int(active.sum()), width=_SIZE, height=_SIZE,
                    max_density_per_m=float((color[..., 3].max()/255.)**2/6),
                    max_height_m=float(params[..., 0].max()*40./255.))
        return dict(width=_SIZE, height=_SIZE, color_file=str(cpath), parameters_file=str(ppath))
    except _ERRORS as exc:
        info["reason"] = str(exc)
        return None
