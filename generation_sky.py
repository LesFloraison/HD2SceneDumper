"""Build 25480438 sky resources and static mission geometry.

The F3FB planet name key selects the solar system and atmosphere. The
surface cell and the simulation clock also determine the light and orbits.
"""
from collections import Counter
import logging
import math
import subprocess

import numpy as np

from generation_entities import _models
from generation_transforms import local_pose
from mission_objectives import _advance, _f32, _fraction
from stingray_hash import id_string64


_DOMES = (0x8c32a3b5c1c02873, 0x1060e16f6d54705f)
_BACKGROUND = 0x0c6567f9e37920e1
_LIGHT = 0x6c86c7947576caf8
_Y, _Z = np.eye(3)[1:]
_LUMA = np.array([.299, .587, .114])


def _select(config, fields):
    planet = config.planet(fields["planet_settings"])
    seed = fields["planet_name_id"]
    if seed != planet.u32(8):
        raise ValueError("Sky seed disagrees with planet name key")

    def table(name, key):
        matches = [r for r in config.records(name) if r.u64(0) == key]
        if len(matches) != 1:
            raise ValueError(f"Missing or duplicate {name} key")
        return matches[0]

    # +100FB80..+100FCD8. Test each template once in table order, even
    # if several planet tags match it. Only use the high word of the draw.
    system = table("solar_system_settings", planet.u64(0x310))
    allowed = {r.u64(0) for r in planet.array(0x318, 8)}
    choices = [(i, r) for i, r in enumerate(system.array(8, 0x118))
               if any(tag.u64(0) in allowed for tag in r.array(0xe0, 8))]
    if not choices:
        raise ValueError("No eligible solar system template")
    i, template = choices[(_advance((seed + 0x4c7) & 0xffffffff) >> 32) % len(choices)]

    # +F5BF30..+F5BF7D, +1010460. Ordinary planetary surface path.
    sky = table("sky_settings", planet.u64(0xb8) or 0x6e43093c062aa261)
    variants = sky.array(8, 0x108)
    if not variants:
        raise ValueError("Missing atmosphere variants")
    j = (_advance((seed + 123) & 0xffffffff) >> 32) % len(variants)
    return system.u64(0), i, template, sky.u64(0), j, variants[j]


def _body(row, index, seed, sibling_index, sibling_count):
    """+1015CC0 initializes one orbit. The ordinal seeds its private stream."""
    state = (seed+50*index+25) & 0xffffffff
    slot = row.u8(0x78)

    def sample(offset):
        nonlocal state
        state = _advance(state)
        t = _fraction(state)
        return _f32(_f32(row.f32(offset)*_f32(1.-t))+_f32(row.f32(offset+4)*t))

    a, b = (_f32(row.f32(k)*_f32(math.pi/180)) for k in (0xbc, 0xc0))
    if a < 0:
        # +1015E4E..+1015E93. Both endpoints get the same angle, but the
        # two later draws still interpolate them using float arithmetic.
        fraction = _f32((sibling_index % sibling_count) / sibling_count)
        a = b = _f32(2 * _f32(fraction * _f32(math.pi)))

    def phase(offset):
        # +101C853 and +1022375 use the slot, independently of visit order.
        t = _fraction(_advance((seed+offset+slot) & 0xffffffff))
        return _f32(_f32(a*_f32(1.-t))+_f32(b*t))

    return dict(index=slot, parent=row.u8(0x79), resource=f"0x{row.u64(0):016x}",
                radius=sample(0x70), orbit_radius=row.f32(0x7c),
                fog_sun_multiplier=row.f32(0xb8),
                axial_tilt_deg=sample(0xa8), axial_node_deg=sample(0xb0),
                inclination_deg=sample(0x80), node_deg=sample(0x88),
                period_s=sample(0x90), spin_period_s=sample(0x98),
                phase_rad=phase(0x10ec), spin_phase_rad=phase(0x10e3))


