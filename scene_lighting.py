"""Map observed mission radiances to an editable, fixed-exposure UE scene.

The reference scale below is a display calibration, not a lux conversion.
Keep the unmodified values and their provenance in report.environment.
"""
import math

from cloud_rendering import resolve_clouds
from environment_settings import _number, _vector

SURFACE_SCALE = 1.55 / 34.


def local_light_preview(lights, profile):
    """Assume inverse-square attenuation. Cap bright emitters for fixed EV."""
    factor = SURFACE_SCALE * profile.get("exposure_adaptation", 1.)
    return [dict(light, candela=min(light["intensity"]*factor, 500.)) for light in lights]


def _clamp(x, lo=0., hi=1.):
    return min(hi, max(lo, x))


def _value(values, key, default, lo=0., hi=1.):
    x = values.get(key)
    return _clamp(x, lo, hi) if _number(x) else default


def _color(values, key, default, hi=8.):
    rgb = values.get(key)
    if (_vector(rgb, 3) or _vector(rgb, 4)) and min(rgb[:3]) >= 0:
        return [min(v, hi) for v in rgb[:3]]
    return default


def _single(components, name, entity=None):
    rows = [r for r in components.get(name, []) if entity is None or r["entity"] == entity]
    return rows[0]["values"] if len(rows) == 1 else {}


def _grading(environment):
    values = environment.get("grading", {}).get("values", {})
    grade = {}
    for name, default, lo, hi in (("contrast", 1., .6, 1.4), ("saturation", 1., .5, 1.5),
                                  ("exposure", 1., .5, 2.), ("temperature", 0., -50., 50.),
                                  ("tint", 0., -50., 50.)):
        grade[name] = _value(values, "pcg_"+name, default, lo, hi)
    return grade


def _mist(fog, color, brightness, sun_rgb):
    """Bound a second world-height layer, plus shadowed scattering near the camera.

    The engine's second exponential layer cannot follow terrain. Anchor it to
    mission zero and broaden thin films so lower valleys don't become opaque.
    """
    height = _value(fog, "near_ground_fog_height", 0., 0., 200.)
    density = _value(fog, "near_ground_fog_density", 0., 0., 1.)
    curve = _value(fog, "near_ground_fog_curve", 1., .1, 10.)
    ground = _color(fog, "near_ground_fog_color", color, 1.)
    phase = _value(fog, "fog_forwardscatter_phase", .5, -.9, .9)
    back = _value(fog, "fog_backscatter_phase", 0., -.9, .9)
    t = _value(fog, "fog_backscatter_lerp", 0.)
    sun = _value(fog, "fog_sun_intensity", 0., 0., 8.)
    dust = _value(fog, "fog_dustiness", 0.)
    return dict(second_density=.035*density if height else 0.,
                second_falloff=10 / (max(18., height / curve) * math.log(2)),
                second_offset_cm=height*100,
                scattering=_clamp((1-t)*phase - t*back, -.85, .85),
                extinction=.85 + dust*.35, albedo=[_clamp(.55 + .45*v) for v in ground],
                emissive=[v*.00016 for v in color],
                directional=[v*brightness*.016*sun for v in sun_rgb],
                exponent=2. + 14.*phase**2)


