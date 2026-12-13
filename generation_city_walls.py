"""Structured edge classification, wall chains and level placement, ops 174 and 175."""
from dataclasses import dataclass
import math

import numpy as np

from generation_height_stamp import _range, _ring, _samples
from generation_math import F, HALF_PI, PI, TAU, direction_approx
from generation_stamps import Stamp, bounds
from generation_subregion_stamps import _Shape, _contact


def route_classes(config, routes, areas, roads):
    """+C197D3. Border edges inherit the type of their sole adjacent cell."""
    zones = config.records("zone_data")
    if (len(areas["cells"]) != len(routes.cells)
            or any(not 1 <= z <= len(zones) for z in areas["cells"])):
        raise ValueError("Expected one zone per route cell")
    city = [bool(zones[z-1].u8(0x170) & 2) for z in areas["cells"]]
    result = []
    for edge, flags, width in zip(routes.edges, roads["flags"], roads["widths"], strict=True):
        sides = {city[i] for i in edge.cells if i >= 0}
        if flags & 3:
            kind = 0
        elif len(sides) == 2:
            kind = 1
        elif True in sides:
            kind = 2 if width > 0 else 0
        else:
            kind = 3
        result.append(kind)
    return result


def _unit(a, b):
    dx, dy = F(b[0])-F(a[0]), F(b[1])-F(a[1])
    length = np.sqrt(dx*dx+dy*dy)
    if length < F(.0001):
        raise ValueError("Degenerate edge on an active city boundary")
    return dx/length, dy/length


def _angle(a, b):
    d = F(math.fmod(direction_approx(*a)-direction_approx(*b), float(TAU)))
    if d <= -PI:
        return d+TAU
    return d-TAU if d > PI else d


def _boundary(routes, areas, zones, index):
    """+F9D3A3, +F9D650. Orient the edge with the natural cell on the left."""
    edge = routes.edges[index]
    u, v = edge.cells
    if not zones[areas["cells"][u]-1].u8(0x170) & 2:
        u, v = v, u
    inner, outer = areas["cells"][u], areas["cells"][v]
    normal = _unit(routes.sites[u], routes.sites[v])
    a, b = edge.vertices
    direction = _unit(routes.vertices[a], routes.vertices[b])
    if _angle(normal, direction) <= 0:
        a, b = b, a
    return dict(edge=index, start=a, end=b, inside=inner, outside=outer,
                normal=tuple(map(float, normal)), offset=zones[inner-1].f32(0x338))


def _turn(routes, incoming, outgoing):
    """+F9D9C0. At a junction prefer left turns, breaking ties by edge order."""
    a, b, c = (routes.vertices[i] for i in (incoming["start"], incoming["end"], outgoing["end"]))
    x, y = _unit(a, b)
    u, v = _unit(b, c)
    dot = max(F(-1), min(F(1), u*x+v*y))
    if u*y-v*x > 0:
        return F(math.acos(-dot))
    return F(math.acos(dot))+PI


def _chains(junctions):
    """+FA5313, +FA5880. Insert edges in join order, open chains before cycles."""
    order, previous, following = {}, {}, {}
    for item in junctions:
        a, b = item["first"], item["second"]
        order[a] = order[b] = None
        previous[b] = a
        following[a] = b
    used = set()
    for first in sorted(order, key=previous.__contains__):
        if first in used:
            continue
        indices = []
        i = first
        while i is not None and i not in used:
            indices.append(i)
            used.add(i)
            i = following.get(i)
        if i is not None and i != first:
            raise ValueError("Intersecting city wall chains")
        yield indices, i == first


