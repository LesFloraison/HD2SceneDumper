"""Lighting evidence from captured world units for build 25480438."""

import math


def resolve_sun(scene):
    """Use a light at the origin only when its axis agrees with a sun disc."""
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
        pose = unit["pose"]
        if len(pose) != 16 or not all(map(math.isfinite, pose)):
            continue
        centre = pose[12:15]
        if resource == "0x6c86c7947576caf8" and math.hypot(*centre) < .001:
            axis = pose[4:7]
            length = math.hypot(*axis)
            if length > 1e-6:
                sources.append((unit["id"], [v / length for v in axis]))
        elif resource == "0xe6beed40eb8deb78" and math.hypot(*centre) > 1:
            discs.append((unit["id"], [-v / math.hypot(*centre) for v in centre]))
    if len(sources) != 1 or not discs:
        return result
    light, direction = sources[0]
    cos_angle, sun = max((sum(x*y for x, y in zip(direction, axis)), uid) for uid, axis in discs)
    if cos_angle >= math.cos(math.radians(2)):
        x, y, z = direction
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
