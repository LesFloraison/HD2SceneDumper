"""Op 160. Mandatory and optional exploration stamps on ordinary route cells."""
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

from generation_locations import Location, Random, allowed_map, eligible, rotation
from generation_math import F
from generation_routes import poisson_rectangle
from generation_spread import Shape, _Sampler, collides, ordered, spacing
from generation_voronoi_regions import link_locations


_GROUP = 0x832B6BEB
_MANDATORY = "generate_mandatory_exploration_locations"
_OPTIONAL = "generate_optional_exploration_locations"


@dataclass
class _Template:
    location: Location
    shape: Shape
    tags: set
    max_count: int
    limit_id: int
    min_distance: F
    weight: F
    zones: dict


def _queue(settings, fields, state, optional):
    # +F95310 receives a copy of the shared seed from the first invocation.
    rng = Random(0, _MANDATORY)
    rng.state = state
    entries = []
    for row in settings.array(0x70, 20):
        low, high = row.u8(16) & 15, row.u8(16) >> 4
        if ((low < 15 and fields["difficulty"] < low)
                or (high < 15 and fields["difficulty"] > high)):
            continue
        count = rng.index(1 + row.u32(8) - row.u32(4)) if optional else row.u32(4)
        entries.extend([(row.u32(0), row.u32(12))] * count)
    for i in range(len(entries) - 1):
        j = i + 1 + rng.index(len(entries) - 1 - i)
        entries[i], entries[j] = entries[j], entries[i]
    return [tag for tag, _ in ordered(entries, key=lambda item: item[1])]


def _templates(config, settings, fields):
    maps = {r.u8(0): r.u16(2) for r in settings.array(0x180, 4)}
    filters = {r.u32(0): r for r in settings.array(0x170, 0x38)}
    planet_type = config.planet(fields["planet_settings"]).u32(0x2d0)
    tags = {r.u32(0) for r in settings.array(0x70, 20)}
    for i, cat in enumerate(config.locations[_GROUP].array(0x28, 24)):
        for j, v in enumerate(cat.array(8, 456)):
            if not allowed_map(maps, fields["race"], planet_type, v):
                continue
            if not eligible(v, fields, filters, set()):
                continue
            active = {r.u32(0) for r in v.array(0x180, 4)} & tags
            if not active:
                continue
            if v.u8(0x1b8):
                raise ValueError("Unsupported exploration attachment requirement")
            loc = Location(_GROUP, i, j, 0., 0., 10, 1, 2, v.u64(8), 0.)
            yield _Template(loc, Shape.read(config, loc), active, v.u8(0x15c), v.u32(0x168),
                            F(v.f32(0x164)), F(v.f32(0x68)),
                            {r.u32(0): F(r.f32(4)) for r in v.array(0x170, 8)})


def _sites(rng, settings, center, radius):
    lo, hi = center - radius, center + radius
    points = poisson_rectangle(_Sampler(rng), F(settings.f32(0x68)), (lo, lo, hi, hi))
    for i in range(len(points)):
        j = i + rng.index(len(points) - i)
        points[i], points[j] = points[j], points[i]
    return points


def _forbidden(region, routes, areas, center, radius):
    ids = set(range(1, 7))
    for i in range(16):
        row = region.inline(0x238 + 68 * i, 68)
        if row.u8(32) == 2:
            ids.add(row.u32(0))
    cells, sites, first, last = [], [], [], []
    for k, key in enumerate(areas["ids"]):
        if key not in ids:
            continue
        edges = [routes.edges[e].points for e in routes.cells[k]]
        x, y = zip(*(p for edge in edges for p in edge))
        dx = center - max(min(x), min(max(x), center))
        dy = center - max(min(y), min(max(y), center))
        if dx*dx + dy*dy > radius*radius:
            continue
        cells.append(k)
        for a, b in edges:
            sites.append(routes.sites[k])
            first.append(a)
            last.append(b)
    return set(cells), np.asarray(sites, F), np.asarray(first, F), np.asarray(last, F)


