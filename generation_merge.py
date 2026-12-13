"""Route-cell components and authored crossing locations, build 25480438."""
from dataclasses import replace

import numpy as np

from generation_locations import Location, LocationFilter, Random, subregions
from generation_math import F, HALF_PI, _center, direction_approx
from generation_passes import pass_seed


_CROSSING_GROUP = 0x417CA3D9


def _bridge(neighbors, inside, occupied, labels, source, target):
    """+F67210. Search from unoccupied cells in cell/edge order, up to 7 steps."""
    best = None

    def visit(cell, path):
        if cell in occupied or len(path) >= (len(best) if best is not None else 8):
            return None
        for other in neighbors[cell]:
            if not inside[other] or labels[other] == source:
                continue
            if labels[other] == target:
                return path
            if labels[other] == -1:
                result = visit(other, path + [other])
                if result is not None:
                    return result
        return None

    for i, label in enumerate(labels):
        if label == source:
            path = visit(i, [])
            if path is not None:
                best = path
    return best


def fix_unreachable(config, fields, routes, areas):
    """Op 125, +F67980. Repair disconnected terrain in place, or request a retry.

    The ordinary pipeline checks the whole route cell against the mission
    radius. Special cells (IDs 1..6) cannot be traversed until bridged.
    """
    params = config.parameters(fields)
    center = F(params["world"] * .5)
    radius2 = (center * F(params["mission_fraction"]))**2
    in_range = [all((F(x)-center)**2 + (F(y)-center)**2 <= radius2 for x, y in edge.points)
                for edge in routes.edges]
    inside = [all(in_range[e] for e in edges) for edges in routes.cells]
    neighbors = [routes.neighbors(i) for i in range(len(routes.cells))]
    ids, occupied = areas["ids"], areas["owners"]
    labels = [-1] * len(ids)
    components = []
    for root in range(len(ids)):
        if labels[root] != -1 or not inside[root] or 1 <= ids[root] <= 6:
            continue
        current = len(components)
        labels[root] = current
        members = [root]
        for i in members:
            for j in neighbors[i]:
                if labels[j] == -1 and inside[j] and not 1 <= ids[j] <= 6:
                    labels[j] = current
                    members.append(j)
        components.append((sorted(members), any(i in occupied for i in members)))
    if len(components) < 2:
        return False
    main = max((j for j, (_, used) in enumerate(components) if used),
               key=lambda j: len(components[j][0]), default=-1)
    for j, (members, used) in enumerate(components):
        if j == main:
            continue
        path = _bridge(neighbors, inside, occupied, labels, j, main) if main >= 0 else None
        if path is not None and (used or len(members) > len(path)):
            # +F67EA0 uses the last cell of the smaller island as the donor.
            source = members[-1]
            for i in members:
                labels[i] = main
            recipients = path
        else:
            if used or len(members) > 8:
                return True
            # +F66B80. Absorb an empty island into a neighbouring special
            # zone, then fall back to the first blocked neighbour or zone.
            adjacent = [k for i in members for k in neighbors[i]]
            source = next((k for k in adjacent if 1 <= ids[k] <= 6), None)
            if source is None:
                source = next((k for k in adjacent if not inside[k]), None)
            if source is None:
                source = next((k for k, key in enumerate(ids) if 1 <= key <= 6), None)
            if source is None:
                return True
            recipients = members
            for i in members:
                labels[i] = 0
        for i in recipients:
            for field in ("ids", "groups", "cells"):
                areas[field][i] = areas[field][source]
    return False


def _crossing_choices(config, fields):
    """+F83144. Split a template's weight across its available location flags."""
    group = config.locations.get(_CROSSING_GROUP)
    if group is None:
        return
    allowed = LocationFilter(config, fields)
    for category, cat in enumerate(group.array(0x28, 24)):
        for index, v in enumerate(cat.array(8, 456)):
            if not allowed(v):
                continue
            regions = subregions(v)
            total = sum((F(allowed.weights.get(k, 0)) for k in regions), F(0))
            if total <= 0:
                continue
            for k in regions:
                weight = F(v.f32(0x68)) * F(allowed.weights.get(k, 0)) / total
                if weight > 0:
                    yield category, index, k, v.u64(8), float(weight)


def _crossings(config, fields):
    return next(_crossing_choices(config, fields), None) is not None


def _span(edge):
    (x, y), (u, v) = edge.points
    dx, dy = F(u)-F(x), F(v)-F(y)
    return dx, dy, np.sqrt(dx*dx + dy*dy)


def _can_cross(routes, index, flags, ids, chances):
    """+F64080. Both ends must terminate away from other potential crossings."""
    edge = routes.edges[index]
    for vertex in edge.vertices:
        for other in routes.vertex_edges[vertex]:
            if other == index:
                continue
            pair = routes.edges[other].cells
            if flags[other] & 0x20 or min(pair) < 0:
                return False
            if all(chances.get(ids[c], (0., 0.))[1] > 0 for c in pair):
                return False
    # +C20948. The ordinary pipeline sets a strict minimum length of 30 m.
    return _span(edge)[2] > F(30)