def _bodies(rows, seed):
    # +1013E60..+1013F12 counts all children, even those with an authored
    # phase range. The sibling ordinal follows template order, not slot ID.
    counts = Counter(row.u8(0x79) for row in rows)
    seen = Counter()
    for k, row in enumerate(rows):
        parent = row.u8(0x79)
        yield _body(row, k, seed, seen[parent], counts[parent])
        seen[parent] += 1


def _variants(template_name, object_types, objects):
    # +10106CD..+1010956. A template has one stream, seeded from the high
    # word of its name hash. Types are outermost and the primary is last
    # within its type. Repeated types draw without replacement until empty.
    state = id_string64(template_name) >> 32
    for entry in object_types:
        variants = entry.array(8, 0x60)
        remaining = list(range(len(variants)))
        for obj in objects:
            if entry.u64(0) != int(obj["resource"], 16):
                continue
            if not variants or "variant_index" in obj:
                raise ValueError("Empty or duplicate celestial object type")
            state = _advance(state)
            choice = (state >> 32) % (len(remaining) or len(variants))
            if remaining:
                index = remaining[choice]
                remaining[choice] = remaining[-1]
                remaining.pop()
            else:
                index = choice
            row = variants[index]
            obj.update(variant_index=index, unit=f"0x{row.u64(0):016x}",
                       flare=f"0x{row.u64(0x28):016x}", flare_scale=row.f32(0x38),
                       reflectance=[row.f32(k) for k in (0x3c, 0x40, 0x44)],
                       emission_rgb=[_f32(row.f32(k)*row.f32(0x54)) for k in (0x48, 0x4c, 0x50)])
    if any(obj["index"] and "variant_index" not in obj for obj in objects):
        raise ValueError("Unknown celestial object type")


def _parameters(config, fields):
    system, i, template, sky, j, atmo = _select(config, fields)

    def vector(row, offset, width=3):
        return [row.f32(offset+4*k) for k in range(width)]

    phases = {name: dict(rayleigh_tint_hax=vector(atmo, 0x0c+12*k),
                         mie_tint_hax=vector(atmo, 0x34+12*k),
                         atmosphere_saturation=atmo.f32(0x60+4*k))
              for k, name in enumerate(("day", "sunset", "night"))}
    atmosphere = dict(rayleigh_beta=vector(atmo, 0), mie_beta=atmo.f32(0x30),
                      mie_height=atmo.f32(0x58), sky_phase_g=atmo.f32(0x5c),
                      atmosphere_minimum_light=atmo.f32(0x6c),
                      # shading_env_code_dynamic.entity, property 0x6d8e4cc2.
                      atmosphere_intensity=3.,
                      phases=phases)
    bodies = template.array(0xd0, 0xc8)
    objects = list(_bodies(bodies, fields["planet_name_id"]))
    types, = config.records("planet_types_settings")
    primary = dict(index=9, resource=f"0x{template.u64(8):016x}",
                   fog_sun_multiplier=template.f32(0xc0))
    object_types = types.array(0, 0x18)
    _variants(template.text(0), object_types, objects+[primary])
    # The +8 type is a separate, single-variant ring. Slot 0 is the
    # observer's own planet and uses a different pass and projection.
    for row, body in zip(bodies, objects):
        if not body["index"] or not row.u64(8):
            continue
        choices = [v for t in object_types if t.u64(0) == row.u64(8) for v in t.array(8, 0x60)]
        if len(choices) == 1:
            ring = choices[0]
            if ring.u64(0x10) and ring.u64(0x18) and 1 < ring.f32(0x20) <= 10:
                body["ring"] = dict(unit=f"0x{ring.u64(0x10):016x}", material=f"0x{ring.u64(0x18):016x}",
                                    scale=ring.f32(0x20))
    fallback = [_f32(c*template.f32(0x100)) for c in vector(template, 0xf4)]
    return dict(version=1, source="planet_settings", time_of_day_resolved=False,
                solar_system=f"0x{system:016x}", template_index=i, template=template.text(0),
                primary_radius_range=vector(template, 0x78, 2), objects=objects,
                primary=primary, space_sun_light_color=primary["emission_rgb"]+[1.],
                reflected_light_intensity=template.f32(0xf0), fallback_light_color=fallback,
                fallback_fog_multiplier=template.f32(0x104),
                sky_settings=f"0x{sky:016x}", atmosphere_index=j, atmosphere=atmosphere,
                star_intensity=atmo.f32(0xac))