def _offset_chain(routes, zones, widths, items, closed):
    """+F9DEB0. Move one junction at a time, using its already shifted predecessor."""
    def end(point, item):
        shift = F(widths[item["edge"]])*F(.5) + F(item["offset"])
        return point + np.asarray(item["normal"], F)*shift

    n = len(items)
    points = [np.asarray(routes.vertices[item["start"]], F) for item in items]
    if not closed:
        points.append(np.asarray(routes.vertices[items[-1]["end"]], F))
        points[0] = end(points[0], items[0])
    for i in range(0 if closed else 1, n):
        if i == n-1 and not closed:
            points[-1] = end(points[-1], items[-1])
        prev, curr = items[i-1], items[i]
        point = points[i]
        a, b = _unit(point, points[i-1]), _unit(point, points[(i+1) % len(points)])
        angle = abs(_angle(b, a))
        half = angle*F(.5)
        step = F(0)
        if abs(half-HALF_PI) >= F(.1):
            tangent = F(math.tan(half))
            if tangent:
                zone = zones[prev["inside"]-1]
                corner = zone.array(0x2e8, 16)[0]
                step = max(F(0), (F(corner.f32(8))*F(.5)+F(prev["offset"]))/tangent)
        u, v = np.asarray(prev["normal"], F), np.asarray(curr["normal"], F)
        total = u+v
        length = np.sqrt(total[0]**2 + total[1]**2)
        axis = total/length if length >= F(.0001) else np.zeros(2, F)
        scale = angle/PI
        points[i] = point+axis*step + (u*F(prev["offset"])*scale+v*F(curr["offset"])*scale)
    return [tuple(map(float, p)) for p in points]


def _length(a, b):
    x, y = F(b[0])-F(a[0]), F(b[1])-F(a[1])
    return np.sqrt(x*x+y*y)


def _collapse(items, points, zones, closed):
    """+F9E6A0. One traversal. A terminal segment needs a successor to collapse."""
    removed = []
    i = 0
    for item in items if closed else items[:-1]:
        if len(points) < 2:
            break
        j = (i+1) % len(points)
        zone = zones[item["inside"]-1]
        diff = _length(points[i], points[j]) - F(zone.array(0x2e8, 16)[0].f32(8))
        if diff < F(zone.f32(0x2c4))*F(.5):
            start, end = np.asarray(points[i], F), np.asarray(points[j], F)
            dist = _length(start, end)
            if dist >= F(.0001):
                points[i] = tuple(map(float, start + (end-start)/dist*dist*F(.5)))
            removed.append(item["edge"])
            points.pop(j)
        else:
            i += 1
    return removed


def _gate_candidates(routes, classes, widths, zones, junctions, lookup, parameters):
    """+FA10D0. Select gate seeds before trying to fit openings in the wall."""
    center = F(parameters["world"])*F(.5)
    radius = center*F(parameters.get("boundary_fraction", parameters["mission_fraction"]))
    gates = []
    for join in junctions:
        vertex = join["vertex"]
        point = routes.vertices[vertex]
        if _length((center, center), point)-radius > F(-10):
            continue
        first, second = join["first"], join["second"]
        a, b = lookup[first], lookup[second]
        za, zb = zones[a["inside"]-1], zones[b["inside"]-1]
        # +FA1637 iterates natural edges, but +FA1641..+FA179B reads
        # the second boundary edge's far end for every score. Ties keep
        # the first natural edge in the welded vertex's adjacency list.
        road = next((k for k in routes.vertex_edges[vertex] if classes[k] == 3), None)
        if road is None:
            continue
        clearance = max(F(widths[k])*F(.5)+F(z.f32(0x34c))+F(z.f32(0x2c4))*F(.5)
                        for k, z in ((first, za), (second, zb)))
        if _length(point, routes.vertices[b["end"]]) < clearance:
            continue
        # +FA1958 subtracts the signed distance from a comparison of
        # +/-1. All retained junctions are at least ten metres inside,
        # so the insertion walk always preserves their original order.
        if len(gates) >= za.u32(0x35c):
            break
        gate = za.array(0x2d8, 16)[0]
        span = (F(gate.f32(8))+F(za.array(0x2e8, 16)[0].f32(8)))*F(.5)
        if min(_length(*routes.edges[k].points) for k in (first, second)) < span:
            continue
        end = next(i for i in routes.edges[road].vertices if i != vertex)
        dx, dy = _unit(point, routes.vertices[end])
        reach = max(F(widths[k])*F(.5)+F(lookup[k]["offset"]) for k in (first, second))
        pos = (float(F(point[0])+dx*reach), float(F(point[1])+dy*reach))
        if any(_length(pos, g["point"]) < za.f32(0x350) for g in gates):
            continue
        gates.append(dict(vertex=vertex, road=road, zone=a["inside"], point=pos,
                          tangent=(float(dy), float(-dx)),
                          yaw=float(direction_approx(dx, dy)), stamp_id=f"{gate.u64(0):016x}"))
    return gates