def merge_subregions(config, fields, seed, routes, areas, edge_types, edge_flags):
    """Op 19, +F63C00. Each cell stores a half-open slice into the discovery order."""
    crossings = _crossings(config, fields)
    if crossings:
        params = config.parameters(fields)
        center = F(params["world"] * .5)
        radius2 = (center * F(params["mission_fraction"]))**2
        zones = config.records("zone_data")
        blocked = {i for i, zone in enumerate(areas["cells"]) if zones[zone-1].u8(0x170) & 1}
    region = config.region(fields)
    chances = {}
    for i in range(16):
        rule = region.inline(0x238 + 68 * i, 68)
        if not rule.u32(0):
            break
        chances[rule.u32(0)] = rule.f32(0x14), rule.f32(0x18)
    ids = areas["ids"]
    if (len(ids) != len(routes.cells) or len(edge_types) != len(routes.edges)
            or len(edge_flags) != len(routes.edges)):
        raise ValueError("Inconsistent route graph dimensions")
    rng = Random(seed, "merge_subregions")
    flags = list(edge_flags)
    merged = [None] * len(ids)
    order = []
    for root, key in enumerate(ids):
        if merged[root] is not None:
            continue
        chance, crossing = chances.get(key, (.5, 0.))
        start = len(order)
        stack = [root]
        found = {root}
        order.append(root)
        while stack:
            cell = stack.pop()
            # +F63DBF and +F63E6F. This switch stays off after the first
            # blocked zone, even when it belongs to a different component.
            if crossings and cell in blocked:
                crossings = False
            for e in routes.cells[cell]:
                a, b = routes.edges[e].cells
                other = a if b == cell else b
                if flags[e] & 4 or other < 0 or merged[other] is not None:
                    continue
                if crossings and other in blocked:
                    crossings = False
                if ids[other] != key:
                    continue
                # Both sides of an internal edge consume a draw, even when
                # the neighbour is already queued in the current component.
                if rng.fraction() > chance and not flags[e] & 3:
                    continue
                if crossings:
                    x, y = routes.edges[e].points[0]
                    dx, dy = F(x)-center, F(y)-center
                    # +F63F60. Even a zero crossing probability consumes
                    # a second draw on ordinary edges within mission bounds.
                    if dx*dx + dy*dy < radius2 and (flags[e] & 8 or rng.fraction() < crossing):
                        if crossing > 0:
                            if _can_cross(routes, e, flags, ids, chances):
                                flags[e] |= 0x20
                            elif flags[e] & 8:
                                continue
                if flags[e] & 8 and not flags[e] & (2 | 0x20):
                    continue
                flags[e] = (flags[e] & ~1) | 2
                if other not in found:
                    found.add(other)
                    order.append(other)
                    stack.append(other)
        for cell in found:
            merged[cell] = (start, len(order))
            for e in routes.cells[cell]:
                if edge_types[e] == 1 or flags[e] & 4 or (flags[e] & 8 and not flags[e] & 32):
                    continue
                a, b = routes.edges[e].cells
                if a in found and b in found:
                    flags[e] |= 2
    return dict(merged=merged, order=order, flags=flags,
                active=[i for i, f in enumerate(flags) if not f & 2], end_state=rng.state)


def apply_crossing_vertices(routes, vertices):
    """Update welded vertices and the corresponding ends of every incident edge."""
    for k, x, y in vertices:
        if not 0 <= k < len(routes.vertices) or not np.isfinite((x, y)).all():
            raise ValueError("Invalid crossing vertex")
        routes.vertices[k] = x, y
        for i in routes.vertex_edges[k]:
            edge = routes.edges[i]
            points = list(edge.points)
            points[edge.vertices.index(k)] = x, y
            routes.edges[i] = replace(edge, points=tuple(points))


def _entry_span(stamp, x, y, yaw):
    """+F29BD0. World-space distance between the first two spline entries."""
    entries = stamp.array(0x20, 12)
    if not entries:
        return F(0)
    if len(entries) < 2:
        raise ValueError("Crossing stamp requires a pair of spline entries")
    splines = stamp.array(0x30, 32)
    def point(entry):
        p = splines[entry.u8(9)].array(8, 8)[entry.u8(10)]
        return _center(p, x, y, yaw-HALF_PI)
    a, b = point(entries[0])
    c, d = point(entries[1])
    return np.sqrt((a-c)*(a-c) + (b-d)*(b-d))


def crossing_locations(config, fields, seed, routes, merge):
    """Op 136. Append crossing stamps and fit their adjacent road endpoints."""
    rng = Random(seed, "generate_crossing_locations")
    result, updates = [], []
    merge["crossing_vertices"] = updates
    edges = [i for i, flag in enumerate(merge["flags"]) if flag & 0x20]
    if not edges:
        return result, rng.state
    choices = list(_crossing_choices(config, fields))
    for i in edges:
        category, index, region, key, _ = rng.weighted(choices, lambda row: row[-1])
        edge = routes.edges[i]
        (a, b), (c, d) = edge.points
        x, y = (F(a)+F(c))*F(.5), (F(b)+F(d))*F(.5)
        dx, dy, length = _span(edge)
        if length <= 0:
            raise ValueError("Degenerate crossing edge")
        nx, ny = dx/length, dy/length
        yaw = direction_approx(nx, ny)
        # The native op creates a stamp directly, so preserve its rotation
        # when projecting the location back to a stamp for later passes.
        result.append(Location(_CROSSING_GROUP, category, index, float(x), float(y),
                               0, region, 2, key, float(yaw)))
        if key:
            delta = length - _entry_span(config.stamps[key], x, y, yaw)
            for k, (px, py), t in zip(edge.vertices, edge.points, (F(.5), F(-.5)), strict=True):
                updates.append((k, float(F(px)+delta*nx*t), float(F(py)+delta*ny*t)))
    # Op 19 disallows crossings with shared vertices, so the updates commute.
    apply_crossing_vertices(routes, updates)
    return result, rng.state


def route_stamps(config, fields, seed):
    """Op 9, +F35560. With no RouteSettings references, every route is skipped."""
    region = config.region(fields)
    for i in range(9):
        ref = region.inline(0x160 + 24 * i, 24)
        if ref.pointer(0, 1) or ref.u32(16) or ref.u8(8):
            raise ValueError("Unsupported route stamp settings")
    return [], pass_seed(seed, "generate_on_route_stamps")