def _rotation(angle):
    s, c = math.sin(angle), math.cos(angle)
    return np.array([[c, -s, 0.], [s, c, 0.], [0., 0., 1.]])


def _tilt(angle, node):
    axis = _rotation(math.radians(node))
    s, c = math.sin(math.radians(angle)), math.cos(math.radians(angle))
    return axis @ [[1., 0., 0.], [0., c, -s], [0., s, c]] @ axis.T


def _phase(angle, period, seconds):
    # +1016C20. Time and fmod are double, the scale is 2*pi rounded
    # to float before promotion. Negative periods mean a fixed phase.
    tau = _f32(math.tau)
    return angle if period < 0 else _f32(math.fmod(seconds/(period+.001)*tau+angle, tau))


def _axes(o, seconds):
    angle = _phase(o["phase_rad"], o["period_s"], seconds)
    spin = _phase(o["spin_phase_rad"], o["spin_period_s"], seconds)
    return (_tilt(o["inclination_deg"], o["node_deg"]) @ _rotation(angle),
            _tilt(o["axial_tilt_deg"], o["axial_node_deg"]), _rotation(spin-math.pi/2))


def _orbit_frames(context, war_seconds):
    """Compose the system before applying each body's own spin."""
    if not math.isfinite(war_seconds) or war_seconds < 0:
        raise ValueError("Expected a nonnegative simulated war time")
    objects = {o["index"]: o for o in context["objects"]}
    if len(objects) != len(context["objects"]) or not objects.keys() <= set(range(9)):
        raise ValueError("Invalid orbit hierarchy, duplicate or out-of-range slot")
    if 0 not in objects:
        raise ValueError("Missing planet orbit")

    # +101D844 recurses until parent 9. Parent slots can follow their
    # children in the table. +1022375 and +1024B68 apply spin separately.
    frames = {9: (np.zeros(3), np.eye(3), np.eye(3))}
    active = set()

    def resolve(slot):
        if slot in frames:
            return frames[slot]
        if slot not in objects or slot in active:
            raise ValueError("Invalid orbit hierarchy, missing parent or cycle")
        active.add(slot)
        body = objects[slot]
        origin, basis, _ = resolve(body["parent"])
        frame, tilt, spin = _axes(body, war_seconds)
        position = origin + basis @ (frame[:, 0]*body["orbit_radius"])
        frames[slot] = (position, basis @ (frame @ tilt), spin)
        active.remove(slot)
        return frames[slot]

    for slot in objects:
        resolve(slot)
    return frames


def _relative_positions(frames):
    origin, basis, spin = frames[0]
    return {slot: ((position-origin) @ basis @ spin).tolist()
            for slot, (position, _, _) in frames.items()}


def orbital_positions(context, war_seconds):
    """Return positions in the rotating planet frame before surface projection.

    Slot 9 is the system centre. The returned coordinates are in game sky
    units and centred on slot 0. They are not world-space unit transforms.
    """
    return _relative_positions(_orbit_frames(context, war_seconds))


def _normal(v):
    length = np.linalg.norm(v)
    if not np.isfinite(length) or length < 1e-9:
        raise ValueError("Degenerate sky frame")
    return v/length


def _align(u, v):
    """Shortest-arc rotation taking one unit column vector to another."""
    x, y, z = np.cross(u, v)
    k = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
    if u@v <= -1+1e-10:
        raise ValueError("Antipodal sky vectors")
    return np.eye(3)+k+k@k/(1+u@v)


def _elevation(direction, z):
    return np.r_[_normal(direction[:2])*math.sqrt(1-z*z), z]


