"""Ordinary day and night weather on build 25480438, evaluated offline."""
import math

from generation_sky import _select
from mission_objectives import _advance, _f32
from stingray_hash import id_string64


def _schedule(scenario):
    # +100FD20 copies 48-byte records. +FE4000 skips event-only entries.
    steps = []
    for index, row in enumerate(scenario.array(0x20, 48)):
        hold, fade = row.f32(0x20), row.f32(0x24)
        if row.u8(0x2c) & 1 or hold + fade == 0:
            continue
        if row.u64(0x18):
            raise ValueError("Nested weather scenarios are unsupported")
        if hold < 0 or fade <= 0 or not math.isfinite(hold + fade):
            raise ValueError("Unsupported weather transition duration")
        day = row.u64(8)
        steps.append(dict(index=index, step_id=f"0x{row.u32(0):08x}",
                          day=f"0x{day:016x}", night=f"0x{row.u64(0x10) or day:016x}",
                          hold_seconds=hold, transition_seconds=fade))
    if not steps:
        raise ValueError("Empty weather cycle")
    return steps


def _phase(steps, elapsed):
    # +FE4027 includes the right endpoint. The original calculation divides
    # by transition / duration first, then by duration, both in float32.
    start = 0.
    for i, step in enumerate(steps):
        hold, fade = step["hold_seconds"], step["transition_seconds"]
        duration = _f32(hold + fade)
        end = _f32(start + duration)
        if elapsed <= end:
            width = _f32(_f32(duration - hold) / duration)
            into = max(0., _f32(_f32(elapsed - start) - hold))
            return i, _f32(_f32(into / width) / duration)
        start = end
    raise ValueError("Weather time outside scenario")


def _lerp(a, b, t):
    return _f32(_f32(a * _f32(1. - t)) + _f32(b * t))


def _color(row, field, slot, palette, planet_set, width=3):
    # +FE4FF0. A nonnegative first component is an authored RGB triple.
    # Otherwise consult the planet and then the weather-specific color set.
    if field is not None and row.f32(field) >= 0:
        return [row.f32(field + 4*k) for k in range(width)]
    color = None
    for key, inline in (planet_set, (row.u32(0xdc), row.inline(0x248, 0xd4))):
        if key and palette is None:
            return None
        if key and key not in palette:
            raise ValueError(f"Unknown weather color set 0x{key:08x}")
        source = palette[key] if key else inline
        if source.f32(slot) >= 0:
            color = [source.f32(slot + 4*k) for k in range(width)]
    return color


_CLOUDS = {0x28: "cloud_density_multiplier", 0x2c: "cloud_coverage", 0x34: "cloud_start_height",
           0x38: "cloud_height_mult", 0x70: "high_alt_cloud_coverage", 0x8c: "high_alt_shadow_intensity",
           0x90: "high_alt_cloud_shadow_total_distance", 0x94: "high_alt_cloud_sharpness"}
_SHADOWS = {0x54: "cloud_shadows_density", 0x58: "cloud_shadows_density_offset",
            0x5c: "cloud_shadows_opacity"}
_CLOUD_MAPS = {0x20: "volumetric_cloud_weather_map", 0x68: "volumetric_high_altitude_weather_map",
               0x78: "volumetric_high_altitude_clouds"}
_TINTS = ("ambient_diffuse_tint", "ambient_diffuse_ground_bounce_tint",
          "fog_ambient_tint", "fog_ambient_ground_bounce_tint")
_LINEAR = (*_CLOUDS, *_SHADOWS, 0x30, 0x60, 0x64, 0xbc, 0xc0, 0xc4, 0x214, 0x218,
           0x98, 0xac, 0xb0, 0xb4, 0xb8, 0x13c, 0x140, 0x144, 0x148)
_OPTICAL = (0xc8, 0xcc, 0xd0, 0xd4, 0xd8)
_PARTICLES = (0xa8, 0x150, 0x154, 0x158)
_COLORS = ((0x9c, 0x1c), (0x130, 0x40), (0x230, 0x4c), (0x15c, 0x28),
           (0x168, 0x58), (0x174, 0x64))


def _controls(row, palette, planet_set):
    values = {k: row.f32(k) for k in _LINEAR + _OPTICAL + _PARTICLES}
    values[0x14c] = row.u16(0x14c)
    # Negative high coverage inherits the authored 0.5 on the dynamic
    # environment (all 30 planet entities in this build), before blending.
    if values[0x70] < 0:
        values[0x70] = .5
    for override, base in ((0x60, 0x54), (0x64, 0x5c)):
        if values[override] < 0:
            values[override] = values[base]
    values["cloud_color"] = _color(row, 0x3c, 4, palette, planet_set)
    for i, name in enumerate(_TINTS):
        values[name] = _color(row, None, 0xa4 + 12*i, palette, planet_set)
    for field, slot in _COLORS:
        values[field] = _color(row, field, slot, palette, planet_set, 1 if field == 0x174 else 3)
    return values


