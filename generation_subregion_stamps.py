"""Op 43. Place weighted stamp groups within merged subregions."""
from dataclasses import dataclass
import math

import numpy as np

from generation_footprints import _Rectangle, _box_contact, _project, _rect_contact, _road_contact
from generation_locations import Random, rotation
from generation_math import F, HALF_PI, PI, box_corners, cos_approx, sin_approx, stamp_radius
from generation_math import direction_approx as _direction
from generation_stamps import Stamp, bounds, unconnected_stamps
from generation_voronoi_segments import expanded_bounds


@dataclass
class _Body:
    circles: tuple
    boxes: tuple
    box: tuple
    layer: int


class _Shape:
    def __init__(self, sid, stamp):
        self.sid = sid
        self.stamp = stamp
        self.radius = stamp_radius(stamp)
        self.circles = [tuple(F(t.f32(i)) for i in (0, 4, 8)) for t in stamp.array(0, 20)]
        self.boxes = [box_corners(t, yaw=0) for t in stamp.array(16, 28)]

    def body(self, x, y, yaw, layer):
        a = F(yaw) - HALF_PI
        c, s = cos_approx(a), sin_approx(a)
        circles = tuple((u*c - v*s + x, u*s + v*c + y, r) for u, v, r in self.circles)
        boxes = tuple(_Rectangle(corners, x, y, yaw) for corners in self.boxes)
        if boxes:
            box = bounds(self.stamp, x, y, yaw)
        elif len(circles) == 1:
            u, v, r = circles[0]
            box = (u-r, v-r, u+r, v+r)
        else:
            box = (min(u-r for u, v, r in circles), min(v-r for u, v, r in circles),
                   max(u+r for u, v, r in circles), max(v+r for u, v, r in circles))
        return _Body(circles, boxes, box, layer)


def _contact(body, other):
    depth, nx, ny = F(0), F(0), F(0)
    for a, b, r in body.circles:
        for u, v, s in other.circles:
            dx, dy = u-a, v-b
            d2, limit = dx*dx + dy*dy, r+s
            if d2 < limit*limit:
                d = np.sqrt(d2)
                if limit-d > depth:
                    inv = F(1)/d if d else F(0)
                    depth, nx, ny = limit-d, dx*inv, dy*inv if d else F(1)
        for rect in other.boxes:
            delta, i, j = _rect_contact((a, b, r), rect)
            if delta > depth:
                depth, nx, ny = delta, i, j
    for rect in body.boxes:
        for circle in other.circles:
            delta, i, j = _rect_contact(circle, rect)
            if delta > depth:
                depth, nx, ny = delta, -i, -j
        for box in other.boxes:
            delta, i, j = _box_contact(rect, box)
            if delta > depth:
                depth, nx, ny = delta, i, j
    return depth, nx, ny


def _overlaps(group):
    """+F30A20. Per-layer overrides supersede the default for the same layer."""
    layer = group.u8(48)
    if not layer:
        return {}
    intervals = {layer: (F(group.f32(44)), F(group.f32(40)))}
    for rule in group.array(56, 12):
        intervals[rule.u8(0)] = F(rule.f32(8)), F(rule.f32(4))
    return intervals


def _collision(body, others, tolerance):
    a, b, c, d = body.box
    for other in others:
        l, m, n, o = other.box
        if l > c or m > d or n < a or o < b:
            continue
        low, high = tolerance.get(other.layer, (F(0), F(0)))
        depth, nx, ny = _contact(body, other)
        if depth > F(1.1920929e-7) and not low <= depth <= high:
            # An overlap below the lower bound is pushed clear of the
            # surface. Above the upper bound aim for the interval midpoint.
            delta = F(float(depth) - float(low+high)*.5) if depth > high else depth+F(.01)
            return nx*delta, ny*delta
    return None