def _surface(config, fields, context, territory_index, start, radius):
    # +12DA3E0 normalizes the territory centroid. The local game shortcut
    # that bypasses operation selection starts with the identity frame.
    if territory_index is None:
        up = _Z
    else:
        cell = config.territory(fields["planet_settings"], territory_index)
        up = _normal(np.array([cell.f32(k) for k in (0, 4, 8)]))
    right = _normal(np.cross(_Y, up))
    basis = np.column_stack([right, np.cross(up, right), up])

    # +1023580 uses the sun trajectory over the first 100 seconds to
    # define a plane. +10174A0 adjusts its highest point once per world.
    def sun(seconds):
        return orbital_positions(context, seconds)[9] @ basis - radius*_Z
    pole = _normal(np.cross(sun(start+100), sun(start)))
    apex = _normal(np.cross(np.cross(pole, _Z), pole))
    limit = .35
    t = max(0., 1.-apex[2]/limit)
    z = limit*(1.+(t-2.)*t*t)
    adjustment = _align(apex, _elevation(apex, z)).T
    return basis @ adjustment, (-radius*_Z) @ adjustment


def _transmission(direction, atmosphere):
    """+1747A10 atmospheric transmittance at 500 m above the planet."""
    f = np.float32
    d = np.asarray(direction, dtype=f)
    radius = f(6360500.)
    # +1747DDC subtracts the angle below the planet's apparent limb.
    limb = math.asin(6360000. / (float(radius)+.0001))
    hidden = limb-math.acos(min(1., max(-1., -float(d[2]))))
    visible = 1.-min(1., max(0., 30.*hidden))
    if not visible:
        return np.zeros(3, dtype=f)
    projection = -radius*d[2]
    distance = min(f(1e6), np.sqrt(f(6380000.**2)-(radius*radius-projection*projection))+projection)
    x = distance*(np.arange(50, dtype=f)/f(50))
    p = x[:, None]*d
    p[:, 2] += radius
    h = (np.sqrt((p*p).sum(axis=1))-f(6360000)).clip(min=0)
    dx = np.diff(x, prepend=f(0))

    def density(scale):
        return (np.exp((-h*f(1/scale)).astype(float))*dx).astype(f).cumsum()[-1]
    beta = np.array(atmosphere["rayleigh_beta"], f)*f(1e-6)
    optical_depth = density(8000)*beta+density(1200)*f(atmosphere["mie_beta"]*1e-6)
    return np.maximum(0., np.exp(-optical_depth.astype(float)).astype(f)-f(.0001))*f(visible)


def _rotate(v, axis, angle):
    c, s = math.cos(angle), math.sin(angle)
    return c*v+s*np.cross(axis, v)+(1.-c)*(axis@v)*axis


def _disc_rays(center, incoming, angle):
    """+1021130 and +1021CE0, reflected and direct light from a finite disc."""
    cosine = min(1., max(-1., center@incoming))
    shift = (.5*(1.-cosine))**.4
    axis = np.cross(incoming, center)
    if np.linalg.norm(axis) > .0001:
        axis = _normal(axis)
        reflected = _rotate(center, axis, shift*angle)
    else:
        reflected = center
    # Intersect the bottom of the disc with the horizon. The partially
    # visible crescent changes the centre of reflected as well as direct light.
    horizon = np.cross(_Z, center)
    if np.linalg.norm(horizon) <= .0001:
        return reflected, center
    horizon = _normal(horizon)
    bottom = _rotate(center, horizon, angle)
    if bottom[2] >= 0:
        return reflected, center
    hidden = math.acos(min(1., max(-1., bottom@_normal(np.r_[center[:2], 0.]))))
    direct = _rotate(center, horizon, -min(.5*hidden, .98*angle))
    phase = math.acos(-cosine)*min(1., .5*hidden/angle)*axis[2]
    reflected = _rotate(reflected, center, phase)
    height = 1.
    if reflected@center < .9999:
        tangent = _normal(reflected-center*(reflected@center))
        height = math.sqrt(max(0., 1.-(1.-tangent[2]**2)*shift**2))-abs(tangent[2])*shift
    return _rotate(reflected, horizon, -.5*hidden*height), direct


