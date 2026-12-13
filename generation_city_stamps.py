"""Op 171. Draw road props from the city zone on a structured edge."""
from dataclasses import dataclass

import numpy as np

from generation_locations import Random, rotation
from generation_math import F, HALF_PI, PI, direction_approx
from generation_stamps import Stamp, bounds
from generation_subregion_stamps import _Shape, _contact


@dataclass(frozen=True)
class _Choice:
    shape: _Shape
    weight: F
    endpoints: bool
    spacing: F
    width: F
    length: F


def _choices(config, group, difficulty):
    """+F351E0. Keep even zero-weight templates for the minimum radius test."""
    options = []
    for row in group.array(0, 0x68):
        mask = row.u16(0x60)
        low, high = (mask >> 2) & 15, (mask >> 6) & 15
        weight = F(row.f32(0x54))
        if (low != 15 and difficulty < low) or (high != 15 and difficulty > high):
            weight = F(0)
        sid = row.u64(8)
        shape = _Shape(sid, config.stamps[sid])
        l, b, r, t = map(F, bounds(shape.stamp, 0., 0., HALF_PI))
        options.append(_Choice(shape, weight, bool(mask & 2), F(row.f32(0x5c)), r-l, t-b))
    if not options or len(options) > 64:
        raise ValueError("Expected 1 to 64 city road templates")
    return options


def _choose(rng, options):
    # Strict comparison in +F352F9..+F35386. A draw rounded to the
    # upper boundary can miss every entry and is retried by the caller.
    ticket = F(rng.fraction()) * sum((choice.weight for choice in options), F(0))
    for choice in options:
        if choice.weight > ticket:
            return choice
        ticket -= choice.weight
    return None


def _order(rng, limit):
    """+FB2925, +1741A00. A forward shuffle with one double draw per slot."""
    if not 1 <= limit <= 64:
        raise ValueError("Expected a positive city road prop limit up to 64")
    count = 1 + rng.index(limit)
    slots = list(range(count))
    for i in range(count):
        j = min(count-1, int((rng.draw() >> 32)*2.**-32*(count-i) + i))
        slots[i], slots[j] = slots[j], slots[i]
    return slots


def _groups(config, fields, routes, areas, widths, center, radius):
    """+FB26A0. Use the last nonempty adjacent cell if all are city cells."""
    zones = config.records("zone_data")
    values = areas["cells"]
    if (len(values) != len(routes.cells) or any(not 1 <= z <= len(zones) for z in values)
            or len(widths) != len(routes.edges)):
        raise ValueError("Expected one zone per city cell and one width per edge")
    cache = {}
    for edge, width in zip(routes.edges, widths):
        cells = [values[i] for i in edge.cells if i >= 0]
        if not cells or not all(zones[z-1].u8(0x170) & 2 for z in cells):
            continue
        z = cells[-1]
        zone = zones[z-1]
        (a, b), (u, v) = (tuple(map(F, p)) for p in edge.points)
        dx, dy = u-a, v-b
        length2 = dx*dx+dy*dy
        if not length2 or not width:
            continue
        t = ((center-a)*dx+(center-b)*dy)/length2
        x, y = (a, b) if t < 0 else (u, v) if t > 1 else (a+t*dx, b+t*dy)
        distance = np.sqrt((x-center)**2+(y-center)**2)-radius
        length = np.sqrt(length2)
        for i, group in enumerate(zone.array(0x10, 0x70)):
            if not group.u8(0x24) & 2 or distance > group.f32(0x54):
                continue
            if (z, i) not in cache:
                cache[z, i] = _choices(config, group, fields["difficulty"])
            choices = cache[z, i]
            if min(c.shape.radius for c in choices) <= min(width, length):
                # The SDK build's street prop rule uses ZoneSettings +230
                # for the divisor, separate from the group density.
                yield zone.u32(0x230), F(group.f32(0x54)), choices, (a, b, dx, dy, length2, F(width))
                break