class _Paths:
    def __init__(self, paths, routes, flags, widths, registered_widths=None):
        self.bins = {}
        self.segments = []
        self.widths = widths
        self.flags = flags
        if registered_widths is None:
            registered_widths = widths
        self.convoy = [(F(x), F(y), F(u-x), F(v-y)) for i, edge in enumerate(routes.edges)
                       if flags[i] & 16 for (x, y), (u, v) in [edge.points]]
        for index in sorted(paths):
            path = paths[index]
            radius = F(widths[index])*F(.5)
            registered = F(registered_widths[index])*F(.5)
            for (x, y), (u, v) in zip(path, path[1:]):
                left, right = min(x, u)-radius, max(x, u)+radius
                bottom, top = min(y, v)-radius, max(y, v)+radius
                key = len(self.segments)
                self.segments.append((left, bottom, right, top, F(x), F(y), F(u), F(v), radius))
                # Op 15 (+F384DC, +FCADC0) registers the original widths in
                # a spatial grid. Op 135 can widen a convoy road afterwards.
                # Op 43 queries the old bins but tests the live segment width.
                for i in range(int(min(x, u)-registered)//32, int(max(x, u)+registered)//32+1):
                    for j in range(int(min(y, v)-registered)//32, int(max(y, v)+registered)//32+1):
                        self.bins.setdefault((i, j), []).append(key)

    def collision(self, body, *, fixed=False):
        a, b, c, d = body.box
        ids = set()
        for i in range(int(a)//32, int(c)//32+1):
            for j in range(int(b)//32, int(d)//32+1):
                ids.update(self.bins.get((i, j), ()))
        for k in sorted(ids):
            l, m, n, o, x, y, ex, ey, width = self.segments[k]
            if l > c or m > d or n < a or o < b:
                continue
            # +F30DB6 permits shallow road overlaps on a fixed-grid
            # zone. Width here is the capsule radius, half the road width.
            threshold = width*F(1.1) if fixed else F(0)
            for u, v, r in body.circles:
                i, j = _project(u, v, x, y, ex, ey)
                length2 = i*i+j*j
                radius = r + width
                if length2 < radius*radius:
                    length = np.sqrt(length2)
                    if not length:
                        if radius >= threshold:
                            return F(0), radius
                        continue
                    f = F(1)/length
                    delta = radius-length
                    # sqrtf can round up to the radius after the squared
                    # comparison succeeded. +F30DD8 ignores zero depth.
                    if delta > 0 and delta >= threshold:
                        return i*f*delta, j*f*delta
            for rect in body.boxes:
                move = _road_contact(rect, x, y, ex, ey, width)
                if move is not None and (not fixed or np.hypot(*move) >= threshold):
                    return move
        return None

    def cuts_convoy(self, x, y, radius):
        # +F31270 tests the two roots of a line-circle intersection. An
        # entire edge inside the circle is not an intersection here.
        for u, v, dx, dy in self.convoy:
            i, j = u-x, v-y
            if abs(i) > radius+abs(dx) or abs(j) > radius+abs(dy):
                continue
            a, b, c = dx*dx+dy*dy, F(2)*(dx*i+dy*j), i*i+j*j-radius*radius
            d = b*b-F(4)*a*c
            if d >= 0 and a > 0:
                r, inv = np.sqrt(d), F(1)/(a+a)
                if 0 <= (r-b)*inv <= 1 or 0 <= (-b-r)*inv <= 1:
                    return True
        return False


class _Cell:
    def __init__(self, index, routes, box, paths, corners, map_type=0):
        self.map_type = map_type
        self.index = index
        self.routes = routes
        self.paths = paths
        self.corners = corners
        self.x, self.y = map(F, routes.sites[index])
        self.box = tuple(map(F, box))
        self.edges = []
        for i in routes.cells[index]:
            (a, b), (c, d) = routes.edges[i].points
            mx, my = (a+c)*.5, (b+d)*.5
            self.edges.append((a, b, c-a, d-b, max((c-a)**2+(d-b)**2, 1e-20),
                               4*((self.x-mx)**2+(self.y-my)**2), paths.get(i, ())))

    def contains(self, x, y):
        # +F30550. Select the closest original edge, then test its curved chain.
        l, b, r, t = self.box
        if not (l < x < r and b < y < t):
            return False
        nearest = math.inf
        for u, v, dx, dy, norm, dmax, points in self.edges:
            a, b = x-u, y-v
            q = min(1., max(0., (a*dx+b*dy)/norm))
            d2 = (a-dx*q)**2+(b-dy*q)**2
            if d2 < nearest:
                nearest, limit, chain = d2, dmax, points
        if nearest > limit:
            return False
        if not chain:
            return True
        a, b = min(chain, key=lambda p: (x-p[0])**2+(y-p[1])**2)
        return (x-self.x)**2+(y-self.y)**2 <= (a-self.x)**2+(b-self.y)**2


class _CornerField:
    """Regular-grid elevations and the op44 steepest descending neighbours."""

    def __init__(self, grid, heights, world):
        self.world = F(world)
        self.vertices = np.asarray(grid.vertices, F)
        self.heights = np.asarray(heights, F)/F(512)
        n = len(grid.vertices)
        if self.heights.shape != (n,) or not np.all(np.isfinite(self.heights)):
            raise ValueError("Expected one finite height per regular-grid corner")
        self.downhill = np.full(n, -1, np.int32)
        self.bins = {}
        for i, edges in enumerate(grid.vertex_edges):
            x, y = self.vertices[i]
            key = int(x/self.world*F(95)), int(y/self.world*F(95))
            self.bins.setdefault(key, []).append(i)
            best = F(0)
            for eid in edges:
                a, b = grid.edges[eid].vertices
                j = b if i == a else a
                dx, dy = self.vertices[j]-self.vertices[i]
                if not dx and not dy:
                    continue
                slope = (self.heights[j]-self.heights[i])/np.sqrt(dx*dx+dy*dy)
                if slope < best:
                    best, self.downhill[i] = slope, j

    def _query(self, x1, y1, x2, y2):
        for i in range(int(x1/self.world*F(95)), int(x2/self.world*F(95))+1):
            for j in range(int(y1/self.world*F(95)), int(y2/self.world*F(95))+1):
                yield from self.bins.get((i, j), ())

    def _nearest(self, x, y):
        # +FC7900 starts at 94, although the insertion scale is 95. Stop
        # after the first nonempty square even if another corner is closer.
        a, b = int(x/self.world*F(94)), int(y/self.world*F(94))
        for width in range(1, 10):
            chosen, best = None, math.inf
            for i in range(a-width, a+width+1):
                for j in range(b-width, b+width+1):
                    for k in self.bins.get((i, j), ()):
                        u, v = self.vertices[k]
                        d2 = (u-x)**2+(v-y)**2
                        if d2 < best:
                            chosen, best = k, d2
            if chosen is not None:
                return chosen
        raise ValueError("No grid corner near stamp")

    def _footprint(self, shape, x, y):
        # +FC8150 always samples the unrotated template, preserving duplicate
        # hits when multiple primitives of a stamp touch the same corner.
        for u, v, r in shape.circles:
            u, v, r = u+x, v+y, r*F(1.01)
            for i in self._query(u-r, v-r, u+r, v+r):
                a, b = self.vertices[i]
                if (a-u)**2+(b-v)**2 < r*r:
                    yield i
        for box in shape.stamp.array(16, 28):
            corners = box_corners(box, x, y)
            xs, ys = zip(*corners)
            for i in self._query(min(xs), min(ys), max(xs), max(ys)):
                a, b = self.vertices[i]
                if all((a-u)*(d-v) >= (b-v)*(c-u)
                       for (u, v), (c, d) in zip(corners, corners[1:]+corners[:1])):
                    yield i

    def offset(self, shape, x, y):
        indices = list(self._footprint(shape, x, y)) or [self._nearest(x, y)]
        values = [self.heights[i] for i in indices[:256] if self.downhill[i] > 0]
        return float(sum(values, F(0))/F(len(values))) if values else 0.


def _points(cell, group, rng):
    step, jitter = F(group.f32(16)), F(group.f32(24))
    chance = group.f32(28)
    if not step > 0 or not chance > 0:
        raise ValueError("Invalid group spacing or probability")
    l, b, r, t = cell.box
    # +F33612 only adds a trailing row and column on an ordinary map.
    extra = int(cell.map_type not in (1, 2))
    sx = max(1, int((r-l)/step)+extra)
    sy = max(1, int((t-b)/step)+extra)
    ox = cell.x - F(sx//2)*step
    oy = cell.y - F(sy//2)*step
    half = jitter*F(.5)
    ax, ay = F(1-sx%2)*step*F(.5), F(1-sy%2)*step*F(.5)
    n = 0
    while True:
        while rng.fraction() > chance:
            n += 1
        # +F33653 uses the width as divisor, placing the quotient on X.
        i, j = divmod(n, sx)
        dx, dy = F(rng.fraction())*jitter-half, F(rng.fraction())*jitter-half
        if n >= sx*sy:
            break
        yield (ox+F(i)*step+ax)+dx, (oy+F(j)*step+ay)+dy
        n += 1


def _choose(choices, rng):
    ticket = F(rng.fraction())*sum((w for _, w in choices), F(0))
    for shape, weight in choices:
        ticket -= weight
        if ticket <= 0:
            return shape
    return None


def _boundary_samples(members, cells, widths):
    # Merged regions keep the endpoints of the original active routes.
    # Displaced intermediate samples do not participate in this filter.
    routes, paths = cells[0].routes, cells[0].paths
    active = {i for k in members for i in routes.cells[k] if i in paths}
    return np.asarray([(x, y, F(widths[i])**2) for i in sorted(active)
                       for x, y in routes.edges[i].points], F).reshape(-1, 3)


def _in_boundary_band(x, y, boundary, low, high):
    # +F33B53 applies the width correction to the squared distance.
    if not len(boundary):
        return False
    d2 = (boundary[:, 0]-x)**2 + (boundary[:, 1]-y)**2 - boundary[:, 2]
    return low*low <= max(F(0), d2.min()) <= high*high


def _frontage(cell, labels, x, y, step, include_far):
    """Classify a fixed plot by adjacent axis-aligned zone boundaries (+F31BD0)."""
    routes = cell.routes
    zone = labels[cell.index]
    edges, corners = [], []
    for eid in routes.cells[cell.index]:
        e = routes.edges[eid]
        a, b = (routes.vertices[k] for k in e.vertices)
        if a[0] != b[0] and a[1] != b[1]:
            continue
        corners.extend(e.vertices)
        u, v = (a[0]+b[0])*.5, (a[1]+b[1])*.5
        if not include_far and (x-u)**2+(y-v)**2 > step*step:
            continue
        if any(k >= 0 and labels[k] != zone for k in e.cells):
            edges.append((u, v))
    if edges:
        # A side, an exterior corner, or a plot enclosed on three sides.
        u = next((a for a, _ in edges if abs(a-cell.x) > 1), x)
        v = next((b for _, b in edges if abs(b-cell.y) > 1), y)
        return (1 if len(edges) == 1 else 3 if len(edges) == 2 else 4), u-x, v-y
    for k in corners:
        u, v = routes.vertices[k]
        if (x-u)**2+(y-v)**2 > step*step:
            continue
        for eid in routes.vertex_edges[k]:
            e = routes.edges[eid]
            a, b = (routes.vertices[v] for v in e.vertices)
            if (a[0] == b[0] or a[1] == b[1]) and -1 not in e.cells and any(
                    labels[j] != zone for j in e.cells):
                return 2, u-x, v-y
    return None


def _facing(kind, x, y):
    """Op 43 rotation 12. A diagonal uses a different facing for each corner type."""
    if kind == 1:
        if abs(x) > 10:
            return F(0) if x < 0 else -PI
        if abs(y) > 10:
            return HALF_PI if y < 0 else -HALF_PI
    elif abs(x) > 10 and abs(y) > 10:
        # Index quadrants in clockwise order starting at the lower left.
        quadrant = (0 if y < 0 else 1) if x < 0 else (3 if y < 0 else 2)
        return ((F(0), -HALF_PI, -PI, HALF_PI) if kind == 2 else
                (HALF_PI, F(0), -HALF_PI, -PI))[quadrant]
    return None


def _grid_group(cell, group, choices, rng, center, mission, occupied, nearby, obstacles, boundary, labels, fixed):
    layer = group.u8(48)
    tolerance = _overlaps(group)
    lo, hi = center*F(.04), center*F(1.96)
    high, low = F(group.f32(76)), F(group.f32(80))
    mask = group.u8(36) & 0x3c
    for x, y in _points(cell, group, rng):
        facing = None
        if mask:
            edge = _frontage(cell, labels, x, y, F(group.f32(16)), bool(mask & 32))
            if edge is None or not mask & (2 << edge[0]):
                continue
            facing = _facing(*edge)
        shape = _choose(choices, rng)
        if shape is None or min(x-lo, hi-x, y-lo, hi-y) < shape.radius:
            continue
        if high > 0 and not _in_boundary_band(x, y, boundary, low, high):
            continue
        start = x, y
        mode = shape.stamp.u8(0x60)
        if mode == 7:
            initial = F(rng.fraction())*PI*F(2)
        for attempt in range(1, 17 if mode == 7 else 5):
            if mode == 7:
                # +F33F54 tests two complete turns from a single draw.
                angle = F(float(initial)+float(F(attempt)*PI)*.25)
            elif mode == 10:
                # The ocean direction from op 159 (+Y) consumes no draw.
                angle = HALF_PI
            elif mode == 12 and facing is not None:
                angle = facing
            else:
                angle = rotation(shape.stamp, rng)
            body = shape.body(x, y, angle, layer)
            move = (_collision(body, occupied, tolerance) or obstacles.collision(body, fixed=fixed and mode != 7)
                    or _collision(body, nearby, tolerance))
            if move is not None:
                if (attempt == 8 if mode == 7 else group.u8(0x58) & 1):
                    x, y = x-move[0], y-move[1]
                continue
            if not cell.contains(x, y) or np.sqrt((x-center)**2+(y-center)**2)-mission > group.f32(84):
                if mode == 7:
                    break
                continue
            if obstacles.cuts_convoy(x, y, shape.radius):
                continue
            nearby.append(body)
            offset = cell.corners.offset(shape, *start)
            yield Stamp(shape.sid, float(x), float(y), float(angle), tuple(map(float, body.box)), offset)
            break


def _shuffle(seed, n):
    rng = Random(seed, "place_all_subregion_stamps")
    order = list(range(n))
    for i in range(n-1, 0, -1):
        j = rng.index(i+1)
        order[i], order[j] = order[j], order[i]
    return rng.state, order


def _turn(dx, dy, angle):
    c, s = cos_approx(angle), sin_approx(angle)
    return dx*c-dy*s, dx*s+dy*c


def _edge_points(cell, merge):
    routes, paths = cell.routes, cell.paths
    membership = merge["merged"]
    for eid in routes.cells[cell.index]:
        if eid not in paths:
            continue
        edge = routes.edges[eid]
        for vertex, other in (edge.vertices, reversed(edge.vertices)):
            for adjacent in routes.vertex_edges[vertex]:
                if adjacent == eid or adjacent not in paths:
                    continue
                e = routes.edges[adjacent]
                if not any(k >= 0 and membership[k] == membership[cell.index] for k in e.cells):
                    continue
                alt = next((k for k in e.vertices if k not in (vertex, other)), None)
                if alt is not None:
                    break
            else:
                continue
            x, y = map(F, routes.vertices[alt])
            u, v = map(F, routes.vertices[other])
            dx, dy = u-x, v-y
            side = (cell.y-y)*dx > (cell.x-x)*dy
            length = np.sqrt(dx*dx+dy*dy)
            dx, dy = dx/length, dy/length
            tangent = _direction(dx, dy)
            x, y = map(F, routes.vertices[vertex])
            for j in range(-2, 3):
                delta = F(j)*F(.15)*PI
                normal = HALF_PI+delta if side else -HALF_PI-delta
                yaw = tangent+normal if side else tangent-(HALF_PI-delta)
                yield eid, x, y, *_turn(dx, dy, normal), yaw
        (x, y), (u, v) = edge.points
        side = (cell.y-y)*(u-x) > (cell.x-x)*(v-y)
        normal = HALF_PI if side else -HALF_PI
        path = paths[eid]
        for (x, y), (u, v) in zip(path, path[1:]):
            x, y, u, v = map(F, (x, y, u, v))
            dx, dy = u-x, v-y
            length = np.sqrt(dx*dx+dy*dy)
            if length < F(.0001):
                continue
            dx, dy = dx/length, dy/length
            yield eid, (x+u)*F(.5), (y+v)*F(.5), *_turn(dx, dy, normal), _direction(dx, dy)+normal


def _edge_group(cell, group, choices, rng, center, mission, inner, outer, merge, occupied, nearby, obstacles):
    chance = group.f32(28)
    layer = group.u8(48)
    tolerance = _overlaps(group)
    if not choices:
        return
    # +F3291B skips priority edges before both the density and choice
    # draws. The exclusion applies to the whole chain, including its ends.
    for eid, u, v, dx, dy, yaw in _edge_points(cell, merge):
        if obstacles.flags[eid] & 8 and not group.u16(36) & 0x200:
            continue
        if chance < 1 and rng.fraction() > chance:
            continue
        distance = F(obstacles.widths[eid])*F(.55)+F(group.f32(72))
        x, y = u+dx*distance, v+dy*distance
        # +F316E9 tests each candidate independently. Only clear variants
        # contribute to the weighted draw. A fully blocked group consumes none.
        available = []
        for option, weight in choices:
            body = option.body(x, y, yaw, layer)
            if (weight > 0 and not _collision(body, occupied, tolerance)
                    and not obstacles.collision(body) and not _collision(body, nearby, tolerance)):
                available.append(((option, body), weight))
        if not available:
            continue
        shape, body = _choose(available, rng) or available[0][0]
        d2 = (x-center)**2+(y-center)**2
        if (not cell.contains(x, y) or d2 >= outer*outer or
                (d2 >= inner*inner and not group.u8(36) & 1) or
                np.sqrt(d2)-mission > group.f32(84) or obstacles.cuts_convoy(x, y, shape.radius)):
            continue
        nearby.append(body)
        yield Stamp(shape.sid, float(x), float(y), float(yaw), tuple(map(float, body.box)), obstacles.widths[eid])


def _root(root, state, permutation, zones, areas, merge, cells, shapes, params, occupied, obstacles):
    rng = Random(0, "place_all_subregion_stamps")
    rng.state = (state+root) & ((1<<64)-1)
    begin, end = merge["merged"][root]
    zone = zones[areas["cells"][root]-1]
    if zone.u8(0x170) & 2:
        return
    groups = zone.array(0x10, 0x70)
    center = F(params["world"]*.5)
    outer = center*F(params["fraction"])
    mission = center*F(params.get("boundary_fraction", params["mission_fraction"]))
    inner = mission + F(params["margin"])
    nearby = []
    blocked = set()
    boundary = None
    for ordinal, group in enumerate(groups):
        if group.f32(76) > 0 and boundary is None:
            boundary = _boundary_samples(merge["order"][begin:end], cells, obstacles.widths)
        candidates = group.array(0, 104)
        choices = [(shapes[t.u64(8)], F(t.f32(84))) for t in candidates]
        if any(t.u8(80) or (t.u16(96) >> 2) & 255 != 255 for t in candidates):
            raise ValueError("Unsupported terrain-dependent stamp weights")
        for slot in range(begin, end):
            if permutation[(slot+ordinal*len(cells)//len(groups)) % len(cells)] >= group.u32(32):
                continue
            cell = cells[merge["order"][slot]]
            if group.u8(36) & 64 and cell.index in blocked:
                continue
            distance2 = (cell.x-center)**2+(cell.y-center)**2
            if distance2 >= outer*outer or (distance2 >= inner*inner and not group.u8(36) & 1):
                continue
            if group.u8(36) & 2:
                yield from _edge_group(cell, group, choices, rng, center, mission, inner, outer, merge,
                                       occupied, nearby, obstacles)
            else:
                for placement in _grid_group(cell, group, choices, rng, center, mission,
                                             occupied, nearby, obstacles, boundary, areas["cells"],
                                             bool(zone.u8(0x170) & 1)):
                    yield placement
                    if group.u8(36) & 64:
                        blocked.add(cell.index)
                        blocked.update(cell.routes.neighbors(cell.index))
                        break


def subregion_stamps(config, fields, seed, routes, areas, merge, paths, locations, flags, widths,
                     *, grid, corner_heights, registered_widths=None, parameters=None, extra_stamps=()):
    """Place stamps in root index order. Supply regular-grid heights in metres for offsets."""
    params = parameters if parameters is not None else config.parameters(fields)
    zones = config.records("zone_data")
    if (len(areas["cells"]) != len(routes.cells) or any(
            not 1 <= z <= len(zones) for z in areas["cells"])):
        raise ValueError("Expected a valid zone for every subregion stamp cell")
    state, permutation = _shuffle(seed, len(routes.cells))
    obstacles = _Paths(paths, routes, flags, widths, registered_widths)
    # +F88856 registers satellite obstacles during op142. The regular
    # locations enter the same collision grid at +F788AD in op141. A
    # collision resolves the first obstacle encountered, even on a retry.
    # Crossings are also kind 0, but are registered in the second op 141.
    collision_order = sorted(locations, key=lambda loc: not hasattr(loc, "parent_index"))
    occupied = [_Shape(p.stamp_id, config.stamps[p.stamp_id]).body(F(p.x), F(p.y), p.yaw, 1)
                for p in unconnected_stamps(config, collision_order)]
    for p in extra_stamps:
        sid = int(p["stamp_id"], 16)
        occupied.append(_Shape(sid, config.stamps[sid]).body(F(p["x"]), F(p["y"]), F(p["yaw"]), 1))
    corners = _CornerField(grid, corner_heights, params["world"])
    cells = [_Cell(i, routes, box, paths, corners, params["map_type"])
             for i, box in enumerate(expanded_bounds(routes, paths))]
    ids = {t.u64(8) for z in set(areas["cells"]) for g in zones[z-1].array(16, 112)
           for t in g.array(0, 104)}
    shapes = {s: _Shape(s, config.stamps[s]) for s in ids}
    stamps = []
    for i, (start, _) in enumerate(merge["merged"]):
        if merge["order"][start] == i:
            stamps.extend(_root(i, state, permutation, zones, areas, merge, cells, shapes,
                                params, occupied, obstacles))
    return stamps, state
