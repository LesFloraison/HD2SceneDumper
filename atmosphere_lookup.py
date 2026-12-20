"""Static approximation of atmospheric lookup entries in game build 25480438.

Inputs come from environment_settings.resolve_lighting. All returned RGBs are
linear renderer values before exposure, with no UE/lux conversion or LDR clamp.
The original textures, temporal accumulation and final exposure are unknown.
"""
import math

import numpy as np

from environment_settings import _number


_LUMA = np.array([.2127, .7152, .0721])
_UE_AXIS = np.array([1., -1., 1.])
_SAMPLES = 192


def _array(values, size, low=0., high=65504.):
    if (not isinstance(values, (list, tuple)) or len(values) != size
            or not all((_number(x) or isinstance(x, np.floating)) and low <= x <= high for x in values)):
        raise ValueError("Invalid vector")
    return np.asarray(values, dtype=float)


def _scalar(value, low=0., high=65504.):
    if not _number(value) or not low <= value <= high:
        raise ValueError("Invalid scalar")
    return float(value)


def _color(values, scale=False):
    # Color+scalar is separate in the environment and float3 in the shader.
    # CPU packing isn't captured. Treat fog W as intensity, explicitly an estimate.
    if len(values) == 4:
        rgba = _array(values, 4)
        return rgba[:3] * (rgba[3] if scale else 1.)
    return _array(values, 3)


def _direction(values):
    axis = _array(values, 3, -1.01, 1.01)
    length = np.linalg.norm(axis)
    if abs(length - 1.) > .01:
        raise ValueError("Invalid light axis")
    return axis / length


def _distance(position, direction, radius_squared):
    # The plus sign and rounded radii are from atmospheric_scattering_calculate.
    dot = (position * direction).sum(-1)
    return dot + np.sqrt(np.maximum(.00001, radius_squared + dot**2 - (position**2).sum(-1)))


def _height(position):
    return np.maximum(0., np.linalg.norm(position, axis=-1) - 6360000.)


def _scatter(directions, camera, air, sun, sunlight, space):
    """Integrate the last slice of 0xf8dae03a38458015 along each sky ray.

    Mie extinction affects RGB. The separate Mie source goes to LUT alpha
    which the hemispheric ambience pass doesn't read.
    """
    ray = _array(air["rayleigh_beta"], 3) * 1e-6
    mie = _scalar(air["mie_beta"]) * 1e-6
    scale = _scalar(air["mie_height"], .0001, 1e6)
    floor = (_scalar(air["atmosphere_minimum_light"]) + 3.*space
             + .03*sunlight*(1. - np.clip(4.*sun[2], 0., 1.))**4)
    origin = camera + [0., 0., 6360500.]
    length = _distance(origin, directions, 40704399114240.)[:, None]
    first = np.minimum(length, 100000.)
    rest = np.maximum(0., np.minimum(length, 1000000.) - first)
    # The shader changes step size at index 15 and resets the previous
    # distance to the 100 km split before integrating the outer interval.
    steps = (np.arange(16) + .5) / 16.
    near = first * steps[:-1]
    far = np.minimum(length, first + rest*steps)
    delta = np.hstack((np.diff(near, axis=1, prepend=0.), np.diff(far, axis=1, prepend=first)))
    points = origin + directions[:, None, :] * np.hstack((near, far))[..., None]
    height = _height(points)
    dr = delta * np.exp(np.maximum(-40., -height/8000.))
    dm = delta * np.exp(np.maximum(-40., -height/scale))
    depth = dr.cumsum(1)[..., None]*ray + dm.cumsum(1)[..., None]*mie

    def transmission(direction):
        path = _distance(points, direction, 41990402080768.)
        samples = points[..., None, :] + (path[..., None]*steps)[..., None]*direction
        altitude = _height(samples)
        lr = path * np.exp(np.maximum(-40., -altitude/8000.)).mean(-1)
        lm = path * np.exp(np.maximum(-40., -altitude/scale)).mean(-1)
        return np.exp(np.clip(-(depth + lr[..., None]*ray + lm[..., None]*mie), -40., 40.))

    phase = .059683104 * (1. + (directions @ -sun)**2)
    direct = (transmission(-sun)*dr[..., None]).sum(1) * phase[:, None] * sunlight
    ambient = (transmission(np.array([0., 0., 1.]))*dr[..., None]).sum(1) * floor
    rgb = (direct*_scalar(air["atmosphere_intensity"]) + ambient)*ray*_array(air["rayleigh_tint_hax"], 3)
    return rgb, np.exp(np.maximum(-40., -depth[:, -1, :]))