def _overlaps(body, others):
    """+FCC680 with the road-contact bit clear. Only stamps can veto this placement."""
    a, b, c, d = body.box
    for other in others:
        l, m, n, o = other.box
        if l <= c and m <= d and n >= a and o >= b and _contact(body, other)[0] > np.finfo(F).eps:
            return True
    return False


def _repeated(stamps, x, y, distance, world):
    """+FCCD90 queries a half-size square of bins before the full distance test."""
    def cell(p):
        return min(63, max(0, int(p/world*F(64))))

    r = distance*F(.5)
    a, b, c, d = cell(x-r), cell(y-r), cell(x+r), cell(y+r)
    for stamp in stamps:
        l, m, n, o = stamp.bounds
        if (cell(F(l)) <= c and cell(F(m)) <= d and cell(F(n)) >= a and cell(F(o)) >= b
                and (x-F(stamp.x))**2+(y-F(stamp.y))**2 <= distance*distance):
            return True
    return False


def _attempt(rng, choices, slot, count, segment, split, center, cutoff, other, by_id):
    """+FB1DB0 tests at most ten draws for one shuffled slot."""
    x, y, dx, dy, length2, width = segment
    length = np.sqrt(length2)
    i, j = -dx/length, -dy/length
    for _ in range(10):
        choice = _choose(rng, choices)
        if choice is None or (not choice.endpoints and slot in (0, count-1)):
            continue
        if choice.width > width or choice.length*choice.length > length2:
            continue
        side = (F(rng.fraction())-F(.5)) * (width-choice.width)
        along = F(rng.fraction())
        if split:
            along = (along + F(slot))/F(count)
        u, v = x+(side*j+along*dx), y+(side*(-i)+along*dy)
        radius, margin = cutoff
        if np.sqrt((u-center)**2+(v-center)**2)-radius > margin:
            continue
        shape = choice.shape
        if choice.spacing > 0 and _repeated(by_id.get(shape.sid, ()), u, v, choice.spacing, center+center):
            continue
        mode = shape.stamp.u8(0x60)
        if 1 <= mode <= 6:
            yaw = F(rotation(shape.stamp, rng))
        else:
            norm = np.sqrt(i*i+j*j)
            yaw = direction_approx(i/norm, j/norm)
            if not 7 <= mode <= 11 and rng.fraction() > .5:
                yaw += PI
        body = shape.body(u, v, yaw, 0)
        if not _overlaps(body, other):
            other.append(body)
            return Stamp(shape.sid, float(u), float(v), float(yaw), tuple(map(float, body.box)))
    return None


def city_stamps(config, fields, seed, routes, areas, roads, *, parameters=None, occupied=()):
    """Return street props in placement order and the final op 171 MMIX state.

    Pass the updated boundary and the already registered mission, satellite
    and crossing stamps when continuing an existing structured layout.
    """
    params = config.parameters(fields) if parameters is None else parameters
    if params["map_type"] != 2:
        raise ValueError("Expected a structured city or factory map")
    center = F(params["world"])*F(.5)
    radius = center*F(params.get("boundary_fraction", params["mission_fraction"]))
    settings, = config.records("generation_settings")
    split = bool(settings.u8(0x60) & 1)
    rng = Random(seed, "place_city_road_stamps")
    other, by_id, result = [], {}, []
    for stamp in occupied:
        shape = _Shape(stamp.stamp_id, config.stamps[stamp.stamp_id])
        other.append(shape.body(F(stamp.x), F(stamp.y), stamp.yaw, 0))
        by_id.setdefault(stamp.stamp_id, []).append(stamp)
    for limit, margin, choices, segment in _groups(config, fields, routes, areas, roads["widths"], center, radius):
        order = _order(rng, limit)
        for slot in order:
            stamp = _attempt(rng, choices, slot, len(order), segment, split, center, (radius, margin), other, by_id)
            if stamp is not None:
                result.append(stamp)
                by_id.setdefault(stamp.stamp_id, []).append(stamp)
    return result, rng.state