def _body_light(context, obj, position, sun):
    """+1020452, combine a body's emission with illuminated disc reflection."""
    distance = np.linalg.norm(position)+.0001
    size = obj["radius"]/distance
    if not 0. < size < 1.:
        raise ValueError("Invalid apparent celestial radius")
    angle = math.asin(size)
    center = _normal(position)
    incoming = _normal(position-sun)
    phase = min(1., max(0., .5*(1.+(center@incoming)*math.atan(size)/angle)))
    reflected, direct = _disc_rays(center, incoming, angle)
    altitude = min(1., max(0., reflected[2]))**.2
    solid = math.pi*obj["radius"]**2/(4.*math.pi*distance**2+.001)
    power = math.sqrt(phase*solid)*altitude*context["reflected_light_intensity"]
    reflection = np.array(context["space_sun_light_color"][:3])*np.array(obj["reflectance"])*power
    emission = np.array(obj["emission_rgb"])*context.get("celestial_light_multiplier", 1.)
    color = emission*altitude+reflection
    amount = (reflection@_LUMA)/(color@_LUMA+.0001)
    ray = _normal((1.-amount)*direct + amount*reflected)
    return ray, color*_transmission(ray, context["atmosphere"]), 1000.*angle*phase**2


def _phase_weights(space, rgb):
    # +1013880 bases both blends on the ratio of the two luminances.
    source = space@_LUMA
    received = rgb@_LUMA
    sunset = 1.-min(1., max(0., (received-source/3.)/max(.001, source/1.25-source/3.)))**2
    night = (1.-min(1., received/max(.001, source/12.)))**4
    return sunset, night


def _lighting(context, positions, objects, radius):
    sun = positions[9]
    direction = _normal(sun)
    atmosphere = context["atmosphere"]
    atmosphere["atmosphere_enabled"] = True
    space = np.array(context["space_sun_light_color"][:3])
    rgb = space*_transmission(direction, atmosphere)
    sunset, night = _phase_weights(space, rgb)
    colors = atmosphere["phases"]
    for key in colors["day"]:
        a, b, c = (np.asarray(colors[phase][key]) for phase in ("day", "sunset", "night"))
        atmosphere[key] = (((1-sunset)*a+sunset*b)*(1-night)+night*c).tolist()
    angular = 1000.*math.asin(radius/(np.linalg.norm(sun)+.0001))
    # +1026A00..+1026FE7 picks the brightest source, with later slots
    # winning ties. A new world starts at full strength. Source changes in
    # a running session can have an additional history-dependent fade.
    candidates = {i: _body_light(context, obj, positions[i], sun)
                  for i, obj in objects.items() if i}
    candidates[9] = (direction, rgb, angular)
    selected = max(candidates, key=lambda i: (candidates[i][1]@_LUMA, i))
    ray, color, size = candidates[selected]
    fallback = np.array(context["fallback_light_color"])
    bend = np.eye(3)
    if fallback@_LUMA > color@_LUMA:
        selected = None
        atmo, color, size = _normal(_Y+_Z), fallback, .5
        fog_multiplier = context["fallback_fog_multiplier"]
    else:
        fog_multiplier = (context["primary"] if selected == 9 else objects[selected])["fog_sun_multiplier"]
        # +101EFB0 bends the selected light towards the sky. Its visible
        # disc is rotated by half the correction, including its flare.
        t = max(0., ray[2]/.35)
        atmo = _elevation(ray, .25+(.15*t-.05)*t*t) if t <= 1. else ray
        bend = _align(ray, _normal(ray+atmo))
    flare = bend@direction if selected == 9 else direction
    light = color.tolist()+[1.]
    context.update(sun_light_direction=(-direction).tolist(), sun_light_color=rgb.tolist()+[1.],
                   atmosphere_light_direction=(-atmo).tolist(), atmosphere_light_color=light,
                   high_altitude_atmosphere_light_color=light, flare_light_direction=(-flare).tolist(),
                   sun_angular_size=angular, lightsource_angular_size=size,
                   light_source_slot=selected, light_selection="instantaneous",
                   fog_sun_multiplier=fog_multiplier,
                   sunset_amount=sunset, night_amount=night)
    return selected, bend


