"""Op 140. Align mission locations to eligible structured route cells."""
from dataclasses import dataclass, replace
import math

import numpy as np

from generation_clusters import variant
from generation_math import F, box_corners, cos_approx, direction_approx, sin_approx, stamp_radius
from generation_spread import ordered
from generation_stamps import bounds


def _distance2(a, b):
    x, y = F(a[0])-F(b[0]), F(a[1])-F(b[1])
    return x*x + y*y


@dataclass(frozen=True)
class _Cell:
    site: tuple
    midpoint: tuple
    angles: tuple
    planes: tuple
    boundary: bool

    @classmethod
    def read(cls, routes, i, ids):
        site = tuple(map(F, routes.sites[i]))
        edges = [routes.edges[k].points for k in routes.cells[i]]
        xs, ys = zip(*(p for pair in edges for p in pair))
        midpoint = tuple(F(min(v)+max(v))*F(.5) for v in (xs, ys))
        axes, planes = [], []
        for (x, y), (u, v) in edges:
            dx, dy = F(u-x), F(v-y)
            d2 = dx*dx+dy*dy
            length = np.sqrt(d2)
            if not length:
                continue
            axes.append((d2, direction_approx(dx/length, dy/length) if length >= F(10) else None))
            nx, ny = dy/length, -dx/length
            sign = F(-1) if (site[0]-F(x))*nx + (site[1]-F(y))*ny < 0 else F(1)
            # +F7BB29. Half road width plus two metres. No width is
            # assigned yet when both city spread passes execute.
            planes.append((F(x)+nx*(sign*F(2)), F(y)+ny*(sign*F(2)), nx*sign, ny*sign))
        # Keep short edges until after partitioning. Ties between eligible
        # axes depend on the pivot position in the full list.
        angles = tuple(angle for _, angle in ordered(axes, lambda item: -item[0]) if angle is not None)
        return cls(site, midpoint, angles, tuple(planes), any(ids[j] != ids[i] for j in routes.neighbors(i)))

    def loss(self, boxes, x, y, angle):
        """+F7BA50. Sum squared distances outside the inset half-planes."""
        corners = [box_corners(rect, x, y, angle) for rect in boxes]
        score = F(0)
        for a, b, nx, ny in self.planes:
            for box in corners:
                loss = F(0)
                for u, v in box:
                    d = (u-a)*nx + (v-b)*ny
                    if d < 0:
                        loss += d*d
                score += loss
        return score

    def best_pose(self, stamp):
        """+F7BE20. Rotate parallel to each long side and minimize protrusion."""
        boxes = stamp.array(16, 28)
        best, pose = np.inf, None
        for x, y in (self.site, self.midpoint):
            for angle in self.angles:
                score = self.loss(boxes, x, y, angle)
                if score < best:
                    best, pose = score, (x, y, angle)
                    if score == 0:
                        return pose
        return pose


def _to_edge(p, edge):
    (x, y), (u, v) = edge
    dx, dy = F(u-x), F(v-y)
    if not (dx or dy):
        return np.sqrt(_distance2(p, (x, y)))
    t = ((p[0]-x)*dx+(p[1]-y)*dy)/(dx*dx+dy*dy)
    t = min(F(1), max(F(0), t))
    return np.sqrt(_distance2(p, (x+t*dx, y+t*dy)))


class RoadsideLots:
    """Op 142. Reserve existing lots and fit satellites along free roads."""

    def __init__(self, routes, locations, center, radius):
        self.routes = routes
        self.center = (center, center)
        self.radius2 = radius*radius
        self.used = set()
        self.poses = {}
        self.cells = {}
        ids = [0]*len(routes.sites)
        for i, site in enumerate(routes.sites):
            edges = [routes.edges[k].points for k in routes.cells[i]]
            xs, ys = zip(*(p for edge in edges for p in edge))
            l, b, r, t = min(xs), min(ys), max(xs), max(ys)
            for loc in locations:
                if not (l < loc.x < r and b < loc.y < t):
                    continue
                p = F(loc.x), F(loc.y)
                dist, k = min((_to_edge(p, e), k) for k, e in enumerate(edges))
                mid = tuple(F(x+y)*F(.5) for x, y in zip(*edges[k]))
                if dist <= F(2)*np.sqrt(_distance2(mid, site)):
                    self.used.add(i)
                    break
            if i not in self.used:
                self.cells[i] = _Cell.read(routes, i, ids)

    def _poses(self, i, stamp):
        # +F86780. Position uses the welded junctions. Containment uses
        # original cell planes, as in the main op 140 scoring pass.
        l, b, r, t = map(F, bounds(stamp, 0, 0, 0))
        margin = max(r-l, t-b)*F(.5)+F(2)
        boxes = stamp.array(16, 28)
        cell = self.cells[i]
        for k in self.routes.cells[i]:
            p, q = self.routes.edges[k].vertices
            x, y = map(F, self.routes.vertices[p])
            u, v = map(F, self.routes.vertices[q])
            mx, my = (x+u)*F(.5), (y+v)*F(.5)
            length = np.sqrt(_distance2((x, y), (u, v)))
            if not length:
                continue
            dx, dy = (u-x)/length, (v-y)/length
            sign = F(1) if (cell.site[0]-mx)*dy-(cell.site[1]-my)*dx > 0 else F(-1)
            pos = mx+(dy*sign)*margin, my-(dx*sign)*margin
            if _distance2(pos, self.center) >= self.radius2:
                continue
            yaw = F(math.atan2(dy, dx))
            if not cell.loss(boxes, *pos, yaw):
                yield (*pos, yaw)

    def find(self, target, sid, stamp):
        best, chosen = np.inf, None
        for i, cell in self.cells.items():
            if i in self.used or _distance2(target, cell.site) >= best:
                continue
            if (sid, i) not in self.poses:
                self.poses[sid, i] = list(self._poses(i, stamp))
            for pose in self.poses[sid, i]:
                distance = _distance2(target, pose)
                if distance < best:
                    best, chosen = distance, (i, pose)
        return chosen


