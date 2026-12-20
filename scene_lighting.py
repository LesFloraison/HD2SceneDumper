"""Map observed mission radiances to an editable, fixed-exposure UE scene.

The reference scale below is a display calibration, not a lux conversion.
Keep the unmodified values and their provenance in report.environment.
"""
import math

from atmosphere_lookup import estimate_atmosphere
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


def _ground_mist(fog, source):
    """Near-ground term of volumetric_fog_calculate, build 25480438.

    The game lights this term with the atmospheric lookup, a shadow test
    and local fog volumes. Approximate that irradiance from the same sky,
    light and ambient parameters that drive the rest of the UE scene.
    """
    height = _value(fog, "near_ground_fog_height", 0., 0., 200.)
    density = _value(fog, "near_ground_fog_density", 0., 0., 1.)
    color = _color(fog, "near_ground_fog_color", None)
    if not height or not density or color is None:
        return None
    curve = _value(fog, "near_ground_fog_curve", 1., .1, 10.)
    noise = _value(fog, "near_ground_fog_noise_amount", 0.)
    # cb6[1].z remaps to mean extinction in this permutation, not a
    # multiplier on the coordinates of a procedurally invented noise map.
    noise_weight = (1. + 3.*noise**4) * (.71 - .7*noise) / (1. - .7*noise)
    radiance = [_clamp(v*s, 0., 8.) for v, s in zip(color, source)]
    return dict(height_m=height, curve=curve, density_per_m=density, noise_amount=noise,
                noise_weight=noise_weight, radiance=radiance)


def bind_ground_mist(job, report, volume=None):
    """Only replace the preview layer when the job owns a real height field."""
    terrain = job.get("terrain")
    fog = job.get("fog", {})
    if "mist" not in fog:
        return
    profile = fog["mist"].pop("ground_profile", None)
    if not terrain or not terrain.get("height_file"):
        return
    lookup = report["lighting"].get("atmosphere_lookup")
    if volume and lookup:
        if not profile:
            profile = dict(height_m=1., curve=1., density_per_m=0., noise_amount=0.,
                           noise_weight=0., radiance=[0.]*3)
        colors = job["sky_colors"]
        factor = SURFACE_SCALE * colors["exposure_adaptation"] * colors["ground_light_scale"]
        # t4 is a local albedo. Use the source *before* applying the
        # distant fog's albedo, since the latter is already accounted for.
        # Use a diffuse estimate of incident light for near, shadowed
        # media. UE also scatters the directional light in these voxels.
        phase = max(0., lookup["mean_phase"] - 1./(4.*math.pi))
        shadow = lookup["fog_light_transmittance"]
        light = [_clamp((c - k*phase*shadow)*factor, 0., 8.)
                 for c, k in zip(lookup["fog_source_rgb"], lookup["light_rgb"])]
        profile["volume"] = dict(volume, light_rgb=light)
    if not profile:
        return
    fog["ground_mist"] = profile
    fog["mist"]["second_density"] = 0.
    report["lighting"]["ground_mist"] = dict(**profile, source="terrain_height",
        shader="0x693305af922bbc1f", integration_limit_m=200, lighting_approximate=True)


