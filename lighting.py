"""Lighting evidence from captured world units for build 25480438."""

import math


def _vector(value, n):
    return (isinstance(value, list) and len(value) == n
            and all(type(v) in (float, int) and math.isfinite(v) for v in value))


def _time_of_day_light(direction, discs, values):
    """Verify the shadow ray independently of the star visible in the sky.

    As in generation_sky._lighting, the solar flare bisects the bent and
    geometric rays only while the central star is lighting the scene. When
    another body or the planet's fallback is selected the flare stays on
    the star. This can happen in twilight too, so don't key it on the hour.
    """
    atmosphere, solar, flare = (values.get(key + "_light_direction")
                                for key in ("atmosphere", "sun", "flare"))
    for axis in (atmosphere, solar, flare):
        if not _vector(axis, 3) or abs(math.hypot(*axis) - 1) > 1e-5:
            return None
    if math.dist(atmosphere, direction) > 1e-5:
        return None
    midpoint = [x + y for x, y in zip(atmosphere, solar)]
    length = math.hypot(*midpoint)
    midpoint_error = math.dist([v / length for v in midpoint], flare) if length > 1e-5 else None
    matches = [(uid, axis) for uid, axis in discs if math.dist(axis, flare) <= 1e-5]
    if discs and len(matches) != 1:
        return None
    is_sun = midpoint_error is not None and midpoint_error <= 1e-5
    if is_sun and matches:
        result = dict(direction_source="light_source_and_time_of_day", midpoint_error=midpoint_error)
    else:
        # Missing disc geometry cannot identify a source on its own. Require
        # two independently captured axes plus coherent surface radiances.
        sun, selected = (values.get(k + "_light_color") for k in ("sun", "atmosphere"))
        if (not _vector(sun, 4) or not _vector(selected, 4) or min(sun[:3]) < 0
                or min(selected[:3]) < 0 or max(selected[:3]) <= 0):
            return None
        if is_sun:
            if sun[:3] != selected[:3]:
                return None
        elif math.dist(solar, flare) > 1e-5 or sun[:3] == selected[:3]:
            return None
        result = dict(direction_source="light_source_and_atmosphere", solar=is_sun)
    if matches:
        uid, axis = matches[0]
        result.update(sun_unit=uid, disc_direction=[axis[0], -axis[1], axis[2]],
                      disc_flare_error=math.dist(axis, flare),
                      separation_degrees=math.degrees(2*math.asin(min(1., math.dist(direction, axis)/2))))
    return result


def resolve_sun(scene, time_of_day=None):
    """Use an origin light corroborated by the visible sphere or the CPU axes."""
    result = dict(direction_source="preview", photometry_captured=False)
    if str(scene.get("build")) != "25480438":
        return result
    sources = []
    discs = []
    for unit in scene["units"]:
        if unit.get("level") != 0:
            continue
        resource = unit["hash"].lower()
        if resource not in ("0x6c86c7947576caf8", "0xe6beed40eb8deb78"):
            continue
        pose = unit.get("pose")
        if not _vector(pose, 16):
            continue
        centre = pose[12:15]
        if resource == "0x6c86c7947576caf8" and math.hypot(*centre) < .001:
            axis = pose[4:7]
            length = math.hypot(*axis)
            if length > 1e-6:
                sources.append((unit["id"], [v / length for v in axis]))
        elif resource == "0xe6beed40eb8deb78" and math.hypot(*centre) > 1:
            discs.append((unit["id"], [-v / math.hypot(*centre) for v in centre]))
    if len(sources) != 1:
        return result
    light, direction = sources[0]
    x, y, z = direction
    if time_of_day:
        pair = _time_of_day_light(direction, discs, time_of_day)
        if pair:
            result.update(light_unit=light, sun_direction=[x, -y, z], **pair)
            return result
    if not discs:
        return result
    cos_angle, sun = max((sum(x*y for x, y in zip(direction, axis)), uid) for uid, axis in discs)
    if cos_angle >= math.cos(math.radians(2)):
        result.update(direction_source="light_source_and_sun_disc", light_unit=light,
                      sun_unit=sun, sun_direction=[x, -y, z],
                      separation_degrees=math.degrees(math.acos(min(1., cos_angle))))
    return result


# The skydome vertex programs add the camera position before projection.
# Preserve the captured poses. Scale up only in WPO so the geometry remains
# beyond the 2 km Landscape in a regular UE depth buffer.
_SKY = {
    "content/art_shared/skydome/materials/planets/sun_material": ("sun_disc", 32),
    "0x5a07f47ee32c610b": ("moon", 1024),
    "0x769ea653b5a7641f": ("gas_giant", 64),
}


def apply_sky(rec, extra):
    sky = _SKY.get(extra.get("filediver_material_name"))
    if not sky:
        return
    kind, scale = sky
    rec.update(sky_scale=scale, source=kind, approximate=True)
    if kind == "sun_disc":
        intensity = extra.get("self_emissive_intensity", [0])[0]
        color = extra.get("self_emissive_color", [])
        if len(color) == 3:
            rec["emissive"] = [v * intensity for v in color]
