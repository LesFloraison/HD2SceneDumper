"""Normal-map route polygons, grid corner ownership and terrain height groups."""
import math

import numpy as np
from numpy import float32 as f32

from generation_footprints import _Rectangle, _road_contact
from generation_passes import pass_seed
from generation_voronoi import Diagram


def route_polygons(routes: Diagram):
    """Return (bounds, polygon) for each route cell. Use unwelded edge XYs."""
    for (x, y), links in zip(routes.sites, routes.cells, strict=True):
        points = {p for edge in links for p in routes.edges[edge].points}
        xs, ys = zip(*points)
        bounds = (min(xs), min(ys), max(xs), max(ys))
        polygon = sorted(points, key=lambda p: math.atan2(p[1] - y, p[0] - x))
        yield bounds, polygon


def _contains(polygon, px, py):
    winding = np.zeros(len(px), np.int32)
    ax, ay = polygon[-1]
    for bx, by in polygon:
        cross = (py - ay) * (bx - ax) - (px - ax) * (by - ay)
        winding += (py >= ay) & (py < by) & (cross > 0)
        winding -= (py >= by) & (py < ay) & (cross < 0)
        ax, ay = bx, by
    return winding != 0


def paint_corners(grid: Diagram, routes: Diagram):
    """Ops 117 and 121. Return route AABBs and the route owning each grid corner."""
    if len(routes.cells) > 65536:
        raise ValueError("Route cell IDs must fit in 16 bits")
    owners = np.zeros(len(grid.vertices), np.uint16)
    x, y = np.asarray(grid.vertices, dtype=f32).T
    boxes = []
    for i, (box, polygon) in enumerate(route_polygons(routes)):
        boxes.append(box)
        left, bottom, right, top = box
        candidates = np.flatnonzero((x >= left) & (x <= right) & (y >= bottom) & (y <= top))
        px, py = x[candidates], y[candidates]
        # The winding test uses strict signed areas. A later hit overwrites
        # the previous ID, and points on the upper outer frame can remain 0.
        owners[candidates[_contains(polygon, px, py)]] = i
    return boxes, owners


def link_locations(grid: Diagram, owners, xy):
    """Op 123. Map each location to the owner of its nearest grid corner."""
    points = np.asarray(grid.vertices, dtype=f32)
    if len(points) != len(owners):
        raise ValueError("Expected one owner per grid vertex")
    result = []
    for point in xy:
        d = points - np.asarray(point, dtype=f32)
        index = np.argmin(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1])
        result.append(int(owners[index]))
    return result