def _profile(environment, main, job, fog, lookup):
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
    scale = _value(air, "atmosphere_intensity", 3., 0., 12.)/3.
    floor = _value(air, "atmosphere_minimum_light", 0.)
    saturation = _value(air, "atmosphere_saturation", 1., 0., 2.)
    target = (_value(auto, "exposure_target", .25, .125, .5)
              if auto.get("exposure_auto_enabled") is True else .25)
    # Outdoor white point from the existing matched daylight reference. A
    # bounded eye-adaptation estimate preserves the separation of day and night.
    relative = _clamp(peak/34., 0., 16.)
    adaptation = 1.
    if auto.get("exposure_auto_enabled") is True:
        # Fixed UE exposure has no previous frames. Estimate partial
        # adaptation with a geometric mean of daylight and current light.
        if lookup:
            minimum = _value(auto, "exposure_environment_luminance_min", .035, .02, 1.)
            adaptation = _clamp(math.sqrt((target/.25) / max(minimum, relative)), .4, 6.)
        else:
            adaptation = _clamp(max(.02, relative)**(-.38), .4, 3.) * math.sqrt(target/.25)
    key = SURFACE_SCALE * min(peak, 34.*16) * adaptation
    # Approximate the missing history with the exposed hemisphere relative
    # to 18% grey. UE captures the visible sky for indirect light as well.
    # Bound the capture and the additional ground pass separately to avoid
    # counting bright ambient light twice, especially on reflective terrain.
    sky_weight = 0.
    if lookup:
        ambient_luma = sum(c*w for c,w in zip(lookup["sky_rgb"], (.2127,.7152,.0721)))
        sky_weight = _clamp(ambient_luma * SURFACE_SCALE * adaptation / .18)
    ground_scale = 1.-.5*sky_weight
    brightness = _clamp(.75 * key / 1.55 + floor, .045, 1.8)
    # Only the RGB Rayleigh source contributes to the game's hemispheric
    # ambient lookup. UE already handles angular Mie scattering separately.
    sky = [_clamp(r*scale*1.25*(1.+.4*sky_weight), 0., 8.) for r in ray]
    cold = _clamp((ambient[2]-ambient[0])/.69)*(1.-night)
    rgb = job["sun_rgb"]
    if lookup and not main["solar"]:
        # The alternate key light tints UE's single-light sky capture.
        # The game's atmospheric lookup still uses the solar direction.
        # Undo part of that extra tint while retaining UE's directional sky.
        mean = sum(rgb)/3.
        sky = [_clamp(c*math.sqrt(mean/max(k,.15)), 0., 8.) for c,k in zip(sky, rgb)]
    if fog:
        if lookup:
            # The lookup includes the angular mean of the main light and
            # the ambient sky. Apply the UE exposure scale exactly once.
            factor = SURFACE_SCALE * adaptation
            # Split off the forward peak. UE adds directional scattering
            # separately to the isotropic distant fog. Ground contact uses
            # the shaded source when the local shadow field isn't available.
            ambient_weight = _value(global_light, "fog_light_ambient_intensity", 0., 0., 2.)
            phase = lookup["mean_phase"] * lookup["fog_light_transmittance"]
            forward = _value(fog, "fog_forwardscatter_phase", .5, 0., .99)
            scatter = forward**2 * (1.-_value(fog, "fog_backscatter_lerp", 0.))
            color = [_clamp((c - l*scatter*phase/max(.001, phase+ambient_weight))*factor, 0., 8.)
                     for c, l in zip(lookup["fog_rgb"], lookup["fog_direct_rgb"])]
            source = [max(0., c - l*phase)*factor*ground_scale
                      for c, l in zip(lookup["fog_source_rgb"], lookup["light_rgb"])]
        else:
            tint = _color(global_light, "fog_ambient_tint", [1.]*3, 2.)
            color = [c*t*brightness*(.64+cold*k)
                     for c,t,k in zip(job["fog"]["color"],tint,(-.1,-.05,.21))]
            indirect = _value(global_light, "fog_light_ambient_intensity", 0., 0., 2.)
            sun = _value(fog, "fog_sun_intensity", 0., 0., 8.)
            source = [c/math.pi + k*brightness*sun*(indirect + 1./(4.*math.pi))
                      for c,k in zip(color, rgb)]
        job["fog"].update(color=color, mist=_mist(fog, color, brightness, rgb))
        ground = _ground_mist(fog, source)
        if ground:
            job["fog"]["mist"]["ground_profile"] = ground

    # UE's fixed film response crushes unlit surfaces in low light. Lift
    # the toe gradually with adaptation, keeping the neutral white point.
    toe = .07 * _clamp(math.log2(adaptation) / 2.) if lookup else 0.
    gamma = ([1.07 + toe - cold*d for d in (.0, .03, .07)] if lookup
             else [1.07+.135*cold, 1.07+.08*cold, 1.07+.01*cold])
    return dict(approximate=True, model="captured_surface_v1",
                diffuse=ambient, sky=sky, sun_intensity=key,
                sky_intensity=(1.5+.45*cold+.35*night)*(1.-.4*sky_weight), aerial_scale=.65-.2*cold,
                sky_weight=sky_weight, ground_light_scale=ground_scale,
                gain=[(1.+k*cold)*(1.-.13*sky_weight) for k in (-.155,-.06,.245)],
                gamma=gamma,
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
    computed = (env.get("source") == "planet_settings"
                and env.get("sun_evidence", {}).get("direction_verified") is True)
    main = env.get("main_light") if computed or env.get("source") == "main_world_shading_environment" else None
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
    lookup = estimate_atmosphere(env, job.get("camera")) if fog else None
    if lookup:
        lighting["atmosphere_lookup"] = lookup
    job["sky_colors"] = lighting["sky_colors_preview"] = _profile(env, main, job, fog, lookup)
    clouds = resolve_clouds(env)
    if clouds:
        job["clouds"] = lighting["clouds_preview"] = clouds
