"""Op 43. Place weighted stamp groups within merged subregions."""
from dataclasses import dataclass
import math

import numpy as np

from generation_locations import Random, rotation
from generation_math import F, HALF_PI, PI, box_corners, cos_approx, sin_approx, stamp_radius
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


class _Rectangle:
    def __init__(self, corners, x, y, yaw):
        # +FCBDA0 builds the local polygon at yaw zero. Unlike bounds(),
        # collision then applies a separate cosf/sinf transform.
        self.x, self.y = x, y
        c, s = self.c, self.s = F(math.cos(yaw)), F(math.sin(yaw))
        self.vertices = tuple((x+(u*c-v*s), y+(u*s+v*c)) for u, v in corners)
        self.planes = []
        for (u, v), (a, b) in zip(corners, corners[1:] + corners[:1]):
            # box_corners returns the vertices in clockwise order.
            nx, ny = v-b, a-u
            inv = F(1)/np.sqrt(nx*nx + ny*ny)
            nx, ny = nx*inv, ny*inv
            self.planes.append((nx, ny, u*nx+v*ny))


def _project(u, v, x, y, ex, ey):
    # +C07AE5 interpolates support points separately. Subtracting their
    # weighted sums preserves the rounding used by the next placement retry.
    ax, ay, bx, by = x-u, y-v, ex-u, ey-v
    s = (bx-ax)*bx + (by-ay)*by
    t = (ax-bx)*ax + (ay-by)*ay
    if t <= 0:
        return ax, ay
    if s <= 0:
        return bx, by
    w = F(1)/(s+t)
    s, t = s*w, t*w
    return (x*s+ex*t)-(u*s+u*t), (y*s+ey*t)-(v*s+v*t)


def _rect_contact(circle, rect):
    x, y, r = circle
    c, s = rect.c, rect.s
    a = (x-rect.x)*c + (y-rect.y)*s
    b = (y-rect.y)*c - (x-rect.x)*s
    separation, nx, ny = max((a*i+b*j-dist, i, j) for i, j, dist in rect.planes)
    if separation <= 0:
        return r-separation, -(nx*c-ny*s), -(nx*s+ny*c)
    vertices = rect.vertices
    d2, dx, dy = min((i*i+j*j, i, j) for p, q in zip(vertices, vertices[1:]+vertices[:1])
                     for i, j in [_project(x, y, *p, *q)])
    if d2 == 0:
        return r, -(nx*c-ny*s), -(nx*s+ny*c)
    distance = np.sqrt(d2)
    inv = F(1)/distance
    return r-distance, dx*inv, dy*inv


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
    return depth, nx, ny


def _collision(body, others, tolerance):
    a, b, c, d = body.box
    for other in others:
        l, m, n, o = other.box
        if l > c or m > d or n < a or o < b:
            continue
        max_depth = tolerance if body.layer and body.layer == other.layer else F(0)
        depth, nx, ny = _contact(body, other)
        if depth > max(F(1.1920929e-7), max_depth):
            delta = F(float(depth) - float(max_depth)*.5)
            return nx*delta, ny*delta
    return None


