"""Exercise timed and untimed sky-to-UE jobs on all build 25480438 planets.

Uses raw game entities and the independent tables. No game, map import or UE
process is launched. The check stops at job inputs and cloud texture decoding.
"""
from collections import Counter
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloud_rendering import _maps
from environment_settings import _DYNAMIC, resolve_lighting
from generation_config import GenerationConfig
from generation_height import _extract
from generation_sky import _environment_assets, _evaluate, _geometry
from scene_lighting import bind_ground_mist, configure_lighting
from stingray_hash import id_string64
from terrain_materials import _textures
from zone_fog import _weather_plane


TIMING = dict(territory_index=None, war_seconds=84024325.776, sky_start_seconds=84024281.197,
              accepted_seed=123)
FRACTIONS = (0., .25, .5, .75)
TIMED_INPUTS = {"sun_direction", "sun_rgb", "sun_angle", "sky_colors", "atmosphere", "fog"}


def _resolve(folder, sky, moving):
    (folder / "sky.json").write_text(json.dumps(sky, allow_nan=False), encoding="utf-8")
    units = [dict(id=i, level=0, hash=f"0x{resource:016x}", pose=pose.ravel().tolist())
             for i, (resource, pose) in enumerate(list(_geometry()) + moving, 1)]
    scene = dict(build=25480438, source="independent_generation", units=units)
    lighting, env = resolve_lighting(folder, scene)
    job = {}
    configure_lighting(job, dict(lighting=lighting, environment=env))
    json.dumps((scene, lighting, env, job), allow_nan=False)
    return lighting, env, job


def _preview(config, fields, folder):
    sky, moving = _evaluate(config, fields, None, None, None, accepted_seed=TIMING["accepted_seed"])
    weather = sky["weather"]
    if (sky["time_of_day_resolved"] or moving or weather["time_resolved"] or not weather["steps"]
            or weather["fog"] or weather["weather_settings"]):
        raise ValueError("Expected an unresolved sky and a static weather cycle without a clock")
    lighting, env, job = _resolve(folder, sky, moving)
    if (lighting["direction_source"] != "preview" or {"main_light", "sun_evidence", "grading"} & env.keys()
            or (TIMED_INPUTS | {"clouds"}) & job.keys()):
        raise ValueError("Untimed preview acquired timed lighting inputs")
    try:
        _evaluate(config, fields, **dict(TIMING, war_seconds=None))
    except ValueError as exc:
        if "war_seconds" not in str(exc):
            raise
    else:
        raise ValueError("Sky start without an observation time was accepted")
    observer, = (obj for obj in sky["objects"] if obj["index"] == 0)
    if observer["spin_period_s"] <= 0:
        raise ValueError("Invalid spin period")
    return observer["spin_period_s"]


def _axes(sky, lighting, env, job):
    evidence, main = env["sun_evidence"], env["main_light"]
    slot = sky["light_source_slot"]
    if (lighting["direction_source"] != "computed_planetary_orbits" or not evidence["direction_verified"]
            or main["solar"] != (slot == 9) or job.get("suppress_sun_disc", False) != (slot != 9)):
        raise ValueError("Unverified or misclassified key light")
    for key in ("atmosphere_light_direction", "disc_flare", "disc_direction"):
        if not 0 <= evidence[key + "_error_degrees"] <= .001:
            raise ValueError(f"Unit pose disagrees with {key}")
    for name, axis in (("atmosphere", job["sun_direction"]), ("flare", lighting["disc_direction"])):
        x, y, z = sky[name + "_light_direction"]
        if math.dist(axis, (x, -y, z)) > 1e-5:
            raise ValueError(f"Wrong UE {name} direction")
    rows = [sky[f"skydome_rotation_row{i}"] for i in range(3)]
    for i, row in enumerate(rows):
        if (abs(math.hypot(*row) - 1) > 1e-6
                or any(abs(sum(a*b for a, b in zip(row, other))) > 1e-6 for other in rows[:i])):
            raise ValueError("Skydome frame is not orthonormal")
    if not math.isclose(job["sun_angle"], math.degrees(2*sky["lightsource_angular_size"]/1000)):
        raise ValueError("Incorrect effective light diameter")
    rgb = sky["atmosphere_light_color"][:3]
    if main["color_linear"] != rgb or math.dist(job["sun_rgb"], [v/max(rgb) for v in rgb]) > 1e-6:
        raise ValueError("Incorrect key light color")
    return "solar" if slot == 9 else "template_fallback" if slot is None else "other_body"


def _fog(sky, env, job):
    row, = env["components"]["fog"]
    values = row["values"]
    if row["entity"] != env["fog_reference_entity"] or values != sky["weather"]["fog"]:
        raise ValueError("Fog does not match the computed weather")
    height, offset, density = values["fog_parameters"]
    if height <= 0 or density < 0 or values["near_ground_fog_density"] < 0:
        raise ValueError("Invalid fog height or density")
    extinction = density / height * math.exp(max(-40., min(40., -offset / height)))
    fog = job["fog"]
    if (not math.isclose(fog["height_falloff"], 10 / (height*math.log(2)))
            or not math.isclose(fog["density"], 10*extinction / math.log(2)**2)
            or len(fog["color"]) != 3 or min(fog["color"]) < 0):
        raise ValueError("Invalid UE fog conversion")


def _clouds(groups, job, textures):
    dynamic = groups["volumetric_clouds_dynamic"][0]["values"]
    low = dynamic["cloud_coverage"] * dynamic["cloud_density_multiplier"] * dynamic["cloud_height_mult"] > 0
    high = dynamic["high_alt_cloud_coverage"] > 0
    if not (low or high):
        if "clouds" in job:
            raise ValueError("Cloud layer added to a clear sky")
        return "clear"
    clouds = job["clouds"]
    maps = _maps(dynamic, clouds)
    if not maps or clouds["low_layer"] != low or bool(clouds["high_coverage"]) != high:
        raise ValueError("Lost cloud layers or cloud map inputs")
    textures.update(resource for _, _, resource, _ in maps)
    return "low_and_high" if low and high else "low_only" if low else "high_only"