def _queue_index(queue, cost):
    """+FC6C06. On a miss, use the final midpoint of the crossed bounds.

    For two or more entries this is one before the conventional descending
    insertion point (clamped to zero). A sorted heap changes later paths.
    """
    if len(queue) < 2:
        return int(bool(queue) and queue[0][0] > cost)
    lo, hi = 0, len(queue) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if queue[mid][0] == cost:
            return mid
        if queue[mid][0] > cost:
            lo = mid + 1
        else:
            hi = mid - 1
    return max(0, (lo + hi) // 2)


def route_path(routes, start, target, *, allowed=None, flags=None, cost_fn=None):
    """+FC5EF0 for ops 118, 134 and 135. Return edge IDs from target to start.

    The terminal neighbour check precedes both the visited and the allowed
    tests. Only the internal traversal is restricted to the mission circle.
    """
    if start == target:
        return []
    distances, predecessor = {start: f32(0)}, {}
    visited = set()
    queue = [(f32(0), start)]
    while queue:
        distance, i = queue.pop()
        neighbors = []
        for edge in routes.vertex_edges[i]:
            e = routes.edges[edge]
            if e.cells[1] == -1:
                continue
            a, b = e.vertices
            j = b if a == i else a
            if j == target:
                path = [edge]
                while i != start:
                    i, previous = predecessor[i]
                    path.append(previous)
                return path
            neighbors.append((edge, j))
        if i in visited:
            continue
        visited.add(i)
        for edge, j in neighbors:
            if allowed is not None and edge not in allowed:
                continue
            length = (cost_fn(edge, i, j) if cost_fn else
                      f32(math.dist(routes.vertices[i], routes.vertices[j])))
            if flags is not None and not flags[edge] & 8:
                length += length
            if j not in visited and distance + length < distances.get(j, math.inf):
                distances[j] = distance + length
                predecessor[j] = i, edge
                queue.insert(_queue_index(queue, distances[j]), (distances[j], j))
    return []


def _path(routes, start, target):
    """Op 118 uses the internal vertices in reverse order, excluding both endpoints."""
    edges = route_path(routes, start, target)
    if not edges:
        raise ValueError("No route connects the two special-region endpoints")
    path = []
    for edge in edges[:-1]:
        a, b = routes.edges[edge].vertices
        target = b if a == target else a
        path.append(target)
    return path


def _spread(routes, occupied, result, special_id, path, min_length, depth):
    """Paint both banks of long edges on the path, then their neighbours."""
    if not 0 <= depth <= 32:
        raise ValueError("Expected a bounded nonnegative special-region width")
    edges = {e for v in path for e in routes.vertex_edges[v]}
    touched = set()
    # +F66908 passes width - 1 as a signed recursion counter. +F65B4F
    # paints the first bank even when this counter is zero or negative.
    for _ in range(max(1, depth)):
        cells = {i for e in edges if math.dist(*routes.edges[e].points) >= min_length
                 for i in routes.edges[e].cells if i >= 0 and i not in occupied}
        cells -= touched
        if not cells:
            break
        touched.update(cells)
        edges = {e for i in cells for e in routes.cells[i]}
    for cell in touched:
        result[cell] = special_id


class _Stream:
    def __init__(self, state):
        self.state = state
        self.draws = 0

    def draw(self):
        self.state = (self.state * 0x5851f42d4c957f2d + 0x14057b7ef767814f) & 0xffffffffffffffff
        self.draws += 1
        return self.state >> 32

    def fraction(self):
        return f32(self.draw()) * f32(2**-32)


def special_regions(seed, grid: Diagram, routes: Diagram, owners, region, *, xy, clusters,
                    world=2048, mission_fraction=.38):
    """Op 118. Input XYs are generated location positions after the first spread.

    Each cluster is a sequence of location indices in membership order. This
    variant handles planar locations on the normal map with no excluded routes.
    """
    rng = _Stream(pass_seed(seed, "generate_subregion_special"))
    xy = np.asarray(xy, dtype=f32)
    linked = link_locations(grid, owners, xy)
    occupied = set(linked)
    centers = [np.mean(xy[list(indices)], axis=0, dtype=f32) for indices in clusters if len(indices)]
    if not centers:
        raise ValueError("Special regions need at least one cluster")
    hub = np.mean(centers, axis=0, dtype=f32)
    mid = f32(world) * f32(.5)
    sites = np.asarray(routes.sites, dtype=f32) - mid
    indices, kinds = [-1] * len(sites), []
    rules = [region.inline(off, 28) for off in range(0x80, 0x160, 28)]
    for rule in rules:
        radius = f32(mission_fraction) * mid * f32(rule.f32(16))
        if radius <= 0:
            continue
        # +C193A7 (op 159) sets ocean direction to the positive Y axis.
        for i, (x, y) in enumerate(sites):
            if i in occupied or (rule.u8(24) & 1 and y < f32(.1)):
                continue
            if x * x + y * y >= radius * radius:
                indices[i] = len(kinds)
        kinds.append(rule.u8(0))

    def vertex(point):
        cell, = link_locations(grid, owners, [point])
        candidates = (v for e in routes.cells[cell] for v in routes.edges[e].vertices)
        return min(candidates, key=lambda v: math.dist(point, routes.vertices[v]))

    available = []

    def pick():
        if not available:
            available.extend(range(len(centers)))
        k = rng.draw() % len(available)
        selected = available[k]
        available[k] = available[-1]
        available.pop()
        return centers[selected]

    paths = []
    lower, upper = region.u32(0x4c), region.u32(0x50)
    if not 0 <= lower <= upper <= 32 - len(kinds):
        raise ValueError("Invalid special-region path count")
    weight = np.cumsum([rule.f32(4) for rule in rules], dtype=f32)
    for _ in range(lower + (rng.draw() % (upper - lower) if upper > lower else 0)):
        rule = rules[int(np.searchsorted(weight, rng.fraction() * weight[-1]))]
        direction = (pick() + pick()) * f32(.5) + (rng.fraction(), rng.fraction()) - hub
        length = np.sqrt(direction[0] ** 2 + direction[1] ** 2)
        if length < f32(.0001):
            raise ValueError("Degenerate special-region path")
        point = hub + direction / length * f32(512)
        path = _path(routes, vertex(point), vertex(hub))
        _spread(routes, occupied, indices, len(kinds), path, rule.f32(8), rule.u32(20))
        kinds.append(rule.u8(0))
        paths.append(path)
    return dict(indices=indices, kinds=kinds, linked=linked, paths=paths,
                types=[0 if i == -1 else kinds[i] for i in indices],
                draws=rng.draws, end_state=rng.state)


# Canonical permutation of the 256 lattice indices in Ken Perlin's Improved
# Noise reference (https://cs.nyu.edu/~perlin/noise/). The seed shuffles it.
_LATTICE = (
    151,160,137,91,90,15,131,13,201,95,96,53,194,233,7,225,
    140,36,103,30,69,142,8,99,37,240,21,10,23,190,6,148,
    247,120,234,75,0,26,197,62,94,252,219,203,117,35,11,32,
    57,177,33,88,237,149,56,87,174,20,125,136,171,168,68,175,
    74,165,71,134,139,48,27,166,77,146,158,231,83,111,229,122,
    60,211,133,230,220,105,92,41,55,46,245,40,244,102,143,54,
    65,25,63,161,1,216,80,73,209,76,132,187,208,89,18,169,
    200,196,135,130,116,188,159,86,164,100,109,198,173,186,3,64,
    52,217,226,250,124,123,5,202,38,147,118,126,255,82,85,212,
    207,206,59,227,47,16,58,17,182,189,28,42,223,183,170,213,
    119,248,152,2,44,154,163,70,221,153,101,155,167,43,172,9,
    129,22,39,253,19,98,108,110,79,113,224,232,178,185,112,104,
    218,246,97,228,251,34,242,193,238,210,144,12,191,179,162,241,
    81,51,145,235,249,14,239,107,49,192,214,31,181,199,106,157,
    184,84,204,176,115,121,50,45,127,4,150,254,138,236,205,93,
    222,114,67,29,24,72,243,141,128,195,78,66,215,61,156,180,
)


def _permutation(seed):
    rng = _Stream(seed & 0xffffffff)
    p = list(_LATTICE)
    for i in range(255, 0, -1):
        j = rng.draw() % i
        p[i], p[j] = p[j], p[i]
    return np.asarray(p, dtype=np.int32)


def _simplex(p, xy, frequency):
    """One octave of two-dimensional simplex noise, evaluated in single precision."""
    x, y = np.asarray(xy, dtype=f32).T * f32(frequency)
    skew = (x + y) * f32(.3660253882408142)
    i, j = np.floor(x + skew).astype(np.int32), np.floor(y + skew).astype(np.int32)
    g = f32(.21132487058639526)
    unskew = (i + j).astype(f32) * g
    x -= i.astype(f32) - unskew
    y -= j.astype(f32) - unskew
    right = x > y

    def contribution(ix, iy, dx, dy):
        # The gradient uses the low six bits. Only four hashes use X first.
        h = p[(ix + p[iy & 255]) & 255] & 63
        u = np.where(h < 4, dx, dy)
        v = np.where(h < 4, dy, dx)
        dot = np.where(h & 1, -u, u) + np.where(h & 2, -v - v, v + v)
        t = np.maximum(f32(0), f32(.5) - dx * dx - dy * dy)
        t *= t
        return dot * (t * t)

    a = contribution(i, j, x, y)
    b = contribution(i + right, j + ~right, x - right + g, y - ~right + g)
    c = contribution(i + 1, j + 1, x - f32(1) + (g + g), y - f32(1) + (g + g))
    return (a + b + c) * f32(45.23065185546875)


def region_noise(seed, xy, frequency):
    """Op 116 scalar field used for assigning height groups and sampling later passes."""
    p = _permutation(seed + 0xef5)
    values = _simplex(p, xy, f32(float(f32(frequency)) * .001))
    return (values + f32(1)) * f32(.5)


def basic_heights(seed, grid: Diagram, routes: Diagram, region, *, special_types=None):
    """Return grid noise and initial route height groups. No geometry is sampled from a run.

    special_types contains the per-cell op 118 rule type, or zero for ordinary
    cells. It can be omitted when no rule in the region forces lower terrain.
    """
    if region.u8(0x684) & 1:
        raise ValueError("This region disables normal-map height groups")
    force_low = {}
    for off in range(0x80, 0x160, 28):
        if kind := region.u8(off):
            force_low[kind] = bool(region.u8(off + 24) & 2)
    if special_types is None:
        if any(force_low.values()):
            raise ValueError("Special cells required for forced height groups")
        special_types = [0] * len(routes.cells)
    rng = _Stream(pass_seed(seed, "generate_subregion_height_group_basic"))
    frequency, threshold = region.f32(0x1c), f32(region.f32(0x20))
    weights = np.array([region.f32(off) for off in (24, 20, 16, 12)], dtype=f32)
    cumulative = np.cumsum(weights)
    groups = []
    values = region_noise(seed, routes.sites, frequency)
    for kind, value in zip(special_types, values, strict=True):
        if force_low.get(kind):
            groups.append(1)
            continue
        if rng.fraction() < threshold:
            value = rng.fraction()
        ticket = min(f32(1), max(f32(0), value)) * cumulative[-1]
        groups.append(next((i for i, c in enumerate(cumulative, 1) if c > ticket), -1))
    return dict(noise=region_noise(seed, grid.vertices, frequency), groups=groups, values=values,
                draws=rng.draws, end_state=rng.state)


def distance_groups(region, sites, groups, spacing):
    """Op 119. Measure from the original set of low cells before reclassification."""
    if not (region.f32(0xc) or region.f32(0x10)):
        return list(groups)
    xy = np.asarray(sites, f32)
    result = np.array(groups, np.int32)
    if xy.shape != (len(result), 2) or not np.isfinite(xy).all():
        raise ValueError("Expected one XY site per height group")
    source = result == (1 if 1 in groups else 2)
    if not source.any():
        return list(groups)
    delta = xy[:, None] - xy[source]
    distance = np.sqrt((delta * delta).sum(axis=2).min(axis=1))
    # The minimum route-site separation is the inner radius of the ramp.
    distance = np.maximum(distance - f32(spacing), f32(0))
    maximum = min(f32(region.f32(0x3c)), distance.max())
    eps = np.finfo(f32).eps
    if maximum > eps:
        upper = np.cumsum([region.f32(i) for i in (20, 16, 12)], dtype=f32)
        ticket = np.minimum(distance / maximum, f32(1)) * upper[-1]
        positive = distance > eps
        result[positive] = 2 + np.searchsorted(upper, ticket[positive], side="left")
    return result.tolist()


def select_regions(seed, region, heights, special_types):
    """Ops 120 and 17. Resolve weighted rules in the adjusted height groups."""
    special = {region.u8(off): region.u32(off + 12) for off in range(0x80, 0x160, 28)}
    rules = {}
    for i in range(16):
        rule = region.inline(0x238 + 68 * i, 68)
        if not rule.u32(0):
            break
        if rule.f32(12) > 0 and rule.u32(36):
            raise ValueError("Neighbour exclusions require additional rule resolution")
        rules[rule.u32(0)] = rule
    rng = _Stream(pass_seed(seed, "select_subregion_cells_from_height_group"))
    ids, cells = [], []
    for kind, group, value in zip(special_types, heights["groups"], heights["values"], strict=True):
        if kind:
            key = special[kind]
        else:
            if rng.fraction() < region.f32(0x20):
                value = rng.fraction()
            eligible = [(key, rule.f32(12)) for key, rule in rules.items() if rule.f32(12) > 0 and
                        rule.u32(16) in (group, 0xffffffff)]
            ticket = value * sum((f32(w) for _, w in eligible), f32(0))
            for key, w in eligible:
                if ticket <= f32(w):
                    break
                ticket -= f32(w)
            else:
                raise ValueError(f"No subregion rule selected for height group {group}")
        ids.append(key)
        cells.append(rules[key].u32(4))
    return dict(ids=ids, cells=cells, draws=rng.draws, end_state=rng.state)


def _segment_distance(point, a, b):
    delta = b - a
    length2 = (delta * delta).sum(axis=-1)
    # Op 164 retains collapsed city edges in the original edge array.
    t = np.divide(((point - a) * delta).sum(axis=-1), length2,
                  out=np.zeros_like(length2), where=length2 != 0)
    nearest = a + np.clip(t, f32(0), f32(1))[..., None] * delta
    return np.linalg.norm(nearest - point, axis=-1)


def _stamp_overlaps(stamp, loc, a, b, radius):
    """+FCC180 tests a wide route segment against each transformed stamp component."""
    from generation_math import HALF_PI, _center, box_corners

    hit = np.zeros(len(a), bool)
    for circle in stamp.array(0, 20):
        center = _center(circle, loc.x, loc.y, f32(loc.angle) - HALF_PI)
        hit |= _segment_distance(center, a, b) < radius + f32(circle.f32(8))
    for rect in stamp.array(16, 28):
        # +FCC340 invokes the same clipped capsule contact as op 43. An
        # overlap on all separating axes need not produce a contact point.
        corners = box_corners(rect, yaw=0)
        if any(p == q for p, q in zip(corners, corners[1:] + corners[:1])):
            raise ValueError("Degenerate stamp rectangle")
        box = _Rectangle(corners, f32(loc.x), f32(loc.y), f32(loc.angle))
        vertices = np.asarray(box.vertices)
        near = ((np.maximum(a, b) >= vertices.min(axis=0) - radius) &
                (np.minimum(a, b) <= vertices.max(axis=0) + radius)).all(axis=1)
        for i in np.flatnonzero(near & ~hit):
            hit[i] = _road_contact(box, *a[i], *b[i], radius) is not None
    return hit


def attach_locations(seed, cfg, region, routes, heights, special, selected, locations,
                     *, iteration=1, previous=None, margin=10):
    """Op 124, route attachment on a normal map with no zone overrides.

    Follow overlapping edges depth first. Previously attached cells remain
    marked between locations, including those discovered through a neighbour.
    """
    from generation_clusters import variant

    if iteration not in (1, 2) or (iteration == 2) != (previous is not None):
        raise ValueError("Second attachment requires the previous results")
    rng = _Stream(pass_seed(seed, f"attach_locations_to_route_cells_{iteration}"))
    if previous:
        selected = heights = previous
    ids, cells, groups = map(list, (selected["ids"], selected["cells"], heights["groups"]))
    rules = {}
    for i in range(16):
        rule = region.inline(0x238 + 68 * i, 68)
        if not rule.u32(0):
            break
        rules[rule.u32(0)] = rule
    zones = cfg.records("zone_data")
    allowed = {k: [zones[r.u32(4)-1].u8(0x210+i) for i in range(4)]
               for k, r in rules.items() if r.u32(4)}
    a, b = np.asarray([e.points for e in routes.edges], f32).transpose(1, 0, 2)
    hit = {j: _stamp_overlaps(cfg.stamps[t.stamp_id], t, a, b, f32(margin))
           for j, t in enumerate(locations) if t.variant != 255}
    linked = special["linked"]
    owner = dict(previous["owners"]) if previous else {}
    owner.update({cell: j for j, cell in enumerate(linked)
                  if j in hit and not (previous and locations[j].flags & 0x80)})
    touched, visited = set(), set()
    flags = list(previous["flags"]) if previous else [0] * len(routes.edges)
    satellites = ({r.u32(0): r.array(8, 0x1e8) for r in cfg.records("satellite_groups")}
                  if previous else {})

    def adjacent(i):
        for edge in routes.cells[i]:
            u, v = routes.edges[edge].cells
            yield edge, v if i == u else u

    for j, (loc, root) in enumerate(zip(locations, linked, strict=True)):
        if j not in hit:
            continue
        v = satellites[loc.group][loc.variant] if loc.kind == 0 else variant(cfg, loc)
        if v.u32(0x138) and v.u8(0x160) & 0x40:
            continue
        if any(row.u32(0) and row.u8(12) & 1 and row.u8(13) in (0, loc.subregion)
               for row in v.array(0x1a8, 16)):
            continue
        choices = [k for k, r in rules.items() if r.u8(33) & 2 and
                   (k not in allowed or loc.subregion in allowed[k])]
        if not choices:
            raise ValueError("No compatible route cell type")
        chosen = choices[min(int(rng.fraction() * len(choices)), len(choices) - 1)]
        if j in visited:
            continue
        key = ids[root]
        if rules[key].u8(32) or (key in allowed and loc.subregion not in allowed[key]):
            ids[root] = chosen
            groups[root] = rules[chosen].u32(16)
        cells[root] = rules[ids[root]].u32(4)
        todo, connected = [root], {j}
        touched.add(root)

        def assign(i):
            touched.add(i)
            ids[i], groups[i], cells[i] = ids[root], groups[root], cells[root]

        def enqueue(i):
            connected.add(owner[i])
            if owner[i] not in visited:
                todo.append(i)
                visited.add(owner[i])

        while todo:
            i = todo.pop()
            if i not in owner:
                # An edge target can move during the second spread while
                # retaining its link bit and its previous route association.
                continue
            for edge, k in adjacent(i):
                if k < 0 or k in touched:
                    continue
                if not (flags[edge] & 2 or hit[owner[i]][edge] or (k in owner and hit[owner[k]][edge])):
                    continue
                if k in owner:
                    enqueue(k)
                else:
                    for e, u in adjacent(k):
                        if u in owner and hit[owner[u]][e]:
                            enqueue(u)
                            if u not in touched:
                                assign(u)
                assign(k)
                if k not in todo:
                    owner[k] = owner[root]
                    todo.append(k)
            visited.add(j)
        for i in touched:
            for edge, k in adjacent(i):
                if not flags[edge] & 2 and any(hit[loc_index][edge] for loc_index in connected):
                    flags[edge] |= 2 if k < 0 or ids[i] == ids[k] else 1
    return dict(ids=ids, cells=cells, groups=groups, flags=flags, owners=owner,
                draws=rng.draws, end_state=rng.state)
