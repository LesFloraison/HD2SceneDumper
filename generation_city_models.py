"""Build 25480438. Op 168 road markings, curb frames and street furniture.

The pavement height draws precede this pass and live in generation_city_heights.
city_road_import uses the shader-specific curb corners at mesh conversion time.
"""
from collections import Counter
from dataclasses import dataclass
import math

import numpy as np

from generation_city_heights import _road_graph, flatten_passes
from generation_entities import _Choices, _expand, _external, _models, _planet_overrides
from generation_footprints import _rect_contact
from generation_math import F, PI, sin_approx
from generation_routes import _Stream
from generation_stamps import ordered_stamps
from generation_subregion_stamps import _Shape
from stingray_hash import id_string64


_TINY_POLE = id_string64("content/env_super_earth/prefabs/tiny/lightpole_tiny_00_simple")


def _dot(a, b):
    return a[0]*b[0] + a[1]*b[1]


def _length(v):
    d = _dot(v, v)
    if len(v) == 3:
        d += v[2]*v[2]
    return np.sqrt(d)


def _unit(v):
    length = _length(v)
    return v/length if length >= F(.0001) else np.zeros_like(v)


def _right(v):
    return np.array((v[1], -v[0]), F)


def _angle(dot):
    return F(math.acos(min(F(1), max(F(-1), dot))))


def _pose(a, b, c, xy, z, center):
    result = np.eye(4, dtype=F)
    for i, v in enumerate((a, b, c)):
        result[i, :len(v)] = v
    result[3, :2] = xy-center
    result[3, 2] = z
    return result


@dataclass
class _Placement:
    role: str
    key: int
    pose: np.ndarray
    corners: np.ndarray | None = None


def _longitudinal(role, key, a, b, za, zb, center, width, lift, normals=None):
    """+FAB630. The mesh X axis runs from the second endpoint to the first."""
    d = np.array((*(b-a), zb-za), F)*F(.5)
    right = _unit(np.array((d[1], -d[0], 0), F))
    up = _unit(np.cross(right, d))
    half = width*F(.5)
    pose = _pose(-d, right*half, up, (a+b)*F(.5), (za+zb)*F(.5)+lift, center)
    corners = None
    if normals is not None:
        # +FABB9A swaps the two endpoint pairs after orientation.
        corners = []
        for p, n in zip((b, a), reversed(normals), strict=True):
            offset = n*half
            if _dot(offset, right) <= 0:
                offset = -offset
            corners.extend((p-center+offset, p-center-offset))
        corners = np.array(corners, F)
    return _Placement(role, key, pose, corners)


def _transverse(role, key, a, b, z, road, side, center, width, lift):
    """+FABC20. Cross-road marking with the grade of the parent segment."""
    x = _unit(np.array((*side, 0), F))*F(.5)*_length(b-a)
    y = _unit(road)*(width*F(.5))
    return _Placement(role, key, _pose(x, y, _unit(np.cross(x, y)), (a+b)*F(.5), z+lift, center))


@dataclass
class _Arc:
    start: int
    end: int
    direction: np.ndarray
    width: F
    internal: bool
    used: bool = False


def _walks(routes, widths):
    """+FBB510, +FBB820. Walk directed roads, including border return edges."""
    vertices = np.asarray(routes.vertices, F)
    arcs = []
    for edge, width in zip(routes.edges, widths, strict=True):
        a, b = edge.vertices
        if a == b or not width:
            continue
        direction = _unit(vertices[b]-vertices[a])
        internal = min(edge.cells) >= 0
        arcs.extend((_Arc(a, b, direction, width, internal), _Arc(b, a, -direction, width, internal)))
    while arcs:
        first = arcs[0]
        first.used = True
        path = [first]
        while True:
            prev = path[-1]
            best, selected = math.inf, None
            for edge in arcs:
                if edge.start != prev.end or (edge.used and edge is not first):
                    continue
                dot = _dot(prev.direction, edge.direction)
                turn = _dot(_right(prev.direction), edge.direction)
                angle = _angle(-dot) if turn > 0 else PI+_angle(dot)
                if angle < best:
                    best, selected = angle, edge
            if selected is None or selected is first:
                break
            selected.used = True
            if len(path) >= 128:
                break
            path.append(selected)
        yield path
        # Native removal exchanges with the last element, affecting which
        # edge starts the next walk and which zone supplies its templates.
        i = 0
        while i < len(arcs):
            if arcs[i].used:
                arcs[i] = arcs[-1]
                arcs.pop()
            else:
                i += 1