def _timed(folder, sky, moving, counts, textures, weather):
    lighting, env, job = _resolve(folder, sky, moving)
    if missing := TIMED_INPUTS - job.keys():
        raise ValueError(f"Missing inputs {sorted(missing)}")
    if job["sky_colors"]["grade_estimate"] != "time_of_day" or "grading" not in env:
        raise ValueError("Lost planetary grading")
    if not lighting.get("atmosphere_lookup"):
        raise ValueError("Missing static atmospheric lookup")
    job["terrain"] = {"height_file": "test.u16"}
    # Recover the weather controls with the same consistency checks used
    # by the importer. No real terrain or zone layout is needed here.
    info = {}
    plane = _weather_plane(*weather, env, sky["weather"]["fog"], info)
    if plane is None or env["weather_phase"]["night_amount"] != sky["weather"]["night_amount"]:
        raise ValueError(f"Lost generated weather plane or phase: {info}")
    include = plane["density"] > 0. and plane["height_m"] > 0.
    counts["weather_volume" if include else "no_volume"] += 1
    bind_ground_mist(job, {"lighting": lighting}, {"width":512, "height":512} if include else None)
    profile = job["fog"].get("ground_mist", {})
    if not 0 <= job["sky_colors"]["sky_weight"] <= 1 or not .5 <= job["sky_colors"]["ground_light_scale"] <= 1:
        raise ValueError("Unbounded sky or ground contribution")
    if include != ("volume" in profile) or not all(0 <= c <= 8 for c in
            profile.get("radiance", []) + profile.get("volume", {}).get("light_rgb", [])):
        raise ValueError("Invalid terrain-following fog")
    if profile and job["fog"]["mist"]["second_density"]:
        raise ValueError("Double ground fog")
    groups = env["components"]
    exposure = groups["auto_exposure"][0]["values"]
    if not exposure["exposure_auto_enabled"] or exposure["exposure_target"] <= 0:
        raise ValueError("Invalid auto exposure")
    if groups["global_lighting"][0]["entity"] != groups["atmosphere"][0]["entity"]:
        raise ValueError("Mismatched atmosphere and ambient light")
    night = sky["night_amount"]
    if not 0 <= night <= 1 or job["sky_colors"]["night_amount"] != night:
        raise ValueError("Invalid night weight")
    _fog(sky, env, job)
    source = _axes(sky, lighting, env, job)
    layers = _clouds(groups, job, textures)
    counts[source] += 1
    counts[layers] += 1
    counts["day" if night == 0 else "night" if night == 1 else "partial_night_weight"] += 1
    counts["checked"] += 1
    return dict(night_amount=night, light_source=sky["light_source_slot"], cloud_layers=layers,
                key_direction=tuple(round(x, 5) for x in job["sun_direction"]),
                solar_direction=tuple(round(x, 5) for x in sky["sun_light_direction"]),
                fog_parameters=tuple(sky["weather"]["fog"]["fog_parameters"]))


def check():
    config = GenerationConfig(ROOT / "build/independent-config/data")
    settings = json.loads((ROOT / "settings.json").read_bytes())
    ids = {planet.u64(k) for planet in config.planets.values() for k in (0xc0, 0xc8, 0xd0, 0x360)}
    entities = _extract(ids | {id_string64(_DYNAMIC)}, "entity", settings)
    palette = {row.u32(0):row for row in config.records("weather_color_set_settings")[0].array(0, 0xd4)}
    counts = {fraction: Counter() for fraction in FRACTIONS}
    changed, textures = Counter(), set()
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        for key, planet in config.planets.items():
            fields = dict(planet_settings=key, planet_name_id=planet.u32(8))
            seconds = None
            samples = []
            try:
                spin = _preview(config, fields, folder)
                assets = _environment_assets(planet, settings, entities)
                weather = config, planet.u64(0x2b0), palette, (planet.u32(0xd8), planet.inline(0xdc, 0xd4))
                for fraction in FRACTIONS:
                    seconds = TIMING["war_seconds"] + fraction*spin
                    sky, moving = _evaluate(config, fields, **dict(TIMING, war_seconds=seconds))
                    sky["environment_assets"] = assets
                    samples.append(_timed(folder, sky, moving, counts[fraction], textures, weather))
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                raise ValueError(f"Planet 0x{key:08x}, war_seconds={seconds}: {exc}") from exc
            for name in samples[0]:
                changed[name] += len({s[name] for s in samples}) > 1
        if any(c["checked"] != 438 for c in counts.values()):
            raise ValueError("Expected all 438 planet rows from build 25480438")
        if changed["solar_direction"] != len(config.planets):
            raise ValueError("Expected solar motion on each planet")
        total = sum(counts.values(), Counter())
        if not all(total[k] for k in ("day", "night", "clear", "low_and_high", "solar", "other_body",
                                     "template_fallback")) or not all(changed.values()):
            raise ValueError(f"Missing temporal or weather coverage: {total}, changed={changed}")
        paths = _textures(textures, Path(settings["game"]).resolve(), Path(settings["filediver"]).resolve(), folder)
        if missing := textures - paths.keys():
            raise ValueError(f"Missing weather textures: {sorted(missing)}")
    return dict(build=25480438, timing=TIMING, preview_checked=len(config.planets),
                by_spin_fraction=counts, counts=total, planets_with_changes=changed,
                cloud_textures=len(paths), rendering_checked=False)


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