class _Paths:
    def __init__(self, paths, routes, flags, widths, registered_widths=None):
        self.bins = {}
        self.segments = []
        self.widths = widths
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

    def collision(self, body):
        a, b, c, d = body.box
        ids = set()
        for i in range(int(a)//32, int(c)//32+1):
            for j in range(int(b)//32, int(d)//32+1):
                ids.update(self.bins.get((i, j), ()))
        for k in sorted(ids):
            l, m, n, o, x, y, ex, ey, width = self.segments[k]
            if l > c or m > d or n < a or o < b:
                continue
            for u, v, r in body.circles:
                i, j = _project(u, v, x, y, ex, ey)
                length2 = i*i+j*j
                radius = r + width
                if length2 < radius*radius:
                    length = np.sqrt(length2)
                    if not length:
                        return F(0), radius
                    f = F(1)/length
                    delta = radius-length
                    # sqrtf can round up to the radius after the squared
                    # comparison succeeded. +F30DD8 ignores zero depth.
                    if delta > 0:
                        return i*f*delta, j*f*delta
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
    def __init__(self, index, routes, box, paths, corners):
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
    sx = int((r-l)/step)+1
    sy = int((t-b)/step)+1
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


def _grid_group(cell, group, choices, rng, center, mission, occupied, nearby, obstacles):
    layer = group.u8(48)
    tolerance = F(group.f32(40))
    lo, hi = center*F(.04), center*F(1.96)
    for x, y in _points(cell, group, rng):
        shape = _choose(choices, rng)
        if shape is None or min(x-lo, hi-x, y-lo, hi-y) < shape.radius:
            continue
        start = x, y
        for _ in range(4):
            angle = rotation(shape.stamp, rng)
            body = shape.body(x, y, angle, layer)
            move = (_collision(body, occupied, tolerance) or obstacles.collision(body)
                    or _collision(body, nearby, tolerance))
            if move is not None:
                if group.u8(0x58) & 1:
                    x, y = x-move[0], y-move[1]
                continue
            if (not cell.contains(x, y) or np.sqrt((x-center)**2+(y-center)**2)-mission > group.f32(84)
                    or obstacles.cuts_convoy(x, y, shape.radius)):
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


def _direction(x, y):
    u, v = abs(x), abs(y)
    ratio = min(u, v)/max(u, v)
    t = ratio*ratio
    angle = ((F(.15931422)-F(.046496473)*t)*t-F(.32762277))*t*ratio + ratio
    if v > u:
        angle = HALF_PI-angle
    if x < 0:
        angle = PI-angle
    return -angle if y < 0 else angle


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
    tolerance = F(group.f32(40))
    if len(choices) != 1:
        raise ValueError("Unsupported multi-template edge group")
    shape, weight = choices[0]
    for eid, u, v, dx, dy, yaw in _edge_points(cell, merge):
        if chance < 1 and rng.fraction() > chance:
            continue
        distance = F(obstacles.widths[eid])*F(.55)+F(group.f32(72))
        x, y = u+dx*distance, v+dy*distance
        body = shape.body(x, y, yaw, layer)
        if (_collision(body, occupied, tolerance) or obstacles.collision(body)
                or _collision(body, nearby, tolerance)):
            continue
        rng.draw()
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
    mission = center*F(params["mission_fraction"])
    inner = mission + F(params["margin"])
    nearby = []
    blocked = set()
    for ordinal, group in enumerate(groups):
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
                                             occupied, nearby, obstacles):
                    yield placement
                    if group.u8(36) & 64:
                        blocked.add(cell.index)
                        blocked.update(cell.routes.neighbors(cell.index))
                        break


def subregion_stamps(config, fields, seed, routes, areas, merge, paths, locations, flags, widths,
                     *, grid, corner_heights, registered_widths=None):
    """Place stamps in root index order. Supply regular-grid heights in metres for offsets."""
    params = config.parameters(fields)
    if params["region_name"] != "region_sandy_mountain_islands":
        raise ValueError("Unsupported subregion stamp settings")
    zones = config.records("zone_data")
    state, permutation = _shuffle(seed, len(routes.cells))
    obstacles = _Paths(paths, routes, flags, widths, registered_widths)
    # +F88856 registers satellite obstacles during op142. The regular
    # locations enter the same collision grid at +F788AD in op141. A
    # collision resolves the first obstacle encountered, even on a retry.
    collision_order = sorted(locations, key=lambda loc: loc.kind != 0)
    occupied = [_Shape(p.stamp_id, config.stamps[p.stamp_id]).body(F(p.x), F(p.y), p.yaw, 1)
                for p in unconnected_stamps(config, collision_order)]
    corners = _CornerField(grid, corner_heights, params["world"])
    cells = [_Cell(i, routes, box, paths, corners)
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