def _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds, *, accepted_seed=None):
    from generation_weather import weather_context

    context = _parameters(config, fields)
    geometry = []
    if war_seconds is None:
        if sky_start_seconds is not None or territory_index is not None:
            raise ValueError("Expected war_seconds for a timed sky")
        if accepted_seed is not None:
            context["weather"] = weather_context(config, fields, accepted_seed, context)
        return context, geometry
    start = war_seconds if sky_start_seconds is None else sky_start_seconds
    if start > war_seconds:
        raise ValueError("Sky start follows the supplied war clock")
    # +1013F9E copies the primary record directly. +10248AE reads its
    # first endpoint (manager +0x60 +0x1128), without the +1015CC0 draw.
    radius = context["primary_radius_range"][0]
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError("Invalid primary star radius")
    frames = _orbit_frames(context, war_seconds)
    positions = _relative_positions(frames)
    objects = {o["index"]: o for o in context["objects"]}
    planet = objects[0]
    surface, center = _surface(config, fields, context, territory_index, start, planet["radius"])
    _, planet_basis, planet_spin = frames[0]
    system = planet_basis @ (planet_spin @ surface)
    dome = _rotation(math.pi/2) @ system
    context.update(time_of_day_resolved=True, territory_index=territory_index,
                   war_seconds=war_seconds, sky_start_seconds=start,
                   skydome_rotation_row0=dome[:, 0].tolist(),
                   skydome_rotation_row1=dome[:, 1].tolist(),
                   skydome_rotation_row2=dome[:, 2].tolist())
    projected = {i: p @ surface + center for i, p in positions.items()}
    if accepted_seed is not None:
        # +1020296 and +1020659 multiply emission and reflection by the
        # current weather. Without last frame's light state, initialize the
        # blend from the unobscured sky. Apply the chosen fog scale below.
        transmission = _transmission(_normal(projected[9]), context["atmosphere"])
        space = np.array(context["space_sun_light_color"][:3])
        sunset, amount = _phase_weights(space, space*transmission)
        inputs = dict(war_seconds=war_seconds, night_amount=amount, sunset_amount=sunset, fog_sun_multiplier=1.)
        weather = weather_context(config, fields, accepted_seed, inputs)
        weather["light_input"] = "unmodulated_sky"
        context["weather"] = weather
        multiplier = weather.get("celestial_light_multiplier")
        if multiplier is not None:
            context["celestial_light_multiplier"] = multiplier
            context["space_sun_light_color"] = [_f32(x*y) for x, y in zip(space, multiplier)]+[1.]
    selected, bend = _lighting(context, projected, objects, radius)
    if accepted_seed is not None:
        fog = context["weather"]["fog"]
        fog["fog_sun_intensity"] = _f32(fog["fog_sun_intensity"]*context["fog_sun_multiplier"])
    for i, o in sorted(objects.items()) + [(9, context["primary"])]:
        if not i:
            continue
        position = projected[i]
        if i == 9:
            basis = dome
            scale = radius
        else:
            _, frame, spin = frames[i]
            basis = (frame @ spin).T @ system
            scale = o["radius"]
        if i == selected:
            basis = basis @ bend.T
            position = bend @ position
        geometry.append((int(o["unit"], 16), _pose(position, basis*scale)))
        if ring := o.get("ring"):
            # The ring is coaxial with the host. Its one-row lookup uses
            # only radius, so in-plane rotation is visually immaterial.
            geometry.append((int(ring["unit"], 16), _pose(position, basis*(scale*ring["scale"]))))
        if int(o["flare"], 16):
            basis = _align(_Z, _normal(position)).T
            geometry.append((int(o["flare"], 16), _pose(position, basis*(scale*o["flare_scale"]))))
    forward = np.array(context["atmosphere_light_direction"])
    right = _normal(np.cross(forward, _Z))
    geometry.append((_LIGHT, _pose(np.zeros(3), np.stack([right, forward, np.cross(right, forward)]))))
    return context, geometry


def _pose(position, basis):
    pose = np.eye(4, dtype=np.float32)
    pose[:3, :3], pose[3, :3] = basis, position
    return pose


