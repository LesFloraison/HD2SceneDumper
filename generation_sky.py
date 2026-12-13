"""Build 25480438 sky resources and static mission geometry.

The F3FB planet name key selects the solar system and atmosphere. The
surface cell and the simulation clock also determine the light and orbits.
"""
import math

import numpy as np

from generation_entities import _models
from generation_transforms import local_pose
from mission_objectives import _advance, _f32, _fraction


_DOMES = (0x8c32a3b5c1c02873, 0x1060e16f6d54705f)
_BACKGROUND = 0x0c6567f9e37920e1
_LIGHT = 0x6c86c7947576caf8
_Y, _Z = np.eye(3)[1:]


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


def _body(row, index, seed):
    """+1015CC0 initializes one orbit. The ordinal seeds its private stream."""
    state = (seed+50*index+25) & 0xffffffff
    slot = row.u8(0x78)

    def sample(offset):
        nonlocal state
        state = _advance(state)
        t = _fraction(state)
        return _f32(_f32(row.f32(offset)*_f32(1.-t))+_f32(row.f32(offset+4)*t))

    def phase(offset):
        # +101C853 and +1022375 use the slot, independently of visit order.
        t = _fraction(_advance((seed+offset+slot) & 0xffffffff))
        a, b = (_f32(row.f32(k)*_f32(math.pi/180)) for k in (0xbc, 0xc0))
        if a < 0:
            raise ValueError("Evenly spaced satellite phases are unsupported")
        return _f32(_f32(a*_f32(1.-t))+_f32(b*t))

    return dict(index=slot, parent=row.u8(0x79), resource=f"0x{row.u64(0):016x}",
                radius=sample(0x70), orbit_radius=row.f32(0x7c),
                axial_tilt_deg=sample(0xa8), axial_node_deg=sample(0xb0),
                inclination_deg=sample(0x80), node_deg=sample(0x88),
                period_s=sample(0x90), spin_period_s=sample(0x98),
                phase_rad=phase(0x10ec), spin_phase_rad=phase(0x10e3))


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
                      atmosphere_intensity=template.f32(0x100),
                      phases=phases)
    objects = [_body(o, k, fields["planet_name_id"])
               for k, o in enumerate(template.array(0xd0, 0xc8))]
    # All the Durgen variants for a given type share the same unit, flare
    # and light. Do not assume this for a new solar system.
    types, = config.records("planet_types_settings")
    variants = {q.u64(0): q.array(8, 0x60) for q in types.array(0, 0x18)}
    primary = dict(index=9, resource=f"0x{template.u64(8):016x}")
    for o in objects + [primary]:
        if o["index"] == 0:
            continue
        rows = variants.get(int(o["resource"], 16), ())
        choices = {(q.u64(0), q.u64(0x28), q.f32(0x38), *vector(q, 0x48, 4)) for q in rows}
        if len(choices) != 1:
            raise ValueError("Unsupported celestial object type variants")
        (unit, flare, scale, red, green, blue, power), = choices
        o.update(unit=f"0x{unit:016x}", flare=f"0x{flare:016x}", flare_scale=scale)
        if o["index"] == 9:
            color = [_f32(c*power) for c in (red, green, blue)]
    return dict(version=1, source="planet_settings", time_of_day_resolved=False,
                solar_system=f"0x{system:016x}", template_index=i, template=template.text(0),
                primary_radius_range=vector(template, 0x78, 2), objects=objects,
                primary=primary, space_sun_light_color=color+[1.],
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


def orbital_positions(context, war_seconds):
    """Return positions in the rotating planet frame before surface projection.

    Slot 9 is the system centre. The returned coordinates are in game sky
    units and centred on slot 0. They are not world-space unit transforms.
    """
    if not math.isfinite(war_seconds) or war_seconds < 0:
        raise ValueError("Expected a nonnegative simulated war time")
    positions = {}
    for o in context["objects"]:
        slot = o["index"]
        frame, tilt, spin = _axes(o, war_seconds)
        if slot in positions or slot >= 9 or o["parent"] not in (0, 9):
            raise ValueError("Unsupported orbit hierarchy")
        positions[slot] = frame[:, 0]*o["orbit_radius"]
        if slot == 0:
            if o["parent"] != 9:
                raise ValueError("Expected a central orbit for slot zero")
            planet, rotation = frame @ tilt, spin
    if 0 not in positions:
        raise ValueError("Missing planet orbit")
    # +101C7C0 composes each body's transform with its parent. Express
    # the two system-level orbits in the same frame as the satellites.
    positions[9] = np.zeros(3)
    origin = positions[0]
    for slot in [9] + [o["index"] for o in context["objects"] if o["parent"] == 9]:
        positions[slot] = (positions[slot]-origin) @ planet
    return {slot: (p @ rotation).tolist() for slot, p in positions.items()}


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
    """+1747A10 direct daylight transmittance at 500 m above the planet."""
    f = np.float32
    d = np.asarray(direction, dtype=f)
    radius = f(6360500.)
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
    return np.maximum(0., np.exp(-optical_depth.astype(float)).astype(f)-f(.0001))


def _daylight(context, sun, radius):
    direction = _normal(sun)
    z = direction[2]
    if z < 0:
        raise ValueError("Night-side lighting and eclipse projections are unsupported")
    # +101EFB0 bends the atmosphere light towards the sky. The light unit
    # follows this direction. The flare bisects it and the geometric ray.
    t = z/.35
    atmo = _elevation(direction, .25+(.15*t-.05)*t*t) if z <= .35 else direction
    flare = _normal(direction+atmo)
    atmosphere = context["atmosphere"]
    atmosphere["atmosphere_enabled"] = True
    space = np.array(context["space_sun_light_color"][:3])
    rgb = space*_transmission(direction, atmosphere)
    # +1013880 bases both blends on the ratio of the two luminances.
    weights = np.array([.299, .587, .114])
    ratio = (rgb@weights)/(space@weights)
    sunset = 1.-min(1., max(0., (ratio-1/3.)/(1/1.25-1/3.)))**2
    night = (1.-min(1., ratio*12.))**4
    colors = atmosphere["phases"]
    for key in colors["day"]:
        a, b, c = (np.asarray(colors[phase][key]) for phase in ("day", "sunset", "night"))
        atmosphere[key] = (((1-sunset)*a+sunset*b)*(1-night)+night*c).tolist()
    angular = 1000.*math.asin(radius/np.linalg.norm(sun))
    light = rgb.tolist()+[1.]
    context.update(sun_light_direction=(-direction).tolist(), sun_light_color=light,
                   atmosphere_light_direction=(-atmo).tolist(), atmosphere_light_color=light,
                   high_altitude_atmosphere_light_color=light, flare_light_direction=(-flare).tolist(),
                   sun_angular_size=angular, lightsource_angular_size=angular,
                   sunset_amount=sunset, night_amount=night)
    return flare


def _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds):
    context = _parameters(config, fields)
    geometry = []
    if war_seconds is None:
        if sky_start_seconds is not None or territory_index is not None:
            raise ValueError("Expected war_seconds for a timed sky")
        return context, geometry
    start = war_seconds if sky_start_seconds is None else sky_start_seconds
    if start > war_seconds:
        raise ValueError("Sky start follows the supplied war clock")
    radius, end = context["primary_radius_range"]
    if radius != end or not radius > 0:
        raise ValueError("Variable primary star radius is unsupported")
    positions = orbital_positions(context, war_seconds)
    objects = {o["index"]: o for o in context["objects"]}
    planet = objects[0]
    surface, center = _surface(config, fields, context, territory_index, start, planet["radius"])
    frame, tilt, spin = _axes(planet, war_seconds)
    base = spin @ surface
    system = frame @ tilt @ base
    dome = _rotation(math.pi/2) @ system
    context.update(time_of_day_resolved=True, territory_index=territory_index,
                   war_seconds=war_seconds, sky_start_seconds=start,
                   skydome_rotation_row0=dome[:, 0].tolist(),
                   skydome_rotation_row1=dome[:, 1].tolist(),
                   skydome_rotation_row2=dome[:, 2].tolist())
    for i, o in list(objects.items()) + [(9, context["primary"])]:
        if not i:
            continue
        position = positions[i] @ surface + center
        if i == 9:
            flare = _daylight(context, position, radius)
            basis = dome @ _align(_normal(position), flare).T
            position = flare*np.linalg.norm(position)
            scale = radius
        else:
            frame, tilt, spin = _axes(o, war_seconds)
            basis = (frame @ tilt @ spin).T @ (system if o["parent"] == 9 else base)
            scale = o["radius"]
        geometry.append((int(o["unit"], 16), _pose(position, basis*scale)))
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
    """Emit ordinary Durgen mission sky geometry, optionally with celestial bodies."""
    _, moving = _evaluate(config, fields, territory_index, war_seconds, sky_start_seconds)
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
