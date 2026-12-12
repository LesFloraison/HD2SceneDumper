"""Build 25480438, static coverage for Arctic rocks and landing platforms."""

import json
import logging
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from assets import _cache_version
from environment_settings import _CORE, _decode, _number, _vector
from terrain_materials import _pattern, _run


_BINDING = ("Weathering Resources", _CORE + "weathering_resources", {
    "covering_albedo": (0xfab73e1c,), "covering_normal": (0x65308eda,),
    "weathering_data_mask": (0x10c1590d,), "weathering_tile": (0xd8e286c5,),
    "coverage_amount": (0xabff6028,), "coverage_power": (0xb245cfeb,),
    "coverage_thickness": (0x13f5c786,),
})
_PREFIX = "content/env_shared_arctic/assets/weathering/arctic_weathering_"
_NAMES = {"covering_albedo": _PREFIX + "albedo_graded", "covering_normal": _PREFIX + "nar",
          "weathering_data_mask": _PREFIX + "mask"}


def bindings(env):
    if env.get("status") != "ok" or env.get("version") != 1:
        return None
    rows = [c for c in env["components"] if c["template"] == _BINDING[1]]
    if len(rows) != 1 or rows[0].get("skipped_properties"):
        return None
    row, _ = _decode(rows[0], _BINDING)
    v = row["values"]
    if any(v.get(k) != path for k, path in _NAMES.items()):
        return None
    for key in _BINDING[2].keys() - _NAMES.keys():
        if not _number(v.get(key)) or not 0 <= v[key] <= 16:
            return None
    return row if v["weathering_tile"] > 0 else None


def resolve_weathering(source, cfg, cache, report):
    path = Path(source) / "environment.json"
    if report.get("rock_binding", {}).get("planet") != "arctic" or not path.is_file():
        return None
    try:
        row = bindings(json.loads(path.read_bytes()))
        if not row:
            return None
        game, fd = cfg["game"], cfg["filediver"]
        root = Path(cache).resolve() / _cache_version(game, fd) / "weathering"
        root.mkdir(exist_ok=True, parents=True)
        sizes = {"covering_albedo": 1024, "covering_normal": 2048}
        targets = {k: root / (Path(_NAMES[k]).name + ".png") for k in sizes}
        if not all(p.is_file() for p in targets.values()):
            with TemporaryDirectory(dir=root) as tmp:
                out = Path(tmp)
                _run(game, fd, out, "texture", _pattern({_NAMES[k] for k in sizes}), "--texture-format", "png")
                for k, target in targets.items():
                    image = out / (_NAMES[k] + ".png")
                    with Image.open(image) as im:
                        if im.mode != "RGBA" or im.size != (sizes[k], sizes[k]):
                            raise ValueError("Unexpected Arctic weathering image")
                        im.verify()
                    image.replace(target)
        report["arctic_weathering"] = dict(**row, approximate=True, rock_zone_snow_weight="unavailable",
                                           platform_dirt_and_wetness=False)
        return {**row["values"], **{k: str(p) for k, p in targets.items()}}
    except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        report["weathering_error"] = str(exc)
        logging.warning("Arctic surface coverage unavailable: %s", exc)
        return None


def bind_cover(surface, extra, weather, *, platform=False):
    if not weather or extra.get("weathering_variant") != [1]:
        return
    fields = ("coverage", "masking", "dynamic_tiling") if platform else (
        "coverage", "ao_amount", "ao_cutoff", "tiling", "thickness")
    values = {}
    for name in fields:
        value = extra.get("weathering_" + name)
        if not _vector(value, 1) or not 0 <= value[0] <= 32:
            return
        values[name] = value[0]
    if platform:
        surface["cover"] = dict(**weather, **values)
    else:
        # The Arctic override has a snow permutation even with snow_amount=0.
        # Its non-snow permutation's grey placeholders are not usable albedo.
        layer = extra.get("snow_index0")
        if not _vector(layer, 1) or layer[0] not in range(4) or values["tiling"] == 0:
            return
        surface["cover"] = dict(**weather["shader"], **values, glints=weather["glints"],
                                pnrb=weather["pnrb"][int(layer[0])])
        mult = extra.get("weathering_coverage_multiplier")
        if weather.get("zone") and _vector(mult, 1) and 0 < mult[0] <= 1:
            surface["cover"].update(zone=weather["zone"], coverage_multiplier=mult[0])
        # Matched snow programs 0x540d8d39 and 0xbddb43a2. Restrict this
        # term to the neutral height gradient and non-metallic dirt path.
        fields = ("dirt_ao", "dirt_ao_sharpness", "dirt_detail_ao", "dirt_detail_sharpness",
                  "dirt_detail_mask", "weathering_on_dirt_amount", "dirt_roughness", "dirt_roughness_blend")
        if (all(extra.get(k) == [0] for k in ("bottom_dirt_value", "top_dirt_value", "dirt_metallic"))
                and _vector(extra.get("dirt_color"), 3)
                and all(_vector(extra.get(k), 1) and 0 <= extra[k][0] <= 16 for k in fields)):
            surface["cover"]["dirt"] = dict(color=extra["dirt_color"], **{k: extra[k][0] for k in fields})


def sky_colors(components):
    """Keep the recorded RGB values separate from absolute exposure or intensity."""
    global_light = components.get("global_lighting", [])
    sky = components.get("atmosphere", [])
    if len(global_light) != 1 or len(sky) != 1 or global_light[0]["entity"] != sky[0]["entity"]:
        return None
    ambient = global_light[0]["values"].get("ambient_diffuse_tint")
    tint = sky[0]["values"].get("rayleigh_tint_hax")
    if (_vector(ambient, 4) and 0 <= min(ambient[:3]) <= max(ambient[:3]) <= 1 and max(ambient[:3]) > 0
            and _vector(tint, 3) and 0 < min(tint) <= max(tint) <= 16):
        return dict(diffuse=ambient[:3], sky=tint)


def daylight_preview(components, job):
    """Daylight approximation for the fixed-exposure UE project.

    Fit to the same-view Arctic reference, not physical units. Limit the fit
    to the observed lighting family. Keep the decoded inputs in environment.
    """
    colors = sky_colors(components)
    tod = components.get("time_of_day_utility", [])
    fog = job.get("fog", {}).get("color")
    if (not colors or len(tod) != 1 or not _vector(fog, 3) or "atmosphere" not in job
            or not _vector(job.get("sun_rgb"), 3) or not _vector(job.get("sun_direction"), 3)):
        return None
    values = tod[0]["values"]
    ambient = colors["diffuse"]
    if (values.get("night_amount") != 0 or values.get("sun_eclipsed_amount") != 0
            or job["sun_direction"][2] >= -.1 or not (0 < ambient[0] < ambient[1] < ambient[2])
            or not (0 < fog[0] <= fog[1] <= fog[2] <= 1)):
        return None
    # Balance direct and hemispheric light separately. UE also attenuates
    # the sun through its own atmosphere. Do not apply this to night scenes.
    return dict(approximate=True, diffuse=ambient,
                sky=[x*y for x, y in zip(colors["sky"], (1.55, 1.8, 2.35))],
                sun_intensity=1.95, sky_intensity=1.95, aerial_scale=.45,
                fog_color=[x*y for x, y in zip(fog, (.54, .59, .85))],
                gain=[.845, .94, 1.245], bloom=.045,
                gamma=[1.205, 1.15, 1.08], saturation=.675, contrast=.90)