def _curb_points(path, vertices, z):
    """+FBA130. Intersect offset road edges and split a U-turn into two ends."""
    for i, edge in enumerate(path):
        nxt = path[(i+1) % len(path)]
        origin = vertices[edge.end]
        u = _unit(vertices[edge.start]-origin)
        v = _unit(vertices[nxt.end]-origin)
        theta = _angle(_dot(u, v))
        if theta < F(.001):
            shift = _right(u)*nxt.width*F(.5)
            yield origin-shift, z[edge.end], edge.internal
            point = origin+shift
        elif abs(theta-PI) < F(.1):
            point = origin + _right(u-v)*F(.5)*(nxt.width*F(.5))
        else:
            sign = F(-1) if u[0]*v[1] - u[1]*v[0] < 0 else F(1)
            scale = F(.5)/sin_approx(theta)*sign
            point = origin + u*(nxt.width*scale) + v*(edge.width*scale)
        yield point, z[edge.end], edge.internal


def _curbs(routes, widths, heights, zone_at, center):
    """+FAF650. Each straight section ends two metres before the corner."""
    vertices = np.asarray(routes.vertices, F)
    for path in _walks(routes, widths):
        points = list(_curb_points(path, vertices, heights.junctions))
        zone = zone_at(points[0][0])
        width, lift = F(zone.f32(0x228)), F(zone.f32(0x22c))
        for i, (a, za, _) in enumerate(points):
            b, zb, visible = points[(i+1) % len(points)]
            c, _, corner = points[(i+2) % len(points)]
            if not visible:
                continue
            u, v = _unit(b-a), _unit(c-b)
            end = b-u*F(2)
            yield _longitudinal("curb", zone.u64(0x218), a+u*F(2), end, za, zb, center, width, lift)
            if corner:
                yield _longitudinal("curb_corner", zone.u64(0x220), end, b+v*F(2), zb, zb,
                                    center, width, lift, (_right(u), _right(v)))


class _Obstacles:
    """+FCCA50. Stamp broad phase uses half the query circle radius."""
    def __init__(self, config, row):
        poses = ordered_stamps(row)
        shapes = {}
        self.bodies = []
        for pose in poses:
            sid = int(pose["stamp_id"], 16)
            if sid not in shapes:
                shapes[sid] = _Shape(sid, config.stamps[sid])
            self.bodies.append(shapes[sid].body(F(pose["x"]), F(pose["y"]), F(pose["yaw"]), 0))
        boxes = np.array([body.box for body in self.bodies], F).reshape(-1, 4)
        self.center = (boxes[:, 2:]+boxes[:, :2])*F(.5)
        self.half = (boxes[:, 2:]-boxes[:, :2])*F(.5)

    def hit(self, xy, radius):
        lo, hi = xy-radius*F(.5), xy+radius*F(.5)
        close = abs(self.center - (lo+hi)*F(.5)) <= self.half + (hi-lo)*F(.5)
        for i in np.flatnonzero(close.all(axis=1)):
            body = self.bodies[i]
            for x, y, r in body.circles:
                if r + radius - _length(xy-(x, y)) >= F(.1):
                    return True
            if any(_rect_contact((*xy, radius), rect)[0] >= F(.1) for rect in body.boxes):
                return True
        return False


