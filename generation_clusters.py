"""Ops 24 and 158. Group initial locations and compute final mission boundaries."""
from dataclasses import dataclass, field

import numpy as np

from generation_locations import Random
from generation_math import F, TAU, PI, sin_approx, cos_approx, stamp_radius


@dataclass
class Cluster:
    x: float = 0.
    y: float = 0.
    radius: float = 0.
    subregion: int = 1
    members: list[int] = field(default_factory=list)


def variant(config, loc):
    return config.locations[loc.group].array(0x28, 24)[loc.category].array(8, 456)[loc.variant]


def mission_boundary(config, params, locations):
    """Op 158, +F85B70. Only expand the boundary once all locations are frozen."""
    half = F(params["world"] * .5)
    radius = half * F(params["mission_fraction"])
    satellites = None
    for loc in locations:
        if not loc.stamp_id or loc.variant == 255 or loc.category == 255:
            continue
        if hasattr(loc, "parent_index"):
            if satellites is None:
                satellites = {r.u32(0): r for r in config.records("satellite_groups")}
            template = satellites[loc.group].array(8, 0x1e8)[loc.variant]
        else:
            template = variant(config, loc)
        if template.f32(0x16c) != np.finfo(F).max:
            continue
        dx, dy = F(loc.x) - half, F(loc.y) - half
        extent = np.sqrt(dx*dx + dy*dy) + stamp_radius(config.stamps[loc.stamp_id])
        radius = max(radius, extent)
    return float(radius / half)


def arrange(groups, rng, params, settings, centered):
    """+F799B1. Shuffle destination indices, drawing from the full range each time."""
    count = len(groups)
    half = F(params["world"] * .5)
    u = F(rng.fraction())
    radius = (F(1) - u) * F(settings.f32(0x14)) + u * F(settings.f32(0x18))
    radius *= half * F(params["mission_fraction"])
    if count == 1:
        radius = F(0)
    centered = centered or rng.fraction() > 1. - settings.f32(0x10)
    step = TAU / F(max(3, count - int(centered)))
    start = F(rng.fraction()) * PI
    order = list(range(count))
    for i in range(count - 1, 0, -1):
        j = rng.index(count)
        order[i], order[j] = order[j], order[i]
    for i, j in enumerate(order):
        if centered and j == count - 1:
            groups[j].x = groups[j].y = float(half)
        else:
            theta = F(i) * step + start
            groups[j].x = float(half + cos_approx(theta) * radius)
            groups[j].y = float(half + sin_approx(theta) * radius)


def clusters(config, fields, seed, locations):
    settings, = config.records("generation_settings")
    mode = config.mode_settings(fields)
    rng = Random(seed, "generate_location_clusters")
    groups = []
    radii = [stamp_radius(config.stamps[t.stamp_id]) for t in locations]
    flags = [variant(config, t).u16(0x160) for t in locations]
    for i in range(5):
        subset = [j for j, loc in enumerate(locations) if loc.subregion == i + 1]
        if not subset and mode.f32(0xf0 + 4*i) <= 0:
            continue
        lo, hi = settings.u32(0xa8 + 16*i), settings.u32(0xac + 16*i)
        if lo and hi:
            count = lo + rng.index(hi - lo + 1)
        else:
            total = sum((radii[j] for j in subset), F(0))
            count = min(4, int(total / F(150) + F(1)))
        groups.extend(Cluster(subregion=i+1) for _ in range(min(len(subset), count)))
    if not groups or any(t.kind not in (1, 3, 5, 6, 7, 8, 9) for t in locations):
        raise ValueError("Unsupported cluster population")
    arrange(groups, rng, config.parameters(fields), settings, any(v & 0x100 for v in flags))

    def special(i):
        return locations[i].kind == 6 or flags[i] & 0x80

    # +F79FD8..+F7A0C6. Outposts and then respawn points (+F79110)
    # balance their own counts. Other kinds minimize the total radius.
    for kinds in ((7,), (6,), (3,), (9,), (1, 5, 8)):
        for j, loc in enumerate(locations):
            if loc.kind not in kinds:
                continue
            candidates = [g for g in groups if g.subregion == loc.subregion and len(g.members) < 24
                          and not (special(j) and any(special(i) for i in g.members))]
            if not candidates:
                raise ValueError("No matching location cluster")
            if loc.kind in (3, 9):
                best = min(candidates, key=lambda g: sum(locations[i].kind == loc.kind for i in g.members))
            else:
                best = min(candidates, key=lambda g: g.radius)
            best.members.append(j)
            best.radius = float(F(best.radius) + radii[j])
    return groups