def _blend(a, b, t):
    # +FE5280 interpolates the original weather controls. The engine does
    # this for both timeline pairs and again for the day/night transition.
    next_density = _f32(b[0x98] * t)
    density = _f32(_f32(a[0x98] * (1. - t)) + next_density)
    optical = _f32(next_density / (density + .0001))
    dust = _f32(t ** _f32(1. / 3.))
    values = {}
    for keys, weight in ((_LINEAR, t), (_OPTICAL, optical), (_PARTICLES, dust)):
        values.update({k: _lerp(a[k], b[k], weight) for k in keys})
    values[0x14c] = int(_lerp(a[0x14c], b[0x14c], dust))
    minimum = _f32(.001)
    brightness = _f32(b[0x14c] / max(minimum, a[0x14c])) * _f32(b[0x154] / max(minimum, a[0x154]))
    particle_color = min(1., max(0., _f32(_f32(brightness) * t)))
    for k, weight in ((0x9c, optical), (0x130, t), (0x230, t), (0x15c, particle_color),
                      (0x168, optical), (0x174, optical), ("cloud_color", t),
                      *((name, t) for name in _TINTS)):
        x, y = a[k], b[k]
        values[k] = None if x is None or y is None else [_lerp(u, v, weight) for u, v in zip(x, y)]
    return values


def _lighting(values, atmosphere, sunset, night, pair, t):
    """Project the active palette and cloud banks into the shared environment schema."""
    def phase(offset, stride=4):
        a, b, c = (atmosphere.f32(offset + stride*i) for i in range(3))
        return _lerp(_lerp(a, b, sunset), c, night)

    lighting = dict(fog_light_ambient_intensity=values[0xc4])
    for name, offset, multiplier in zip(_TINTS, (0xb4, 0xc0, 0xcc, 0xd8), (0x214, 0x218, 0xbc, 0xc0)):
        if values[name] is not None:
            lighting[name] = values[name] + [_f32(phase(offset) * values[multiplier])]
    cloud = dict(cloud_beer=values[0x30])
    if values["cloud_color"] is not None:
        cloud["cloud_color"] = [_f32(x*phase(0x7c + 4*i, 12))
                                for i, x in enumerate(values["cloud_color"])] + [1.]
    dynamic = {name: values[k] for k, name in _CLOUDS.items()}
    shadow = {name: values[k] for k, name in _SHADOWS.items()}
    for override, base in ((0x60, 0x54), (0x64, 0x5c)):
        shadow[_SHADOWS[base]] = _lerp(values[base], values[override], sunset * (1. - night))
    # The GPU maps use two slots. Use chronological order with the matching
    # weight, independent of which slot was swapped on earlier frames.
    dynamic["weather_map_lerp"] = t
    for idx, row in enumerate(pair):
        for field, name in _CLOUD_MAPS.items():
            resource = row.u64(field) or id_string64("content/art_shared/textures/black_all_channels_dummy")
            dynamic[name + str(idx)] = f"0x{resource:016x}"
    return dict(global_lighting=lighting, volumetric_clouds_dynamic=dynamic,
                volumetric_clouds_lighting=cloud, volumetric_clouds_shadows=shadow)


def _shader(values, fog_multiplier, atmosphere):
    # +78F24C..+78F396 converts weather controls into shader parameters.
    steepness = min(1., max(0., _f32(values[0xb4] / 2.5)))
    falloff = _lerp(300., 50., steepness)
    # The shader uploader uses the six-place constant 0x3f317215.
    offset = _f32(_f32(falloff * _f32(.693147)) - values[0xb0])
    fog = dict(fog_enabled=True, fog_parameters=[falloff, offset, values[0x98]],
               fog_dustiness=values[0xa8], fog_noise_amount=values[0xac],
               fog_sun_intensity=_f32(fog_multiplier * values[0xd8]),
               fog_shadow_intensity=values[0xb8],
               fog_light_pollution=[values[k] for k in range(0xc8, 0xd8, 4)],
               fog_forwardscatter_phase=atmosphere.f32(0x70),
               fog_backscatter_phase=atmosphere.f32(0x74),
               fog_backscatter_lerp=atmosphere.f32(0x78),
               near_ground_fog_height=values[0x13c], near_ground_fog_curve=values[0x140],
               near_ground_fog_density=_f32(values[0x144] * _f32(.1)),
               near_ground_fog_noise_amount=values[0x148])
    effects = dict(weather_effect_amount=values[0x14c],
                   weather_effect_billboard_size=values[0x150],
                   weather_effect_billboard_opacity=values[0x154],
                   weather_effect_dustiness=values[0x158])
    for target, name, field in ((fog, "fog_color", 0x9c),
                                (fog, "near_ground_fog_color", 0x130),
                                (fog, "zone_fog_tint", 0x230),
                                (effects, "weather_effect_color", 0x15c)):
        if values[field] is not None:
            target[name] = values[field]+[1.]
    return fog, effects


