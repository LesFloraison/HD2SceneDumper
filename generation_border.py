"""Map-border placeholders and faction zone overrides, build 25480438."""
import numpy as np

from generation_clusters import variant
from generation_locations import Location, Random
from generation_math import F, HALF_PI, _center, cos_approx, sin_approx, stamp_radius
from generation_passes import pass_seed


def border_locations(config, fields, seed):
    """Op 133, +F77F30. The spacing test includes only new border points."""
    rng = Random(seed, "generate_map_border")
    flags = config.region(fields).u8(0x58)
    if not flags & 1:
        return [], rng.state
    if not flags & 2:
        raise ValueError("Ocean-clipped borders require an ocean direction")
    world = F(config.parameters(fields)["world"])
    lo, hi = world*F(.1), world*F(.9)
    group = 0xb99821b3 if 0xb99821b3 in config.locations else 0
    result = []
    for axis, fixed in ((0, lo), (1, lo), (0, hi), (1, hi)):
        # +C1F23F sets distance 100 and counts [1,2]. At +F780DA the
        # difference is the dividend, the random high word is the divisor.
        count = 1 + (2-1) % (rng.draw() >> 32)
        for _ in range(1024):
            # Both draws advance even for the coordinate fixed by the edge.
            value = (F(rng.fraction()), F(rng.fraction()))[axis] * world
            value = min(hi, max(lo, value))
            x, y = (value, fixed) if axis == 0 else (fixed, value)
            if any(np.sqrt((x-F(p.x))**2 + (y-F(p.y))**2) < F(100) for p in result):
                continue
            result.append(Location(group, 255, 255, float(x), float(y), 0, 1, 8, 0, 0.))
            count -= 1
            if not count:
                break
    return result, rng.state


class _Cells:
    """Route cell edge lists in their original, pre-weld coordinates."""

    def __init__(self, routes):
        self.sites = np.asarray(routes.sites, F)
        self.owner = np.repeat(np.arange(len(routes.cells)), list(map(len, routes.cells)))
        edges = [routes.edges[e].points for cell in routes.cells for e in cell]
        self.a, self.b = np.asarray(edges, F).transpose(1, 0, 2)
        self.lo = np.full_like(self.sites, np.inf)
        self.hi = np.full_like(self.sites, -np.inf)
        np.minimum.at(self.lo, self.owner, np.minimum(self.a, self.b))
        np.maximum.at(self.hi, self.owner, np.maximum(self.a, self.b))

    def circle(self, center, radius):
        # +F2C220. Broad phase uses strict circle/AABB overlap. An edge
        # passes if the point is between site and endpoint or near the line.
        p = np.asarray(center, F)
        radius2 = radius * radius
        near = np.clip(p, self.lo, self.hi)
        active = ((near-p)**2).sum(axis=1) < radius2
        mask = active[self.owner]
        ids = self.owner[mask]
        a, b, s = self.a[mask]-p, self.b[mask]-p, self.sites[ids]-p
        edge = b-a
        length2 = (edge*edge).sum(axis=1)
        t = -(a*edge).sum(axis=1) / np.maximum(length2, F(1e-20))
        q = a + np.clip(t, F(0), F(1))[:, None]*edge
        hit = ((s == 0).all(axis=1) | ((a*s).sum(axis=1) < 0) |
               ((b*s).sum(axis=1) < 0) | ((q*q).sum(axis=1) < radius2))
        result = np.zeros(len(active), bool)
        result[ids[hit]] = True
        return result

    def box(self, rect, loc, extra):
        # +FC8D50 and +F2C450 use the expanded rectangle's AABB, including
        # cells that only touch its bounds.
        angle = F(loc.angle) - HALF_PI
        center = np.asarray(_center(rect, loc.x, loc.y, angle), F)
        angle += F(rect.f32(16))
        c, s = abs(cos_approx(angle)), abs(sin_approx(angle))
        dx, dy = F(rect.f32(8))+extra, F(rect.f32(12))+extra
        extent = np.asarray([dx*c+dy*s, dx*s+dy*c], F)
        return ((self.lo <= center+extent) & (self.hi >= center-extent)).all(axis=1)


def _zone_rule(region, key, race):
    """+F28820. Resolve the faction remap with no live campaign override."""
    overrides = [region.inline(0x123c+28*i, 28) for i in range(16)]
    # +F71A4F..+F71A7B places zero in the pass context at +D8 when
    # there is no active campaign entry. +F28A3A accepts that value
    # or the wildcard 14. Shared cities also have conditional rows for 9.
    options = [r for r in overrides if r.u32(8) == key and
               (not r.u8(16) & 15 or r.u8(16) & (1 << (race-2))) and r.u32(20) in (0, 14)]
    replacement = min(options, key=lambda r: r.u32(24)).u32(0) if options else key
    rules = {row.u32(0): row for row in (region.inline(0x238+i*68, 68) for i in range(16))}
    return rules.get(replacement, rules.get(key))


def _changes(v, loc):
    if v.u32(0x138):
        yield v.u32(0x138), F(v.f32(0x148)), F(v.f32(0x14c)), bool(v.u8(0x160) & 0x40)
    for row in v.array(0x1a8, 16):
        if row.u32(0) and row.u8(13) in (0, loc.subregion):
            yield row.u32(0), F(row.f32(4)), F(row.f32(8)), bool(row.u8(12) & 1)


def paint_faction_zone(config, fields, seed, locations, *, routes=None, areas=None):
    """Op 40. Apply selected template overrides to the working route cells."""
    race = fields["race"]
    name = {2: "add_bug_infestation_zone", 3: "add_cyborg_zone", 4: "add_illuminate_zone"}.get(race)
    if fields.get("mission_kind") == 3:
        # +C1F768..+C1F861 schedules the common zone pass without
        # selecting any of the three enemy faction masks.
        return pass_seed(seed, "add_super_earth_zone")
    if not name:
        raise ValueError("Unknown faction for zone placement")
    state = pass_seed(seed, name)
    region = config.region(fields)
    if region.u8(0x684) & 1:
        return state
    groups = {r.u32(0): r.array(8, 0x1e8) for r in config.records("satellite_groups")}
    cells = None
    t = np.clip(F(fields["difficulty"]-1) / F(9), F(0), F(1))
    for loc in locations:
        if loc.variant == 255 or loc.category == 255:
            continue
        v = groups[loc.group][loc.variant] if loc.group in groups else variant(config, loc)
        if not v.u8(0xe8) & (1 << (race-2)):
            continue
        for key, radius, scale, force in _changes(v, loc):
            rule = _zone_rule(region, key, race)
            extra = radius * ((F(1)-t) + t*scale)
            if rule is None or extra < 0:
                continue
            if routes is None or areas is None:
                raise ValueError("Faction zone placement requires the route diagram and cells")
            if cells is None:
                cells = _Cells(routes)
            stamp = config.stamps[loc.stamp_id]
            if rule.u8(0x21) & 1:
                hit = np.zeros(len(routes.cells), bool)
                for circle in stamp.array(0, 20):
                    center = _center(circle, loc.x, loc.y, F(loc.angle)-HALF_PI)
                    hit |= cells.circle(center, F(circle.f32(8))+extra)
                for box in stamp.array(16, 28):
                    hit |= cells.box(box, loc, extra+extra)
            else:
                hit = cells.circle((loc.x, loc.y), stamp_radius(stamp)+extra)
            for i in np.flatnonzero(hit):
                if force or not 1 <= areas["ids"][i] <= 6:
                    areas["ids"][i] = key
                    areas["cells"][i] = rule.u32(4)
                    areas["groups"][i] = rule.u32(16)
    return state
