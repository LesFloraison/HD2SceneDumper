"""Ordinary daylight weather on build 25480438, evaluated without a running game."""
import math

from generation_sky import _select
from mission_objectives import _advance, _f32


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


def _color(row, field, slot, palette, planet_set):
    # +FE4FF0. A nonnegative first component is an authored RGB triple.
    # Otherwise consult the planet and then the weather-specific color set.
    if row.f32(field) >= 0:
        return [row.f32(field + k) for k in (0, 4, 8)]
    color = None
    for key, inline in (planet_set, (row.u32(0xdc), row.inline(0x248, 0xd4))):
        if key and palette is None:
            return None
        source = palette[key] if key else inline
        if source.f32(slot) >= 0:
            color = [source.f32(slot + k) for k in (0, 4, 8)]
    return color


def _blend(a, b, t, template, atmosphere, palette, planet_set):
    # +FE5280. Density, optical color and airborne particles use three
    # different interpolation weights.
    def blend(offset, weight=t):
        return _lerp(a.f32(offset), b.f32(offset), weight)

    next_density = _f32(b.f32(0x98) * t)
    density = _f32(_f32(a.f32(0x98) * (1. - t)) + next_density)
    optical = _f32(next_density / (density + .0001))
    dust = _f32(t ** _f32(1. / 3.))
    # +78F24C..+78F396 converts weather controls into shader parameters.
    steepness = min(1., max(0., _f32(blend(0xb4) / 2.5)))
    falloff = _lerp(300., 50., steepness)
    # The shader uploader uses the six-place constant 0x3f317215.
    offset = _f32(_f32(falloff * _f32(.693147)) - blend(0xb0))
    fog = dict(fog_enabled=True, fog_parameters=[falloff, offset, blend(0x98)],
               fog_dustiness=blend(0xa8, dust), fog_noise_amount=blend(0xac),
               fog_sun_intensity=_f32(template.f32(0x104) * blend(0xd8, optical)),
               fog_shadow_intensity=blend(0xb8),
               fog_light_pollution=[blend(k, optical) for k in range(0xc8, 0xd8, 4)],
               fog_forwardscatter_phase=atmosphere.f32(0x70),
               fog_backscatter_phase=atmosphere.f32(0x74),
               fog_backscatter_lerp=atmosphere.f32(0x78),
               near_ground_fog_height=blend(0x13c), near_ground_fog_curve=blend(0x140),
               near_ground_fog_density=_f32(blend(0x144) * _f32(.1)),
               near_ground_fog_noise_amount=blend(0x148))
    count_a, count_b = a.u16(0x14c), b.u16(0x14c)
    effects = dict(weather_effect_amount=int(_lerp(count_a, count_b, dust)),
                   weather_effect_billboard_size=blend(0x150, dust),
                   weather_effect_billboard_opacity=blend(0x154, dust),
                   weather_effect_dustiness=blend(0x158, dust))
    brightness = _f32(count_b / max(.001, count_a)) * _f32(b.f32(0x154) / max(.001, a.f32(0x154)))
    particle_color = min(1., max(0., _f32(_f32(brightness) * t)))
    for target, name, field, slot, weight in (
            (fog, "fog_color", 0x9c, 0x1c, optical),
            (fog, "near_ground_fog_color", 0x130, 0x40, t),
            (fog, "zone_fog_tint", 0x230, 0x4c, t),
            (effects, "weather_effect_color", 0x15c, 0x28, particle_color)):
        x, y = (_color(row, field, slot, palette, planet_set) for row in (a, b))
        if x is not None and y is not None:
            target[name] = [_lerp(u, v, weight) for u, v in zip(x, y)] + [1.]
    return fog, effects


def weather_context(config, fields, accepted_seed, sky):
    """Resolve a static cycle, then evaluate its daylight state if the clock is supplied."""
    planet = config.planet(fields["planet_settings"])
    name = fields["planet_name_id"]
    if name != planet.u32(8):
        raise ValueError("Weather seed disagrees with planet name key")
    variant = int(bool(fields.get("flag_c5")))
    key = planet.u64(0x2b0 + variant * 8)
    scenario, = (q for q in config.records("scenario_settings") if q.u64(0) == key)
    steps = _schedule(scenario)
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
    if sky.get("night_amount", 0.) != 0:
        raise ValueError("Night weather blending is unsupported")
    elapsed = _f32(_f32(math.fmod(clock / cycle + offset, 1.)) * cycle)
    i, t = _phase(steps, elapsed)
    current, following = steps[i], steps[(i + 1) % len(steps)]
    rows = {q.u64(0): q for q in config.records("weather_settings")}
    a, b = (rows[int(q["day"], 16)] for q in (current, following))
    try:
        table, = config.records("weather_color_set_settings")
    except FileNotFoundError:
        palette = None
    else:
        palette = {q.u32(0): q for q in table.array(0, 0xd4)}
    _, _, template, _, _, atmosphere = _select(config, fields)
    fog, effects = _blend(a, b, t, template, atmosphere, palette, planet_set)
    context.update(phase_seconds=elapsed, step_index=current["index"],
                   next_step_index=following["index"], transition_amount=t,
                   time_resolved=True, color_table_available=palette is not None,
                   fog=fog, weather_settings=effects)
    return context