def _side_zone(edge, segment, outward, sites, zone_at):
    mid = (segment[0]+segment[1])*F(.5)
    for cell in edge.cells:
        if _dot(sites[cell]-mid, outward) >= 0:
            return zone_at(sites[cell])
    return None


def _neighbor(k, vertex, xy, normal, adjacent, corners, blocked):
    """+FAB050. Select an adjoining road first, then its closest corner."""
    directions = adjacent[vertex]
    axis = directions[k]
    score, best = F(0), None
    for other, direction in directions.items():
        if k == other:
            continue
        dot = _dot(direction, axis)
        value = dot + F(3) if _dot(direction, normal) > 0 else F(1)-dot
        if value > score:
            score, best = value, other
    if best is None or best <= k:
        return
    diff = corners[best]-xy
    i = int(np.argmin(diff[:, 0]*diff[:, 0] + diff[:, 1]*diff[:, 1]))
    if not blocked[best, i//2]:
        return corners[best, i]


def _segments(routes, widths, usable, intersections, zone_at):
    """+FAE300, +FAFA20, +FB0500. Produce only roads eligible for markings."""
    sites = np.asarray(routes.sites, F)
    corners = np.zeros((len(widths), 4, 2), F)
    blocked = np.ones((len(widths), 2), bool)
    adjacent = {}
    edges = []
    for i, junction in intersections.items():
        ids = (k for k in routes.vertex_edges[i][:16] if k in usable)
        adjacent[i] = dict(zip(ids, junction.directions, strict=True))
    for k in usable:
        edge = routes.edges[k]
        i, j = edge.vertices
        if i not in intersections or j not in intersections:
            continue
        a = intersections[i].toward(np.asarray(edge.points[1], F))
        b = intersections[j].toward(np.asarray(edge.points[0], F))
        n = _right(_unit(b-a))*(widths[k]*F(.5))
        corners[k] = (a-n, b-n, a+n, b+n)
        blocked[k] = False
        if len(adjacent[i]) >= 2 and len(adjacent[j]) >= 2:
            edges.append((k, a, b))
    for k, a, b in edges:
        edge = routes.edges[k]
        i, j = edge.vertices
        c = corners[k].reshape(2, 2, 2)
        length = _length(c[0, 1]-c[0, 0])
        if not length:
            continue
        n = _right(c[0, 1]-c[0, 0])/length
        for side, outward in enumerate((-n, n)):
            first = _neighbor(k, i, c[side, 0], outward, adjacent, corners, blocked)
            last = _neighbor(k, j, c[side, 1], outward, adjacent, corners, blocked)
            if first is None or last is None:
                continue
            # Both tests use the first side's endpoints, including +FB0096.
            span = _length(first-last)
            detour = (_length(first-c[0, 0]) + length) + _length(last-c[0, 1])
            if widths[k]*F(.5) > length or detour > span+span:
                blocked[k, side] = True
        if blocked[k].any():
            continue
        left = _side_zone(edge, c[0], -n, sites, zone_at)
        right = _side_zone(edge, c[1], n, sites, zone_at)
        if left and right and left.u8(0x170) & 2 and right.u8(0x170) & 2:
            yield k, a, b, n, right


def _crossing(rng, length, limit, width, count, spacing, start):
    """+FB0E81. Slide a single random crossing out of a light pole interval."""
    low = limit/length
    high = F(1)-low
    t = rng.fraction()
    t = (F(1)-t)*low + t*high
    if count <= 0:
        return t
    slot = float((t*length-start)/spacing + F(1))
    if slot >= count:
        return t
    before = F((slot-math.floor(slot))*float(spacing))
    after = F((math.ceil(slot)-slot)*float(spacing))
    half = width*F(.5)
    if after > before and before < half:
        other = t + (half-before)/length
        return other if other <= high else t-(half+before)/length
    if after < half:
        other = t - (half-after)/length
        return other if other >= low else t+(half+after)/length
    return t


def _furniture(a, b, z0, z1, n, width, zone, center, radius, obstacles, rng):
    """+FB0949. Use the positive-normal side's zone for both traffic directions."""
    delta = b-a
    length = _length(delta)
    if not length:
        return
    direction = delta/length
    side = n*(width*F(.5))
    road = np.array((*delta, z1-z0), F)
    spacing, inset = F(zone.f32(0x278)), F(zone.f32(0x27c))
    if spacing <= 0:
        raise ValueError("Invalid city street light spacing")
    count = math.ceil(float((length-(inset+inset))/spacing))
    start = (length-F(count-1)*spacing)*F(.5)
    for slot in range(count):
        distance = F(slot)*spacing + start
        t = distance/length
        sign = F(1) if slot & 1 else F(-1)
        pole = (a+direction*distance) + sign*(side-n*(F(zone.f32(0x228))*F(.25)))
        if (_length(pole-center)-radius <= F(zone.f32(0x280)) and not obstacles.hit(pole, F(1))
                and zone.u64(0x270)):
            z = (F(1)-t)*z0 + t*z1
            pose = _pose(direction, _unit(side*sign), (0, 0, 1), pole, z, center)
            yield _Placement("street_light", zone.u64(0x270), pose)
    if length > F(zone.f32(0x29c)):
        size = F(zone.f32(0x290))
        t = _crossing(rng, length, F(zone.f32(0x2a0)), size, count, spacing, start)
        point = a*(F(1)-t)+b*t
        z = (F(1)-t)*z0+t*z1
        yield _transverse("crossing", zone.u64(0x288), point+side, point-side, z, road, side,
                          center, size, F(.031))
    if length > F(zone.f32(0x260)):
        size = F(zone.f32(0x294))
        offset = F(zone.f32(0x268))
        t = offset/length
        for point, endpoint, z in ((a+direction*offset, -side, (F(1)-t)*z0+t*z1),
                                   (b-direction*offset, side, (F(1)-t)*z1+t*z0)):
            yield _transverse("lane_mark", zone.u64(0x248), point, point+endpoint, z, road, side,
                              center, size, F(.0295))
        offset = F(zone.f32(0x264))
        t = offset/length
        a = a+direction*offset
        b = b-direction*offset
        # +FB1468 writes the first interpolation back before +FB16BC
        # samples it again at the opposite end.
        z0 = (F(1)-t)*z0+t*z1
        z1 = (F(1)-t)*z1+t*z0
        half = _length(side)
        toward = half*_unit(side)
        for point, z, sign in ((a, z0, F(-1)), (b, z1, F(1))):
            if _length(point-center)-radius >= F(zone.f32(0x258)) or obstacles.hit(point, half):
                continue
            yield _transverse("stop_line", zone.u64(0x240), point+side, point-side, z, road, side,
                              center, size, F(.0305))
            pose = _pose(_unit(side*sign), _unit(delta*sign), (0, 0, 1), point+toward*sign, z, center)
            yield _Placement("traffic_light", zone.u64(0x250), pose)
    yield _longitudinal("center_line", zone.u64(0x238), a, b, z0, z1, center, F(zone.f32(0x298)), F(.03))


def road_placements(config, fields, row, routes, heights, quarter=None):
    """Compute the two placement streams without reading models or game archives.

    All terrain probes have already been taken in op 167. The optional
    quarter field can be discarded before starting this pass.
    """
    if 168 not in flatten_passes(config.region(fields)):
        return [], dict(enabled=False, counts={})
    params = row["parameters"]
    if params["map_type"] != 2 or params["world"] != 2048:
        raise ValueError("Expected the structured city recipe")
    center = F(params["world"])*F(.5)
    radius = center*F(params["boundary_fraction"])
    rng = _Stream(row["seed"], "flatten_city_roads")
    widths, usable, intersections, z, zone_at = _road_graph(config, row, routes, heights)
    obstacles = _Obstacles(config, row)
    models = list(_curbs(routes, widths, heights, zone_at, center))
    lights = []
    for k, a, b, n, zone in _segments(routes, widths, usable, intersections, zone_at):
        i, j = routes.edges[k].vertices
        for p in _furniture(a, b, z[i], z[j], n, widths[k], zone, center, radius, obstacles, rng):
            if p.key:
                (lights if p.role in ("traffic_light", "street_light") else models).append(p)
    # The first allocation is for 0x70-byte curb and marking records. The
    # 0x48-byte light records are stored in their own array, in encounter order.
    placements = []
    rejected = Counter()
    for p in models + lights:
        if not p.key:
            rejected["missing_template"] += 1
        elif not np.isfinite(p.pose).all() or (p.corners is not None and not np.isfinite(p.corners).all()):
            raise ValueError("Invalid city road transform")
        elif not np.all(np.any(p.pose[:3, :3], axis=1)):
            rejected["degenerate"] += 1
        else:
            placements.append(p)
    report = dict(enabled=True, verified=False, counts=dict(Counter(p.role for p in placements)),
                  skipped=dict(rejected), draws=rng.draws, end_state=rng.state,
                  limitations=["no_native_road_comparison", "short_road_filter_unverified",
                               "road_light_boundary_unverified", "marking_terrain_damage_mask_missing"])
    return placements, report


def _prefab(p):
    # Build 25480438 has two traffic light prefabs, two direct street light
    # units and a single authored street light prefab in the urban zones.
    return p.role == "traffic_light" or (p.role == "street_light" and p.key == _TINY_POLE)


def city_models(config, fields, row, routes, heights, quarter, settings, *, first_id=1):
    """Expand op 168 placements into level-zero scene units, after op 109 culling."""
    placements, report = road_placements(config, fields, row, routes, heights, quarter)
    if not placements:
        return [], report
    overrides = _planet_overrides(config, fields)
    keys = {f"0x{p.key:016x}" for p in placements if _prefab(p)}
    external = _external([[(None, None, k) for k in keys]], settings, overrides["prefab"])
    stream = _Choices(row["seed"])
    result = []

    def add(p, resource, pose, source=0):
        key = overrides["unit"].get(resource, resource)
        entry = dict(id=first_id+len(result), hash=f"0x{key:016x}", level=0, terrains=0,
                     pose=pose.ravel().tolist(), unit_id=f"0x{source:016x}", city_model=p.role)
        if p.corners is not None:
            entry["curb_corners"] = p.corners.tolist()
        result.append(entry)
        return entry

    for p in placements:
        if not _prefab(p):
            add(p, p.key, p.pose)
            continue
        units, trees = [], []
        _expand(stream, *external[f"0x{p.key:016x}"], external, p.pose, None, units, trees)
        if trees or any(u.align for u in units):
            raise ValueError("Unexpected road prefab alignment or vegetation")
        for u in units:
            item = add(p, u.resource, u.pose, u.source)
            item["source_index"] = u.index
            if u.prefab_source:
                item["prefab_hash"], item["prefab_offset"], _, index = u.prefab_source
                if index != u.index:
                    item["prefab_authored_index"] = index
    resources = {int(p["hash"], 16) for p in result}
    metadata = _models(resources, settings, allow_missing=True)
    for unit in result:
        key = int(unit["hash"], 16)
        unit["nodes"], unit["meshes"] = metadata.get(key, (0, 0))
        if key not in metadata:
            unit["missing_model"] = True
    if stream.draws:
        report["limitations"].append("road_prefab_random_stream_unverified")
    report.update(units=len(result), prefab_draws=stream.draws, resources=len(resources),
                  missing_models=sorted(f"0x{k:016x}" for k in resources-metadata.keys()))
    return result, report