def city_walls(config, fields, routes, areas, roads, *, parameters=None):
    """Return classified edges, oriented wall boundaries and their ordered joins.

    Without joins the wall pass has no loops or assets. For actual wall
    levels use wall_stamps with the pre-stamping quarter-resolution terrain.
    """
    classes = route_classes(config, routes, areas, roads)
    boundaries, junctions = [], []
    # +C19946 and +FA7919 check mission kind, independently of map type.
    if fields["mission_kind"] != 2:
        zones = config.records("zone_data")
        starts = {}
        for index, kind in enumerate(classes):
            if kind == 1:
                item = _boundary(routes, areas, zones, index)
                boundaries.append(item)
                starts.setdefault(item["start"], []).append(item)
        # +F9D1B4, +F9D944 reserve one slot in the half-edge-count array.
        capacity = (len(classes)+1)//2
        for item in boundaries:
            if len(junctions)+1 >= capacity:
                break
            options = starts.get(item["end"], ())
            if options:
                chosen = max(options, key=lambda nxt: _turn(routes, item, nxt)) if len(options) > 1 else options[0]
                junctions.append(dict(first=item["edge"], second=chosen["edge"], vertex=item["end"]))
    lookup = {b["edge"]: b for b in boundaries}
    chains, gates = [], []
    for indices, closed in _chains(junctions):
        items = [lookup[i] for i in indices]
        # The factory defines wall corners, but some urban zones have no
        # such templates. Do not synthesize a corner width for those.
        points, removed = None, []
        if all(zones[b["inside"]-1].array(0x2e8, 16) for b in items):
            points = _offset_chain(routes, zones, roads["widths"], items, closed)
            removed = _collapse(items, points, zones, closed)
        chains.append(dict(edges=indices, closed=closed, offset_points=points, collapsed=removed))
    if chains and all(zones[b["inside"]-1].array(0x2d8, 16) and zones[b["inside"]-1].array(0x2e8, 16)
                      for b in boundaries):
        params = config.parameters(fields) if parameters is None else parameters
        gates = _gate_candidates(routes, classes, roads["widths"], zones, junctions, lookup, params)
    return dict(classes=classes, boundaries=boundaries, junctions=junctions, chains=chains,
                gate_candidates=gates, complete=not junctions)


@dataclass(eq=False)
class _Post:
    xy: np.ndarray
    yaw: F | None = None
    placed: bool = False


@dataclass(eq=False)
class _Segment:
    start: _Post
    end: _Post
    zone: int
    gate: dict | None = None
    attachment: tuple | None = None
    height: F = F(0)

    @property
    def length(self):
        return _length(self.start.xy, self.end.xy)

    @property
    def axis(self):
        return np.array(_unit(self.start.xy, self.end.xy), F)

    def distance(self, point):
        # +F25860. Project onto the finite segment with clamped barycentrics.
        a, b = self.start.xy, self.end.xy
        x, y = point-a
        u, v = b-a
        t = min(F(1), max(F(0), (x*u+y*v)*(F(1)/(u*u+v*v))))
        return _length(point, b*t+a*(F(1)-t))


def _segments(plan):
    zones = {item["edge"]: item["inside"] for item in plan["boundaries"]}
    for chain in plan["chains"]:
        posts = [_Post(np.array(xy, F)) for xy in chain["offset_points"]]
        if chain["closed"]:
            posts.append(posts[0])
        ids = [zones[i] for i in chain["edges"] if i not in chain["collapsed"]]
        yield [_Segment(a, b, z) for a, b, z in zip(posts[:-1], posts[1:], ids, strict=True)]