def _hemisphere(camera, air, sun, sunlight, space):
    # Equal solid angles, deterministic in place of frame-jittered cube samples.
    z = (np.arange(_SAMPLES) + .5) / _SAMPLES
    angle = np.arange(_SAMPLES) * (math.pi*(3. - math.sqrt(5.)))
    radius = np.sqrt(1. - z*z)
    directions = np.column_stack((radius*np.cos(angle), radius*np.sin(angle), z))
    rgb, trans = _scatter(directions, camera, air, sun, sunlight, space)
    saturation = _scalar(air["atmosphere_saturation"])
    sky = np.maximum(0., rgb*saturation + (rgb @ _LUMA)[:, None]*(1. - saturation))
    return (sky + space*trans).mean(0)


def _mean_phase(g):
    """Uniform direction mean of (1-g²) / ((pi+4)*(1+g²-2g*cos+.0001)^1.5)."""
    a = math.sqrt((1. - g)**2 + .0001)
    b = math.sqrt((1. + g)**2 + .0001)
    return 2.*(1. - g*g) / ((math.pi + 4.)*a*b*(a + b))


def _fog(airlight, fog, lighting, tod, main, z, cloud, cloud_trans, terrain, boost):
    """Estimate steady-state lookup[1], [3] and unoccluded mean volumetric source."""
    height, offset, density = _array(fog["fog_parameters"], 3, -1e6, 1e6)
    if height < .0001 or density < 0.:
        raise ValueError("Invalid fog profile")
    tau = density * _scalar(fog["fog_shadow_intensity"]) * math.exp(np.clip(-(z+offset)/height, -40., 40.))
    vertical = tau * (1. - math.exp(max(-40., -10000./height)))
    up = -_direction(main["direction"])[2]
    if abs(up) < .0001:
        up = .0001
    optical = tau*(1. - math.exp(np.clip(-10000.*up/height, -40., 40.)))/up
    shadow = math.exp(max(-40., -optical)) * cloud_trans
    color = _color(fog["fog_color"], scale=True)
    chroma = color / max(.001, color @ _LUMA)
    cloudy = airlight + (cloud[:3] - airlight)*.9*cloud[3]
    target = chroma * (cloudy @ _LUMA) * math.exp(max(-40., -2.*vertical))
    ambient = .5*_color(lighting["fog_ambient_tint"], scale=True) * (
        target + (cloudy - target)*math.exp(max(-40., -3.*vertical)))
    irradiance = _color(main["color_linear"])*shadow + cloud[:3]*cloud[3]
    bounce = .5*_color(lighting["fog_ambient_ground_bounce_tint"], scale=True)*terrain**2*irradiance/math.pi

    # 0x693305af922bbc1f. Replace the per-voxel shadow and both angular
    # lobes with a camera-height transmittance and a solid-angle average.
    # The combined fog volume's W modifies the forward phase in the game.
    # With no volume texture available use the environment dustiness.
    dust = _scalar(fog["fog_dustiness"], 0., 1.)
    mix = _scalar(fog["fog_backscatter_lerp"], 0., 1.)
    forward = _scalar(fog["fog_forwardscatter_phase"], -1., 1.) * (1. - .1*dust)
    back = -_scalar(fog["fog_backscatter_phase"], -1., 1.)
    phase = (1. - mix)*_mean_phase(forward) + mix*_mean_phase(back)
    light = _color(tod["atmosphere_light_color"]) * _scalar(fog["fog_sun_intensity"])
    indirect = (ambient + (chroma*(ambient @ _LUMA) - ambient)*.65*dust + bounce + boost
                + _color(fog["fog_light_pollution"], scale=True))
    direct = light * (_scalar(lighting["fog_light_ambient_intensity"]) + phase*shadow)
    return dict(fog_ambient_rgb=ambient, ground_bounce_rgb=bounce, light_rgb=light,
                fog_indirect_rgb=color*indirect, fog_direct_rgb=color*direct,
                fog_source_rgb=indirect+direct, fog_rgb=color*(indirect+direct),
                fog_light_transmittance=shadow, mean_phase=phase)