def _profile(environment, main, job, fog):
    """One transfer function for all planets, including non-solar key lights."""
    components = environment["components"]
    tod = _single(components, "time_of_day_utility")
    air = _single(components, "atmosphere")
    global_light = _single(components, "global_lighting", components["atmosphere"][0]["entity"])
    auto = _single(components, "auto_exposure")
    grade = _grading(environment)
    night = _value(tod, "night_amount", 0. if main["solar"] else 1.)
    # Use the surface radiance after weather and atmospheric extinction. UE
    # solves for the incident RGB after constructing its SkyAtmosphere.
    peak = max(main["color_linear"])
    ambient = _color(global_light, "ambient_diffuse_tint", [1.]*3, 1.)
    ray = _color(air, "rayleigh_tint_hax", [1.]*3)
    mie = _color(air, "mie_tint_hax", ray)
    scale = _value(air, "atmosphere_intensity", 3., 0., 12.)/3.
    floor = _value(air, "atmosphere_minimum_light", 0.)
    saturation = _value(air, "atmosphere_saturation", 1., 0., 2.)
    target = (_value(auto, "exposure_target", .25, .125, .5)
              if auto.get("exposure_auto_enabled") is True else .25)
    # Outdoor white point from the existing matched daylight reference. A
    # bounded eye-adaptation estimate preserves the separation of day and night.
    relative = _clamp(peak/34., 0., 16.)
    adaptation = (_clamp(max(.02, relative)**(-.38), .4, 3.) * math.sqrt(target/.25)
                  if auto.get("exposure_auto_enabled") is True else 1.)
    key = SURFACE_SCALE * min(peak, 34.*16) * adaptation
    brightness = _clamp(.75 * key / 1.55 + floor, .045, 1.8)
    # Tints are RGB, W is preserved only in the source. The UE sky capture
    # already integrates Rayleigh/Mie scattering and the directional light.
    sky = [_clamp((.9*r+.1*m)*scale*1.25, 0., 6.) for r, m in zip(ray, mie)]
    cold = _clamp((ambient[2]-ambient[0])/.69)*(1.-night)
    rgb = job["sun_rgb"]
    if fog:
        color = job["fog"]["color"]
        tint = _color(global_light, "fog_ambient_tint", [1.]*3, 2.)
        color = [c*t*brightness*(.64+cold*k) for c,t,k in zip(color,tint,(-.1,-.05,.21))]
        job["fog"].update(color=color, mist=_mist(fog, color, brightness, rgb))

    return dict(approximate=True, model="captured_surface_v1",
                diffuse=ambient, sky=sky, sun_intensity=key,
                sky_intensity=1.5+.45*cold+.35*night, aerial_scale=.65-.2*cold,
                gain=[1.-.155*cold, 1.-.06*cold, 1.+.245*cold],
                gamma=[1.07+.135*cold, 1.07+.08*cold, 1.07+.01*cold],
                saturation=_clamp((.92-.245*cold)*grade["saturation"]*(.9+.1*saturation),.5,1.45),
                contrast=_clamp((.985-.085*cold)*grade["contrast"],.7,1.3),
                # UE 5.6's default fixed project exposure includes a +1 EV bias.
                exposure_bias=1.+math.log2(grade["exposure"]), bloom=.045,
                temperature=6500.+grade["temperature"]*35., tint=grade["tint"]*.005,
                night_amount=night, exposure_adaptation=adaptation,
                grade_estimate="time_of_day" if "grading" in environment else "neutral")


def configure_lighting(job, report):
    """Add the best corroborated lighting to a fresh job. Keep legacy inputs valid."""
    lighting, env = report["lighting"], report["environment"]
    if lighting.get("sun_direction"):
        job["sun_direction"] = lighting["sun_direction"]
    main = env.get("main_light") if env.get("source") == "main_world_shading_environment" else None
    rgb = main["color_linear"] if main else env.get("sun_color_linear")
    if rgb:
        job["sun_rgb"] = [v / max(rgb) for v in rgb]
    angle = main.get("angular_diameter_degrees") if main else env.get("sun_angular_diameter_degrees")
    if angle:
        job["sun_angle"] = angle
    if main and not main["solar"]:
        job["suppress_sun_disc"] = True
    components = env.get("components", {})
    sky = components.get("atmosphere", [])
    if len(sky) == 1 and sky[0]["values"].get("atmosphere_enabled") is True and sky[0].get("scattering"):
        job["atmosphere"] = sky[0]["scattering"]
    fog = {}
    for row in components.get("fog", []):
        if (row["entity"] == env.get("fog_reference_entity") and row.get("height_fog_ue")
                and row["values"].get("fog_enabled") is True):
            color = _color(row["values"], "fog_color", None)
            if color:
                fog = row["values"]
                job["fog"] = dict(**row["height_fog_ue"], color=color)
    if not main or "atmosphere" not in job:
        return
    job["sky_colors"] = lighting["sky_colors_preview"] = _profile(env, main, job, fog)
    clouds = resolve_clouds(env)
    if clouds:
        job["clouds"] = lighting["clouds_preview"] = clouds
