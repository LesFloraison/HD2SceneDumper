"""Cellular colony passes and subregion growth, build 25480438."""
from generation_border import _zone_rule
from generation_locations import Random
from generation_math import F
from generation_voronoi_regions import link_locations


_COLONY = 24


def _copy_cells(areas, changes):
    # +F6DB93, +F6E3BA and +F69970 queue pointers, not copies of the
    # cell data. An earlier write can change a later donor in this pass.
    for src, dst in changes:
        for key in ("ids", "groups", "cells"):
            areas[key][dst] = areas[key][src]


def _smooth(rng, areas, neighbors, protected, *, fill, grow, shrink):
    """Op 41. Each cell takes its last matching neighbour as the donor."""
    ids = areas["ids"]
    pending = []
    for i, adj in enumerate(neighbors):
        same = [j for j in adj if ids[j] == _COLONY]
        if ids[i] == _COLONY:
            other = [j for j in adj if ids[j] != _COLONY]
            if len(same) < 2 and other and rng.fraction() < shrink:
                pending.append((other[-1], i))
        elif len(same) >= fill and rng.fraction() < grow:
            pending.append((same[-1], i))
    # The lock test happens after, not before, consumption of the draw.
    _copy_cells(areas, ((a, b) for a, b in pending if b not in protected))


def _corridors(rng, areas, neighbors, protected, sites, grid, owners):
    """Op 42. Thin straight corridors, or fill the diagonal at a corner."""
    ids = areas["ids"]
    pending = []
    for i, adj in enumerate(neighbors):
        if ids[i] != _COLONY:
            continue
        city = [j for j in adj if ids[j] == _COLONY]
        if len(city) != 2:
            continue
        (ax, ay), (bx, by) = (sites[j] for j in city)
        if ax == bx or ay == by:
            other = next((j for j in adj if ids[j] != _COLONY), None)
            if other is not None:
                pending.append((other, i))
        else:
            x, y = sites[i]
            point = (bx if ax == x else ax, by if ay == y else ay)
            dst, = link_locations(grid, owners, [point])
            pending.append((i, dst))
    # Unlike op 41, protected cells do not advance the stream.
    _copy_cells(areas, ((a, b) for a, b in pending if b not in protected and rng.fraction() < .5))


def _expand(rng, areas, neighbors, chances):
    """Op 182. A boundary cell is offered to its first eligible neighbour."""
    ids = areas["ids"]
    pending, tried = [], set()
    for i, value in enumerate(ids):
        chance = chances.get(value, 0.)
        if chance <= 0:
            continue
        for j in neighbors[i]:
            if j in tried or ids[j] == value:
                continue
            tried.add(j)
            adjacent = neighbors[j]
            ratio = F(sum(ids[n] != ids[j] for n in adjacent)) / F(len(adjacent))
            if rng.fraction() <= chance and ratio >= .5 and rng.fraction() <= ratio:
                pending.append((i, j))
    _copy_cells(areas, pending)


def grow_zones(config, fields, seed, grid, routes, owners, areas):
    """Update final route-cell types in place and return the four RNG states."""
    holes = Random(seed, "cellular_automata_colony_fix_holes")
    corridors = Random(seed, "cellular_automata_corridor_colony")
    even = Random(seed, "cellular_automata_colony_even_out")
    expansion = Random(seed, "subregion_expansion")
    region = config.region(fields)
    if not region.u8(0x684) & 1:
        ids = areas["ids"]
        chances = {}
        for key in set(ids):
            rule = _zone_rule(region, key, fields["race"])
            if rule is not None and rule.f32(0x1c) > 0:
                chances[key] = rule.f32(0x1c)
        if _COLONY in ids or chances:
            neighbors = [list(dict.fromkeys(routes.neighbors(i))) for i in range(len(ids))]
            if _COLONY in ids:
                protected = set(areas["owners"]) | {i for i, key in enumerate(ids) if key == _COLONY}
                _smooth(holes, areas, neighbors, protected, fill=4, grow=1., shrink=0.)
                _corridors(corridors, areas, neighbors, protected, routes.sites, grid, owners)
                _smooth(even, areas, neighbors, protected, fill=3, grow=.5, shrink=.5)
            if chances:
                _expand(expansion, areas, neighbors, chances)
    return dict(colony_holes=holes.state, colony_corridors=corridors.state,
                colony_even=even.state, expansion=expansion.state)