def _footprint(stamp, pose):
    """+F9C5C0, +F9CA00. Rotate the zero-yaw AABB about the location."""
    x, y, yaw = map(F, pose)
    l, b, r, t = map(F, bounds(stamp, 0., 0., 0.))
    u, v = (l+r)*F(.5), (b+t)*F(.5)
    c, s = cos_approx(yaw), sin_approx(yaw)
    cx, cy = x+(u*c-v*s), y+(u*s+v*c)
    dx, dy = (r-l)*F(.5), (t-b)*F(.5)
    axes = ((s, -c), (c, s))
    vertices = tuple(((cx+a*dy*c)+h*dx*s, (cy+a*dy*s)-h*dx*c)
                     for a in (F(-1), F(1)) for h in (F(-1), F(1)))
    return axes, vertices


def _overlap(first, second):
    for nx, ny in first[0]+second[0]:
        a = [x*nx+y*ny for x, y in first[1]]
        b = [x*nx+y*ny for x, y in second[1]]
        if min(a) >= max(b) or min(b) >= max(a):
            return False
    return True


def spread_cities(config, fields, routes, areas, locations):
    """+FB41B0. Reserve frozen lots first, then try strict and relaxed zoning."""
    params = config.parameters(fields)
    if params["map_type"] != 2:
        raise ValueError("Expected a structured urban or factory layout")
    rules = config.region(fields).inline(0x684, 0x254)
    forced = rules.u8(0) & 1
    if forced and areas is None:
        raise ValueError("Missing structured zone assignments")
    alternatives = {rules.u32(4+4*i): rules.u32(0xa4+4*i) for i in range(40)}
    ids = areas["ids"] if areas is not None else [0]*len(routes.sites)
    center = F(params["world"])*F(.5)
    radius = center*F(params["mission_fraction"])
    cells = {i: _Cell.read(routes, i, ids) for i, p in enumerate(routes.sites)
             if _distance2(p, (center, center)) < radius*radius}
    result, assigned, reserved = list(locations), {}, {}

    def reserve(j, k, pose):
        stamp = config.stamps[result[j].stamp_id]
        reserved[k] = (pose, stamp_radius(stamp), _footprint(stamp, pose))
        assigned[j] = k

    pending = []
    for j, loc in enumerate(locations):
        rec = variant(config, loc)
        if rec.u16(0x160) & 2:
            continue
        if not loc.flags & 2:
            pending.append(j)
            continue
        # +FB3BD0. Frozen locations retain their original transform.
        pose = (F(loc.x), F(loc.y), F(loc.angle))
        free = [i for i in cells if i not in reserved]
        if free:
            k = min(free, key=lambda i: min(_distance2(pose, cells[i].site),
                                            _distance2(pose, cells[i].midpoint)))
            reserve(j, k, pose)

    poses = {}
    for strict in (True, False):
        for j in pending:
            if j in assigned:
                continue
            loc = locations[j]
            rec, stamp = variant(config, loc), config.stamps[loc.stamp_id]
            extent = stamp_radius(stamp)
            preferred = rec.u32(0x134) if forced else 0
            fallback = alternatives.get(preferred, 0)
            anchor = (F(loc.x), F(loc.y))
            best, chosen = np.inf, None
            for i, cell in cells.items():
                if i in reserved:
                    continue
                if strict and ((preferred and ids[i] != preferred) or
                               (rec.u16(0x160) & 0x200 and cell.boundary)):
                    continue
                if min(_distance2(anchor, cell.site), _distance2(anchor, cell.midpoint)) >= best:
                    continue
                key = loc.stamp_id, i
                if key not in poses:
                    poses[key] = cell.best_pose(stamp)
                pose = poses[key]
                if pose is None:
                    continue
                cost = _distance2(anchor, pose)
                if preferred and ids[i] != preferred:
                    cost += F(1e7 if ids[i] == fallback else 1e9)
                if cost >= best or np.sqrt(_distance2(pose, (center, center))) + extent > radius:
                    continue
                shape = _footprint(stamp, pose)
                if any(np.sqrt(_distance2(pose, p)) < extent+r and _overlap(shape, other)
                       for p, r, other in reserved.values()):
                    continue
                best, chosen = cost, (i, pose)
            if chosen is not None:
                i, pose = chosen
                x, y, angle = map(float, pose)
                result[j] = replace(loc, x=x, y=y, angle=angle, flags=loc.flags | 2)
                reserve(j, i, pose)
    return result, assigned