def _border_distance2(x, y, forbidden):
    cells, sites, a, b = forbidden
    if not cells:
        return F(np.inf)
    p = np.array([x, y], F)
    # +F2BCD0 tests the full blocked polygon via every edge and cell center.
    if np.any(np.sum((p-sites)*(p-a), axis=1) < 0) or np.any(np.sum((p-sites)*(p-b), axis=1) < 0):
        return F(0.)
    line = b - a
    denom = np.sum(line*line, axis=1)
    t = np.sum((p-a)*line, axis=1) / np.maximum(denom, F(1e-20))
    nearest = a + np.clip(t, F(0), F(1))[:, None]*line
    return np.min(np.sum((p-nearest)**2, axis=1))


def _select(rng, choices):
    total = sum((w for _, _, w in choices), F(0))
    ticket = F(rng.fraction()) * total
    for candidate, angle, weight in choices:
        if weight > ticket:
            return candidate, angle
        ticket -= weight
    return choices[-1][:2]


def explorations(config, fields, seed, locations, grid, routes, owners, areas, *, optional=False):
    """Return new locations and end state. Areas must include op 124 overrides."""
    settings, = config.records("generation_settings")
    params = config.parameters(fields)
    if params["region_name"] != "region_sandy_mountain_islands":
        raise ValueError("Unsupported exploration region")
    center = F(params["world"] * .5)
    radius = center * F(params["mission_fraction"])
    rng = Random(seed, _OPTIONAL if optional else _MANDATORY)
    state = Random(seed, _MANDATORY).draw() if optional else rng.draw()
    queue = _queue(settings, fields, state, optional)
    templates = list(_templates(config, settings, fields))
    limits = {r.u32(0): r.u32(4) for r in settings.array(0x80, 8)}
    used = Counter()
    counts = Counter(loc.stamp_id for loc in locations)
    placed = [(Shape.read(config, loc), loc) for loc in locations]
    result = []
    forbidden = _forbidden(config.region(fields), routes, areas, center, radius)
    points = _sites(rng, settings, center, radius)
    cells = link_locations(grid, owners, points)
    cursor = 0
    for (x, y), cell in zip(points, cells):
        d2 = (center-x)**2 + (center-y)**2
        if d2 > radius*radius or rng.fraction() > settings.f32(0x6c):
            continue
        if cursor == len(queue) or cell in forbidden[0]:
            continue
        zone = areas["cells"][cell]
        others = [(np.sqrt((x-F(loc.x))**2+(y-F(loc.y))**2) - other.radius, other)
                  for other, loc in placed]
        if any(dist <= other.radius for dist, other in others):
            continue
        dist, near = min(others, key=lambda pair: pair[0])
        border2 = _border_distance2(x, y, forbidden)
        for offset in range(cursor, len(queue)):
            tag = next((k for k in queue[offset:] if k is not None), None)
            if tag is None:
                break
            choices = []
            for t in templates:
                if tag not in t.tags or (t.zones and zone not in t.zones):
                    continue
                sid = t.location.stamp_id
                if counts[sid] >= t.max_count or used[t.limit_id] >= limits.get(t.limit_id, 2**32):
                    continue
                r = t.shape.radius
                edge = radius - r*F(settings.f32(0x2c)) - F(settings.f32(0x30)) - np.sqrt(d2)
                if r >= min(dist, edge) or r*r >= border2 or spacing(settings, t.shape, near) > dist-r:
                    continue
                if any(loc.stamp_id == sid and (x-loc.x)**2 + (y-loc.y)**2 < t.min_distance**2
                       for loc in result):
                    continue
                angle = rotation(t.shape.stamp, rng)
                if not collides(settings, t.shape, x, y, angle, placed):
                    choices.append((t, angle, t.weight * t.zones.get(zone, F(1))))
            if choices:
                choice, angle = _select(rng, choices)
                loc = replace(choice.location, x=float(x), y=float(y), angle=angle, exploration_tag=tag)
                result.append(loc)
                placed.append((choice.shape, loc))
                used[choice.limit_id] += 1
                counts[loc.stamp_id] += 1
                queue[offset] = None
                cursor += int(offset == cursor)
                break
    return result, rng.state