def _elevation(quarter, point, radius=20):
    if any(x < 0 or x >= 2048 for x in point):
        return F(0)
    if any(x < radius or x > 2048-radius for x in point):
        # +F4B085 skips just the out-of-range perimeter samples.
        points = _ring(F(radius), int(4+radius*.25))+np.asarray(point, F)
        inside = ((points >= 0) & (points <= 2048)).all(axis=1)
        samples = _samples(quarter, points[inside])
        return samples.min()*F(.5)+samples.max()*F(.5)
    low, high = _range(quarter, [point], F(radius))
    return low[0]*F(.5)+high[0]*F(.5)


def _fit_gate(chains, zones, gate, quarter, limitations):
    """+FA1F60. Replace a span, split a long span, or straddle a junction."""
    p = np.array(gate["point"], F)
    chain, seg = min(((c, s) for c in chains for s in c), key=lambda pair: pair[1].distance(p))
    if seg.gate:
        return None
    zone = zones[seg.zone-1]
    width = F(zone.array(0x2d8, 16)[0].f32(8))
    post = F(zone.array(0x2e8, 16)[0].f32(8))
    minimum = F(zone.f32(0x2c0))
    axis = np.array(gate["tangent"], F)
    yaw = F(gate["yaw"])-HALF_PI
    a = _Post(p-axis*(width*F(.5))-axis*(post*F(.5)), yaw)
    b = _Post(p+axis*(width*F(.5))+axis*(post*F(.5)), yaw)
    opening = _Segment(a, b, seg.zone, gate=gate, height=_elevation(quarter, p))
    if seg.distance(p) < (width+post)*F(.5) and abs(seg.length-(width+post)) < F(5):
        seg.start.xy, seg.end.xy = a.xy, b.xy
        seg.start.yaw = seg.end.yaw = yaw
        seg.gate, seg.height = gate, opening.height
        return seg
    join = min((seg.end, seg.start), key=lambda node: _length(node.xy, p))
    if join.yaw is not None:
        return None
    if (seg.length > width+post+minimum*F(2)
            and _length(seg.start.xy, a.xy) >= minimum and _length(b.xy, seg.end.xy) >= minimum):
        # +FA27F4, +FA28DB, +FA2A21 use the unwrapped angle of the old span.
        heading = direction_approx(*seg.axis)
        directions = (axis, a.xy-seg.start.xy, seg.end.xy-b.xy)
        if all(abs(heading-direction_approx(*v)) < F(.2) for v in directions):
            index = chain.index(seg)
            chain[index:index+1] = [_Segment(seg.start, a, seg.zone), opening, _Segment(b, seg.end, seg.zone)]
            return opening
    prev = next((s for s in chain if s.end is join), None)
    nxt = next((s for s in chain if s.start is join), None)
    if prev is None or nxt is None or prev.length+nxt.length < width+post:
        return None
    before, after = prev, nxt
    if _length(prev.start.xy, a.xy) < minimum:
        pred = next((s for s in chain if s.end is prev.start and s is not nxt), None)
        if pred is None:
            limitations.add("gate_at_chain_start")
            return None
        prev = pred
    if _length(nxt.end.xy, b.xy) < minimum:
        succ = next((s for s in chain if s.start is nxt.end and s is not prev), None)
        if succ is None:
            limitations.add("gate_at_chain_end")
            return None
        nxt = succ
    if before is not prev:
        chain.remove(before)
    if after is not nxt:
        chain.remove(after)
    prev.end, nxt.start = a, b
    chain.insert(chain.index(prev)+1, opening)
    return opening