def sky_context(config, fields, *, territory_index=None, war_seconds=None, sky_start_seconds=None):
    """Return source parameters plus optional resolved lighting at the war clock."""
    return _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds)[0]


def _geometry():
    # +FE2C80 and +FE2F61. The root units do not inherit the shader's
    # time-dependent rotation of the skydome.
    for key in _DOMES:
        yield key, np.diag([2048., 2048., 2048., 1.])
    # +FFD550..+FFD81D, +FFDA18. Four ordinary mission background slots.
    # The engine computes both angles in float, then uses double sin/cos.
    for i in range(4):
        angle = np.float32(i*.25)*np.float32(math.tau)
        half = np.float32(i*90)*np.float32(math.pi/180)*np.float32(.5)
        radius = 750+150*i
        yield _BACKGROUND, local_pose([radius*math.cos(angle), radius*math.sin(angle), 1000.,
                                       0., 0., math.sin(half), math.cos(half), 1., 1., 1.])


def sky_units(config, fields, settings, first_id=1, *, territory_index=None, war_seconds=None,
              sky_start_seconds=None):
    """Emit ordinary mission sky geometry, optionally with celestial bodies."""
    _, moving = _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds)
    yield from _units(moving, settings, first_id)


def sky_scene(config, fields, settings, accepted_seed, first_id=1, *, territory_index=None,
              war_seconds=None, sky_start_seconds=None):
    """Resolve the sky and weather together for a static observation."""
    context, moving = _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds,
                                accepted_seed=accepted_seed)
    if context["time_of_day_resolved"] and settings.get("game") and settings.get("filediver"):
        # Entity controls enrich the preview. Preserve the computed weather
        # and orbits if the optional Filediver extraction or decoding fails.
        planet = config.planet(fields["planet_settings"])
        try:
            context["environment_assets"] = _environment_assets(planet, settings)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
                subprocess.SubprocessError) as exc:
            logging.warning("Optional sky environment assets unavailable: %s", exc)
            # Do not put local command lines or temporary paths in sky.json.
            context["environment_assets_error"] = type(exc).__name__
    return context, list(_units(moving, settings, first_id))


def _environment_assets(planet, settings, entities=None):
    """Resolve authored controls once from the same game build as the generated units."""
    from environment_settings import _BINDINGS, _DYNAMIC
    from generation_height import _extract
    from weathering_environment import decode_static_component

    # The order in PlanetData is day, night, sunset. Use the same logical
    # order as the three contiguous grading entities observed in F9.
    phases = [planet.u64(k) for k in (0xc0, 0xd0, 0xc8)]
    weather, dynamic = planet.u64(0x360), id_string64(_DYNAMIC)
    if entities is None:
        entities = _extract({*phases, weather, dynamic}, "entity", settings)

    def read(key, name):
        return decode_static_component(f"0x{key:016x}", _BINDINGS[name], entities[key])

    grades = [read(key, "parametric_color_grading") for key in phases]
    cloud = read(weather, "volumetric_clouds_dynamic")["values"]
    return dict(parametric_color_grading=grades, auto_exposure=read(weather, "auto_exposure"),
                cloud_offsets={k: cloud[k] for k in ("cloud_offset0", "cloud_offset1",
                              "high_altitude_cloud_offset", "high_altitude_cloud_coverage_offset")},
                clouds_enabled=read(dynamic, "volumetric_clouds")["values"]["clouds_enabled"],
                cloud_shadows_enabled=read(weather, "volumetric_clouds_shadows")["values"]["cloud_shadows_enabled"])


def _units(moving, settings, first_id):
    geometry = list(_geometry()) + moving
    metadata = _models({key for key, _ in geometry}, settings)
    for k, (key, pose) in enumerate(geometry):
        nodes, meshes = metadata[key]
        unit = dict(id=first_id+k, hash=f"0x{key:016x}", unit_id="0x0000000000000000",
                    meshes=meshes, nodes=nodes, terrains=0, level=0,
                    pose=pose.ravel().tolist())
        if key == _BACKGROUND:
            unit["sky_slot"] = k-len(_DOMES)
        yield unit