def weather_context(config, fields, accepted_seed, sky):
    """Resolve a static cycle and evaluate both sky phases when timed."""
    planet = config.planet(fields["planet_settings"])
    name = fields["planet_name_id"]
    if name != planet.u32(8):
        raise ValueError("Weather seed disagrees with planet name key")
    variant = fields.get("flag_c5", 0)
    if type(variant) is not int or variant not in (0, 1):
        raise ValueError("Expected flag_c5 to be 0 or 1 for weather")
    key = planet.u64(0x2b0 + variant * 8)
    scenarios = [q for q in config.records("scenario_settings") if q.u64(0) == key]
    if len(scenarios) != 1:
        raise ValueError(f"Missing or duplicate weather scenario 0x{key:016x}")
    steps = _schedule(scenarios[0])
    cycle = sum(q["hold_seconds"] + q["transition_seconds"] for q in steps)
    # +FE3D83 uses the accepted attempt seed. This MMIX draw keeps all
    # 32 high bits in double until the clock has been wrapped to one cycle.
    offset = (_advance((name + accepted_seed + 0x4815) & 0xffffffff) >> 32) * 2.**-32
    planet_set = (planet.u32(0xd8 + variant * 0x100), planet.inline(0xdc + variant * 0x100, 0xd4))
    context = dict(scenario_id=f"0x{key:016x}", cycle_seconds=cycle, steps=steps,
                   planet_color_set=f"0x{planet_set[0]:08x}", phase_offset_seconds=offset * cycle,
                   time_resolved=False, fog={}, weather_settings={})
    if sky.get("war_seconds") is None:
        return context
    clock = sky["war_seconds"]
    if not math.isfinite(clock) or clock < 0:
        raise ValueError("Invalid weather clock")
    night = sky.get("night_amount", 0.)
    if not 0. <= night <= 1.:
        raise ValueError("Night weather weight outside [0, 1]")
    night = _f32(night)
    elapsed = _f32(_f32(math.fmod(clock / cycle + offset, 1.)) * cycle)
    i, t = _phase(steps, elapsed)
    current, following = steps[i], steps[(i + 1) % len(steps)]
    rows = {q.u64(0): q for q in config.records("weather_settings")}
    try:
        table, = config.records("weather_color_set_settings")
    except FileNotFoundError:
        palette = None
    else:
        palette = {q.u32(0): q for q in table.array(0, 0xd4)}

    def endpoints(phase):
        try:
            return tuple(rows[int(q[phase], 16)] for q in (current, following))
        except KeyError as exc:
            raise ValueError(f"Unknown {phase} weather 0x{exc.args[0]:016x}") from exc

    def timeline(pair):
        a, b = pair
        return _blend(_controls(a, palette, planet_set), _controls(b, palette, planet_set), t)

    # +FE490D, +FE4A0D, +FE4A47. The night pass still uses the nonlinear
    # optical and dust weights at a night amount of 1.
    day = endpoints("day")
    values = timeline(day)
    if night:
        values = _blend(values, timeline(endpoints("night")), night)
    _, _, template, _, _, atmosphere = _select(config, fields)
    # +10272AE and +FE1A0A. Fog follows the selected sky light. With no
    # projected source the primary's own multiplier is the default.
    fog, effects = _shader(values, sky.get("fog_sun_multiplier", template.f32(0xc0)), atmosphere)
    if values[0x168] is not None and values[0x174] is not None:
        context["celestial_light_multiplier"] = [_f32(x*values[0x174][0]) for x in values[0x168]]
    # The actual offsets accumulate wind history. Keep the asset origins
    # and flag the missing motion instead of inventing an F9 frame.
    # Both night captures with distinct day/night texture IDs retained
    # the day map pair. Only the numeric controls blend towards night.
    context["cloud_map_phase"] = "day"
    context["cloud_offset_source"] = "static_entity"
    context["lighting"] = _lighting(values, atmosphere, sky.get("sunset_amount", 0.), night, day, t)
    context.update(phase_seconds=elapsed, step_index=current["index"],
                   next_step_index=following["index"], transition_amount=t, night_amount=night,
                   time_resolved=True, color_table_available=palette is not None,
                   fog=fog, weather_settings=effects)
    return context