def _estimate(environment, camera, space_probe, cloud_average, cloud_transmittance, terrain_albedo):
    groups = environment["components"]
    air_row, = groups["atmosphere"]
    air = air_row["values"]
    entity = environment["fog_reference_entity"]
    if entity is None or entity != air_row["entity"]:
        return None
    fog, = (row["values"] for row in groups["fog"] if row["entity"] == entity)
    lighting, = (row["values"] for row in groups["global_lighting"] if row["entity"] == entity)
    tod_row, = groups["time_of_day_utility"]
    tod = tod_row["values"]
    if (air["atmosphere_enabled"] is not True or fog["fog_enabled"] is not True
            or _scalar(tod.get("time_of_day_overrides_enabled", 1.), 0., 1.) <= .5):
        return None
    missing = ["combined_glow_up", "combined_fog_volumes", "local_and_far_shadows", "temporal_history"]

    def optional(key, value, default):
        if value is not None:
            return value
        missing.append(key)
        return default

    origin = _array(optional("camera", camera, [0.]*6), 6, -1e8, 1e8)[:3]*_UE_AXIS / 100.
    space = _array(optional("space_probe", space_probe, [0.]*3), 3)
    cloud = _array(optional("cloud_average", cloud_average, [0.]*4), 4)
    cloud[3] = min(1., cloud[3])
    cloud_trans = _scalar(optional("cloud_transmittance", cloud_transmittance, 1.), 0., 1.)
    terrain = _array(optional("terrain_albedo_mip4", terrain_albedo, [0.]*3), 3, 0., 1.)
    eclipse = _scalar(optional("sun_eclipsed_amount", tod.get("sun_eclipsed_amount"), 0.), 0., 1.)
    boost = _color(optional("fog_transition_boost", tod.get("fog_ambient_during_transition_color_boost"),
                            [0.]*3), scale=True)
    sun = _direction(tod["sun_light_direction"])
    sunlight = _color(tod["space_sun_light_color"]) * (1. - .97*eclipse)
    sky = _hemisphere(origin, air, sun, sunlight, space)
    estimates = _fog(sky, fog, lighting, tod, environment["main_light"], origin[2], cloud,
                     cloud_trans, terrain, boost)
    estimates.update(sky_rgb=sky, sky_light_rgb=sunlight, sky_light_direction=sun*_UE_AXIS,
                     light_direction=_direction(tod["atmosphere_light_direction"])*_UE_AXIS)
    if any(not np.isfinite(v).all() or np.max(v) > 65504. for v in estimates.values()):
        return None
    return dict(model="static_atmosphere_25480438", approximate=True, missing_inputs=missing,
                samples=_SAMPLES, units="game_linear_before_exposure", direction_space="UE_light_ray",
                fog_w_assumption="linear_multiplier", camera_game_m=origin.tolist(),
                **{k: np.asarray(v).tolist() for k, v in estimates.items()})


def estimate_atmosphere(environment, camera=None, *, space_probe=None, cloud_average=None,
                        cloud_transmittance=None, terrain_albedo=None):
    """Return JSON-ready estimates or None for incomplete/ambiguous inputs.

    camera is UE [X,Y,Z,pitch,yaw,roll] in cm/degrees. Optional runtime
    values are lookup[5] RGB, [2] RGB+coverage, [12].w, and the generated
    terrain albedo mip 4 sample before squaring. Missing radiances use zero,
    missing cloud transmittance uses one. The solar and fog axes may differ.
    fog_rgb is a unit-opacity source, already including mean direct light.
    """
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            return _estimate(environment, camera, space_probe, cloud_average,
                             cloud_transmittance, terrain_albedo)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        return None