def _supplement(chains, zones, plan, routes, roads, quarter, center, radius, gates):
    """+FA2ECF. Try midpoints of sufficiently long spans next to wide roads."""
    mixed = []
    for item in plan["boundaries"]:
        i = item["edge"]
        a, b = routes.edges[i].points
        edge = _Segment(_Post(np.array(a, F)), _Post(np.array(b, F)), item["inside"])
        mixed.append((edge, roads["widths"][i]))
    candidates = list(plan["gate_candidates"])
    for chain in chains:
        index = 0
        while index < len(chain):
            seg = chain[index]
            index += 1
            if seg.gate:
                continue
            zone = zones[seg.zone-1]
            if len(gates) >= zone.u32(0x35c):
                break
            template = zone.array(0x2d8, 16)[0]
            width = F(template.f32(8))
            post = F(zone.array(0x2e8, 16)[0].f32(8))
            if (seg.length-(width+post))*F(.5) < zone.f32(0x2c0):
                continue
            axis = seg.axis
            point = seg.start.xy+(seg.length*F(.5))*axis
            if _length(point, (center, center)) >= radius:
                continue
            if any(_length(point, g["point"]) < zone.f32(0x350) for g in candidates):
                continue
            _, nearest_width = min(mixed, key=lambda item: item[0].distance(point))
            if nearest_width < zone.f32(0x360):
                continue
            yaw = direction_approx(*axis)+HALF_PI
            gate = dict(point=tuple(map(float, point)), zone=seg.zone, yaw=float(yaw),
                        tangent=tuple(map(float, axis)), stamp_id=f"{template.u64(0):016x}",
                        supplemental=True)
            a = _Post(point-axis*(width*F(.5))-axis*(post*F(.5)), yaw-HALF_PI)
            b = _Post(point+axis*(width*F(.5))+axis*(post*F(.5)), yaw-HALF_PI)
            opening = _Segment(a, b, seg.zone, gate=gate, height=_elevation(quarter, point))
            chain[index-1:index] = [_Segment(seg.start, a, seg.zone), opening, _Segment(b, seg.end, seg.zone)]
            index += 1
            candidates.append(gate)
            plan["supplemental_gates"].append(gate)
            gates.append(opening)


def _split_slopes(chain, zones, quarter):
    """+F9F0E0. After splitting, advance to the second half of the span."""
    i = 0
    while i < len(chain):
        seg = chain[i]
        zone = zones[seg.zone-1]
        if not seg.gate and seg.length >= F(zone.f32(0x2c0))*F(2):
            a, b = seg.start.xy, seg.end.xy
            if abs(_elevation(quarter, a, 5)-_elevation(quarter, b, 5)) > F(zone.f32(0x348)):
                post = _Post(a+seg.axis*seg.length*F(.5))
                chain.insert(i+1, _Segment(post, seg.end, seg.zone))
                seg.end = post
        i += 1


def _post_angles(chain):
    """+FA49D0. Average the incoming and outgoing unit tangents at each corner."""
    incoming = {seg.end: seg.axis for seg in chain}
    outgoing = {seg.start: seg.axis for seg in chain}
    for post in incoming.keys() | outgoing.keys():
        if post.yaw is not None:
            continue
        axis = incoming.get(post, 0) + outgoing.get(post, 0)
        length = np.sqrt(axis[0]*axis[0]+axis[1]*axis[1])
        axis = axis/length if length >= F(.0001) else outgoing[post]
        post.yaw = direction_approx(*axis)


class _WallKit:
    """The zone's length tables refer to members of its wall groups (+F9CBF0)."""

    def __init__(self, zone):
        self.zone = zone
        self.groups = {}
        for group in zone.array(0x10, 112):
            if group.u16(0x24) & 0x400:
                for member in group.array(0, 104):
                    self.groups.setdefault(member.u64(8), group)
        self.step = F(zone.f32(0x2c4))
        self.post, self.post_width = self.table(0x2e8)[0]
        self.opening = self.table(0x2d8)[0][0]
        self.main = self.table(0x2c8, ordered=True)
        self.left = self.table(0x308, ordered=True)
        self.right = self.table(0x318, ordered=True)
        self.extras = self.table(0x328)
        self.distances = [(F(r.f32(0)), F(r.f32(4))) for r in zone.array(0x368, 8)]
        if (self.step <= 0 or zone.f32(0x2c0) <= 0 or not self.main or len(self.left) != len(self.right)
                or len(self.extras) != len(self.distances)):
            raise ValueError("Inconsistent city wall tables")

    def table(self, offset, ordered=False):
        items = [(r.u64(0), F(r.f32(8))) for r in self.zone.array(offset, 16)]
        if any(sid not in self.groups or not length > 0 for sid, length in items):
            raise ValueError(f"Invalid wall template in zone table +{offset:x}")
        if ordered:
            items.sort(key=lambda row: -row[1])
        return items


