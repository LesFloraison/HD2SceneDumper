"""Connected route-cell groups on ordinary maps, build 25480438."""
from generation_locations import Random, allowed_map, eligible
from generation_passes import pass_seed


def _crossings(config, fields):
    group = config.locations.get(0x417ca3d9)
    if group is None:
        return False
    settings, = config.records("generation_settings")
    maps = {r.u8(0): r.u16(2) for r in settings.array(0x180, 4)}
    filters = {r.u32(0): r for r in settings.array(0x170, 0x38)}
    planet = config.planet(fields["planet_settings"]).u32(0x2d0)
    return any(allowed_map(maps, fields["race"], planet, v)
               and eligible(v, fields, filters, set()) and v.f32(0x68) > 0
               for cat in group.array(0x28, 24) for v in cat.array(8, 456))


def merge_subregions(config, fields, seed, routes, areas, edge_types, edge_flags):
    """Op 19, +F63C00. Each cell stores a half-open slice into the discovery order."""
    if _crossings(config, fields):
        raise ValueError("Unsupported crossing templates during subregion merge")
    region = config.region(fields)
    chances = {}
    for i in range(16):
        rule = region.inline(0x238 + 68 * i, 68)
        if not rule.u32(0):
            break
        chances[rule.u32(0)] = rule.f32(0x14)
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
        chance = chances.get(key, .5)
        start = len(order)
        stack = [root]
        found = {root}
        order.append(root)
        while stack:
            cell = stack.pop()
            for e in routes.cells[cell]:
                a, b = routes.edges[e].cells
                other = a if b == cell else b
                if flags[e] & 4 or other < 0 or merged[other] is not None or ids[other] != key:
                    continue
                # Both sides of an internal edge consume a draw, even when
                # the neighbour is already queued in the current component.
                if rng.fraction() > chance and not flags[e] & 3:
                    continue
                if flags[e] & 8 and not flags[e] & 2:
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


def route_stamps(config, fields, seed):
    """Op 9, +F35560. With no RouteSettings references, every route is skipped."""
    region = config.region(fields)
    for i in range(9):
        ref = region.inline(0x160 + 24 * i, 24)
        if ref.pointer(0, 1) or ref.u32(16) or ref.u8(8):
            raise ValueError("Unsupported route stamp settings")
    return [], pass_seed(seed, "generate_on_route_stamps")