def _blocked(body, occupied, tolerance):
    l, b, r, t = body.box
    for other in occupied:
        a, u, c, v = other.box
        if a <= r and u <= t and c >= l and v >= b and _contact(body, other)[0] > tolerance:
            return True
    return False


def _attach(config, seg, kit, center, radius, occupied, gates, extras):
    """+FA39D0. Follow table order, testing slots from the start of each span."""
    length = seg.length-kit.post_width
    axis = seg.axis
    yaw = direction_approx(*axis)
    for (sid, size), (gate_gap, extra_gap) in zip(kit.extras, kit.distances, strict=True):
        if size > length:
            continue
        rest = np.fmod(length, kit.step)
        usable = length-rest
        if size > usable:
            continue
        group = kit.groups[sid]
        shape = _Shape(sid, config.stamps[sid])
        start = seg.start.xy+axis*kit.post_width*F(.5)+axis*rest*F(.5)
        end = seg.end.xy-axis*kit.post_width*F(.5)-axis*rest*F(.5)
        half = axis*size*F(.5)
        for i in range(int(usable/kit.step)):
            if usable-(F(i)*kit.step+size*F(.5)) < size*F(.5):
                break
            point = start+axis*kit.step*F(i)+half
            if _length(point, (center, center))-radius > group.f32(0x54):
                continue
            if _blocked(shape.body(*point, yaw, 0), occupied, F(group.f32(0x28))):
                continue
            if (any(_length(point, gate["point"]) < gate_gap for gate in gates)
                    or any(_length(point, extra.attachment[1]) < extra_gap for extra in extras)):
                continue
            seg.attachment = sid, point, ((start, point-half), (point+half, end))
            extras.append(seg)
            return


def _tiles(kit, axis, start, length):
    """+FA5A50. Use the longest fitting modules first, with a short-span exception."""
    remain = length
    for sid, size in kit.main[-1:] if length < kit.step else kit.main:
        while remain >= size or (remain > 0 and length < kit.step):
            yield sid, start+axis*(length-remain)+axis*(size*F(.5))
            remain -= size


def _parts(seg, kit):
    """+FA6CAE. Fit a module run and paired end fillers between the posts."""
    axis = seg.axis
    length = seg.length-kit.post_width
    rest = np.fmod(length, kit.step)
    if kit.step*F(.5) <= length < kit.step:
        rest = F(0)
    if seg.attachment:
        for a, b in seg.attachment[2]:
            size = F(math.floor(_length(a, b)+F(.5)))
            if size >= kit.step:
                yield from _tiles(kit, axis, a, size)
    else:
        start = seg.start.xy+axis*kit.post_width*F(.5)+axis*rest*F(.5)
        yield from _tiles(kit, axis, start, length-rest)
    slack = rest*F(.5)
    remain = F(math.ceil(slack))
    for (left, width), (right, _) in zip(kit.left, kit.right, strict=True):
        while remain >= width:
            half_post = axis*(kit.post_width*F(.5))
            delta = axis*(slack-remain)
            yield left, seg.start.xy+half_post+axis*slack-delta-axis*width
            yield right, seg.end.xy-half_post-axis*slack+delta+axis*width
            remain -= width


def _emit(config, chains, kits, gates, extras, quarter, center, radius, cutoff, counts):
    result = []

    def add(kind, sid, pos, yaw, height, group=None):
        dx, dy = pos-center
        if group is None:
            if dx*dx+dy*dy >= cutoff*cutoff:
                return False
        elif np.sqrt(dx*dx+dy*dy)-radius > group.f32(0x54):
            return False
        box = bounds(config.stamps[sid], *pos, yaw)
        result.append(Stamp(sid, *map(float, pos), float(yaw), box, float(height)))
        counts[kind] += 1
        return True

    for chain in chains:
        gate_posts = {node for seg in chain if seg.gate for node in (seg.start, seg.end)}
        for seg in chain:
            kit = kits[seg.zone]
            for post in (seg.start, seg.end):
                if post.placed or (post in gate_posts and not seg.gate):
                    continue
                height = seg.height if seg.gate else _elevation(quarter, post.xy)
                post.placed = add("posts", kit.post, post.xy, post.yaw, height)
            if seg.gate:
                continue
            # +FA6F02. Four successive half-mixes, not an arithmetic mean.
            step = seg.axis*(seg.length*F(.25))
            for i in range(4):
                h = _elevation(quarter, seg.start.xy+step*F(i))
                seg.height = h*F(.5)+seg.height*F(.5)
            yaw = direction_approx(*seg.axis)
            for sid, point in _parts(seg, kit):
                add("sections", sid, point, yaw, seg.height)
    for seg in gates:
        kit = kits[seg.zone]
        pos = np.array(seg.gate["point"], F)
        add("gates", kit.opening, pos, seg.gate["yaw"], seg.height, kit.groups[kit.opening])
    for seg in extras:
        sid, pos, _ = seg.attachment
        add("attachments", sid, pos, direction_approx(*seg.axis), seg.height, kits[seg.zone].groups[sid])
    return result


def wall_stamps(config, fields, routes, areas, roads, *, parameters, quarter, occupied=()):
    """Generate op 175 Stamp objects and serializable op 174/175 diagnostics.

    occupied holds the existing stamp records, including street props and lots.
    quarter is the intermediate terrain in metres, before applying the wall stamps.
    """
    plan = city_walls(config, fields, routes, areas, roads, parameters=parameters)
    counts = dict(posts=0, sections=0, gates=0, attachments=0)
    plan.update(counts=counts, limitations=[], supplemental_gates=[])
    if plan["complete"]:
        return [], plan
    zones = config.records("zone_data")
    ids = {item["inside"] for item in plan["boundaries"]}
    if any(not zones[z-1].array(offset, 16) for z in ids for offset in (0x2d8, 0x2e8)):
        plan["limitations"].append("missing_wall_templates")
        return [], plan
    if parameters["world"] != 2048 or np.shape(quarter) != (1024, 1024):
        raise ValueError("City walls require a 1024x1024 quarter height field for a 2048 m world")
    kits = {z: _WallKit(zones[z-1]) for z in ids}
    center = F(parameters["world"])*F(.5)
    radius = center*F(parameters.get("boundary_fraction", parameters["mission_fraction"]))
    cutoff = radius+F(parameters["margin"])
    chains = list(_segments(plan))
    if any(s.length < F(.0001) for chain in chains for s in chain):
        plan["limitations"].append("degenerate_wall_segment")
        return [], plan
    limitations, gates, extras = set(), [], []
    for gate in plan["gate_candidates"]:
        seg = _fit_gate(chains, zones, gate, quarter, limitations)
        if seg:
            gates.append(seg)
    if any(len(gates) < kit.zone.u32(0x35c) for kit in kits.values()):
        _supplement(chains, zones, plan, routes, roads, quarter, center, radius, gates)
    gate_positions = plan["gate_candidates"] + plan["supplemental_gates"]
    bodies = []
    for record in occupied:
        sid = int(record["stamp_id"], 16)
        shape = _Shape(sid, config.stamps[sid])
        bodies.append(shape.body(F(record["x"]), F(record["y"]), record["yaw"], 0))
    for chain in chains:
        _split_slopes(chain, zones, quarter)
        for seg in chain:
            if not seg.gate:
                _attach(config, seg, kits[seg.zone], center, radius, bodies, gate_positions, extras)
        _post_angles(chain)
    result = _emit(config, chains, kits, gates, extras, quarter, center, radius, cutoff, counts)
    plan.update(complete=not limitations, limitations=sorted(limitations))
    return result, plan
