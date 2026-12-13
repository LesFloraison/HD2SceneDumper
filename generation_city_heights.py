"""Build 25480438. Structured road junctions and city terrain draw inputs.

The first quarter-resolution readback supplies all height probes. The
post-water draws use the structured diagram and the final stamp placements.
"""
from dataclasses import dataclass
import math
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

import numpy as np
from numpy import float32 as F

from generation_clusters import variant
from generation_height_stamp import _range
from generation_math import TAU, cos_approx, sin_approx
from generation_stamps import bounds
from generation_subregion_stamps import _Cell, _CornerField


# +C2279B, +C23BC6 and +C2471A. Both the city and the factory prepare
# junction heights before the stamps. Only the city paints the cell fans.
_CITY = 0x91cbd389d8da645d
_FACTORY = 0x035dca4e7ccd7b95
_PATTERN = 0x9924738af17b9252


def flatten_passes(region):
    """Return the draw order between water correction and the second readback."""
    key = region.u64(0)
    if key == _CITY:
        return 169, 170, 168
    if key == _FACTORY:
        return (170,)
    if key == _PATTERN:
        return ()
    raise ValueError("Unknown structured region recipe")


def _curve(zone, offset, delta):
    """+FA8F10. A three-knot piecewise linear function of cell relief."""
    middle, value = F(zone.f32(offset+8)), F(zone.f32(offset+12))
    end = offset if delta <= middle else offset+16
    span = F(zone.f32(end))-middle
    if abs(span) > F(1e-6):
        t = min(F(1), max(F(0), (delta-middle)/span))
        value = t*F(zone.f32(end+4)) + (F(1)-t)*value
    return max(F(0), value)


def _midpoints(quarter, xy, radius):
    lo, hi = _range(quarter, xy, F(radius))
    return lo*F(.5) + hi*F(.5)


def _junctions(routes, groups, widths, quarter, threshold):
    """+FA9FB0..+FAA17F. The second loop updates shared endpoints in place."""
    heights = _midpoints(quarter, routes.vertices, 2)
    for i, links in enumerate(routes.vertex_edges):
        if any(groups[k] == 1 for e in links[:16] for k in routes.edges[e].cells if k >= 0):
            heights[i] = 0
    for edge, width in zip(routes.edges, widths, strict=True):
        a, b = edge.vertices
        if a == b or min(edge.cells) < 0 or not width:
            continue
        dx, dy = np.subtract(*edge.points, dtype=F)
        if np.sqrt(dx*dx + dy*dy) < threshold:
            heights[a] = heights[b] = heights[a]*F(.5) + heights[b]*F(.5)
    return heights


def _ring_edges(routes, cell):
    """+F9B730. Connect the original edge endpoints and use clockwise winding."""
    links = routes.cells[cell]
    if not 1 <= len(links) <= 16:
        raise ValueError("Invalid city cell edge count")
    indices = list(routes.edges[links[0]].vertices)
    ordered = [links[0]]
    pending = list(links[1:])
    while pending:
        before = len(pending)
        i = 0
        while i < len(pending):
            a, b = routes.edges[pending[i]].vertices
            if indices[-1] in (a, b):
                indices.extend((indices[-1], b if indices[-1] == a else a))
                ordered.append(pending[i])
                pending[i] = pending[-1]
                pending.pop()
            i += 1
        if before == len(pending):
            raise ValueError("Disconnected city cell boundary")
    a, b = np.asarray([routes.vertices[i] for i in indices[:2]], F) - np.asarray(routes.sites[cell], F)
    if b[0]*a[1] - b[1]*a[0] < 0:
        indices.reverse()
        ordered.reverse()
    # Native storage repeats the shared endpoint. Dropping the resulting
    # zero-area triangles preserves the traversal order of real faces.
    return np.asarray(indices, np.intp).reshape(-1, 2), ordered


def _ring(routes, cell):
    return _ring_edges(routes, cell)[0]


def _clip_lot(poly, anchor, normal):
    """+F9A690. Interpolate a crossing from its outside endpoint."""
    eps = F(1e-6)
    delta = poly-anchor
    distance = delta[:, 0]*normal[0] + delta[:, 1]*normal[1]
    outside = distance < eps
    result = []
    for i in range(len(poly)):
        j = (i+1) % len(poly)
        if outside[i] != outside[j]:
            a, b = (i, j) if outside[i] else (j, i)
            d = poly[b]-poly[a]
            denom = d[0]*normal[0] + d[1]*normal[1]
            t = -distance[a]/denom if denom else F(1)
            result.append(poly[a] + d*t)
        if not outside[j]:
            result.append(poly[j])
    if not result:
        return np.empty((0, 2), F)
    # Only adjacent pairs in the original output are tested. The first
    # and last point are not compared, even for a closed polygon.
    result = np.asarray(result, F)
    keep = np.any(abs(result[1:]-result[:-1]) > eps, axis=1)
    return result[np.r_[True, keep]]


def lot_polygon(routes, cell, widths, margin):
    """Op 167. Return the expanded buildable polygon and its pre-expansion area."""
    indices, ordered = _ring_edges(routes, cell)
    points = np.asarray([routes.vertices[v] for v in indices.flat], F).reshape(-1, 2, 2)
    poly = points[:, 0]
    # +F9BA90. A deleted road removes both the half-width and the
    # clearance. Its original line is still used as a clipping plane.
    for (a, b), k in zip(points, ordered, strict=True):
        w = F(widths[k])
        offset = w*F(.5) + F(margin) if w else F(0)
        x, y = b-a
        length = np.sqrt(y*y + x*x)
        normal = np.array((y, -x), F)/length if length >= F(.0001) else np.zeros(2, F)
        poly = _clip_lot(poly, a+offset*normal, normal)
        if not len(poly):
            return poly, F(0)
    # +F9BF20..+F9C0AA. The center is the mean of the vertices, and
    # both the mean and the shoelace area use ordered float additions.
    center = np.cumsum(poly, axis=0)[-1]/F(len(poly))
    x, y = poly.T
    twice_area = np.cumsum(x*np.roll(y, -1) - y*np.roll(x, -1))[-1]
    return (poly-center)*F(1.00001) + center, abs(twice_area)*F(.5)


@dataclass
class CityHeights:
    junctions: np.ndarray
    centers: np.ndarray
    parameters: np.ndarray
    regions: dict
    corners: _CornerField
    labels: list


def city_heights(config, fields, row, grid, routes, quarter):
    """Op 167 and op 169 inputs. Each region vertex is (world x, y, z, mask)."""
    params = row["parameters"]
    passes = flatten_passes(config.region(fields))
    if params["map_type"] != 2 or params["world"] != 2048 or not passes:
        raise ValueError("Expected a city or factory with a junction height pass")
    quarter = np.asarray(quarter)
    if quarter.shape != (1024, 1024) or quarter.dtype != F or not np.isfinite(quarter).all():
        raise ValueError("Expected a 1024 squared R32 intermediate height field")
    cells, groups = row["final_cell_types"], row["final_height_groups"]
    owners = row["route_owners"]
    # Op 173 has already removed edges through mission locations.
    widths = row["road_widths"]
    zones = config.records("zone_data")
    n = len(routes.sites)
    if (not n or len(cells) != n or len(groups) != n or len(owners) != len(grid.vertices)
            or not len(owners) or min(owners) < 0 or max(owners) >= n
            or len(widths) != len(routes.edges) or not np.isfinite(widths).all() or np.any(np.asarray(widths) < 0)
            or min(cells) < 1 or max(cells) > len(zones)):
        raise ValueError("Inconsistent city route data")
    labels = [cells[i] for i in owners]
    threshold = max(F(5), *(F(zones[k-1].f32(0x1a0)) for k in set(labels)))
    heights = _junctions(routes, groups, widths, quarter, threshold)
    centers = np.zeros(n, F)
    parameters = np.zeros((n, 3), F)
    regions = {}
    # Op 167 reads the route's own zone. The later draws recheck the zone
    # at the nearest regular-grid corner, which may differ at the fringe.
    corners = _CornerField(grid, np.zeros(len(labels), F), params["world"])
    xy = np.asarray(routes.vertices, F)
    for i, (site, links, kind) in enumerate(zip(routes.sites, routes.cells, cells, strict=True)):
        if not links:
            continue
        zone = zones[kind-1]
        if zone.u8(0x170) & 2:
            z = heights[[v for e in links for v in routes.edges[e].vertices]]
            lo, hi = z.min(), z.max()
            parameters[i] = [_curve(zone, at, hi-lo) for at in (0x1b8, 0x1d0, 0x1e8)]
            centers[i] = (lo*F(.5) + hi*F(.5) if zone.u8(0x1a5) & 1
                          else _midpoints(quarter, [site], 10)[0])
        drawn = zones[labels[corners._nearest(*map(F, site))]-1]
        if not drawn.u8(0x170) & 2:
            continue
        indices = _ring(routes, i)
        fan = np.ones((len(indices), 3, 4), F)
        fan[:, 0] = *site, centers[i], drawn.u8(0x1a5) & 1
        fan[:, 1:, :2] = xy[indices]
        fan[:, 1:, 2] = heights[indices]
        regions[i] = fan
    return CityHeights(heights, centers, parameters, regions, corners, labels)


def fan_height(fan, point):
    """+F99130. Float dot products, double determinant, float interpolation."""
    p = np.asarray(point, F)
    center = fan[0, 0, :3]
    d = p-center[:2]
    for _, a, b in fan:
        x, y = a[:2]-center[:2], b[:2]-center[:2]
        xx, yy, xy = float(x@x), float(y@y), float(x@y)
        dx, dy = float(d@x), float(d@y)
        denom = xx*yy - xy*xy
        if denom == 0:
            continue
        u = (yy*dx - xy*dy)/denom
        v = (xx*dy - xy*dx)/denom
        if -.001 <= u <= 1.001 and -.001 <= v <= 1.001 and u+v <= 1.002:
            return (a[2]-center[2])*F(u) + (b[2]-center[2])*F(v) + center[2]
    return center[2]


def stamp_targets(region, heights, routes, boxes, paths, quarter, poses):
    """Ops 172/170. Yield (cell, pose index, metres) in cell-major order.

    The location pass writes every hit, so later matches take precedence.
    Terrain stamp eligibility and footprint geometry are separate inputs.
    """
    factory = region.u32(0x678) == 2
    points = [(F(p["x"]), F(p["y"])) for p in poses]
    for i, fan in heights.regions.items():
        cell = _Cell(i, routes, boxes[i], paths, None, map_type=2)
        for j, xy in enumerate(points):
            if cell.contains(*xy):
                target = _midpoints(quarter, [xy], 1)[0] if factory else fan_height(fan, xy)
                yield i, j, target


def _targets(region, row, routes, heights, quarter, poses):
    paths = {int(k): v for k, v in row["road_segments"].items()}
    return stamp_targets(region, heights, routes, row["route_bounds"], paths, quarter, poses)


def location_targets(config, fields, row, routes, heights, quarter):
    """Op 172. Map location_stamps indices to their last assigned height in metres."""
    hits = _targets(config.region(fields), row, routes, heights, quarter, row["location_stamps"])
    return {i: float(z) for _, i, z in hits}


def stamp_triangles(pose, stamp, height, weight, skirt, divisions):
    """+FB5EE0. A constant inner rectangle, four skirts and rounded corners."""
    x, y, yaw = (F(pose[key]) for key in ("x", "y", "yaw"))
    # +C4 is the local Y dimension and +C8 is X. A zero in either
    # dimension requests the zero-yaw bounds of the authored stamp.
    h, w = map(F, pose.get("city_size", (0, 0)))
    if not h or not w:
        left, bottom, right, top = map(F, bounds(stamp, 0, 0, 0))
        w, h = right-left, top-bottom
    if (not np.isfinite((x, y, yaw, h, w, height, weight, skirt)).all() or
            min(w, h) <= 0 or skirt < 0 or not 0 <= divisions <= 255):
        raise ValueError("Invalid city stamp geometry")
    c, s = F(math.cos(yaw)), F(math.sin(yaw))
    u = np.array((c, s), F)
    v = np.array((-s, c), F)
    origin = np.array((x, y), F)
    width, depth = w*F(.5), h*F(.5)
    a, b = u*width, v*depth
    outer_a, outer_b = u*(width+skirt), v*(depth+skirt)
    points = np.array([origin-a-b, origin+a-b, origin+a+b, origin-a+b,
                       origin-a-outer_b, origin+a-outer_b, origin+outer_a-b, origin+outer_a+b,
                       origin+a+outer_b, origin-a+outer_b, origin-outer_a+b, origin-outer_a-b], F)
    # +FACC50 always splits a quad at the first-to-third diagonal.
    quads = np.array([(0,1,2,3), (4,5,1,0), (1,6,7,2), (3,2,8,9), (11,0,3,10)])
    indices = quads[:, (0,1,2,0,2,3)].reshape(-1, 3)
    count = max(1, divisions)
    result = np.zeros((10+4*count, 3, 4), F)
    result[:, :, 2] = height
    result[:10, :, :2] = points[indices]
    result[:10, :, 3] = np.where(indices < 4, F(weight), F(0))
    if skirt == 0:
        return result[:2]
    # +FB5AA0 subdivides the chord, then projects the interpolated
    # points to the linearly varying radius. It does not step by angle.
    t = (np.arange(1, count+1, dtype=F)/F(count))[:, None]
    for i, (start, end) in enumerate(((11,4), (5,6), (7,8), (9,10))):
        center, first, last = points[i], points[start], points[end]
        arc = result[10+i*count:10+(i+1)*count]
        arc[:, 0, :2] = center
        arc[:, 0, 3] = weight
        arc[0, 1, :2] = first
        if count == 1:
            arc[0, 2, :2] = last
            continue
        delta = first+(last-first)*t-center
        start_r, end_r = (np.sqrt(np.sum((p-center)**2)) for p in (first, last))
        radius = (F(1)-t)*start_r + t*end_r
        length = np.sqrt((delta*delta).sum(axis=1, keepdims=True))
        delta *= np.divide(radius, length, out=np.zeros_like(radius), where=length != 0)
        arc[:, 2, :2] = center+delta
        arc[1:, 1, :2] = arc[:-1, 2, :2]
    return result


def _location_weights(config, row):
    satellites = {g.u32(0): g.array(8, 0x1e8) for g in config.records("satellite_groups")}
    locations = (loc for loc in row["locations"] if int(loc["stamp_id"], 16))
    result = []
    for loc, pose in zip(locations, row["location_stamps"], strict=True):
        if loc["stamp_id"] != pose["stamp_id"]:
            raise ValueError("Mismatched city location and stamp lists")
        group = loc["group"]
        rec = (satellites[group][loc["variant"]] if group in satellites else
               variant(config, SimpleNamespace(**loc)))
        # +FB6B65 explicitly bypasses the StampInfo flag for locations.
        result.append(F(rec.f32(0x58)))
    return result


@dataclass
class _Intersection:
    center: np.ndarray
    directions: np.ndarray
    radius: F
    shoulder: F

    def toward(self, target):
        """+FB5410. Select the first direction with maximum dot product."""
        x, y = target-self.center
        scores = self.directions[:, 0]*x + self.directions[:, 1]*y
        return self.center + self.directions[np.argmax(scores)]*self.radius


def _intersection_triangles(junction, z, circle):
    """+FADA90, +FADF50. Twenty equal angle steps, with one fading ring."""
    r = junction.radius + junction.shoulder
    offsets = circle*(np.sqrt(r)*r*F(.5))
    inner = junction.center + offsets
    outer = junction.center + (offsets + offsets)
    v = np.ones((20, 5, 4), F)
    v[:, :, 2] = z
    v[:, 0, :2] = junction.center
    v[:, 1, :2], v[:, 2, :2] = inner[:-1], inner[1:]
    v[:, 3, :2], v[:, 4, :2] = outer[:-1], outer[1:]
    v[:, 3:, 3] = 0
    return v[:, (0, 1, 2, 1, 3, 4, 1, 4, 2)].reshape(-1, 3, 4)


def _road_strip(edge, half, intersections, z, routes, heights, zone_at):
    """+FAE300. Two triangles each for the road, both shoulders and both fades."""
    i, j = edge.vertices
    first, last = intersections[i], intersections[j]
    a = first.toward(np.asarray(edge.points[1], F))
    b = last.toward(np.asarray(edge.points[0], F))
    dx, dy = b-a
    x, y = last.center-first.center
    # The junction footprints can meet or cross on short links.
    if dx*x + dy*y <= 0:
        return
    normal = np.array((dy, -dx), F)/np.sqrt(dx*dx + dy*dy)
    shoulders, fades = np.zeros((2, 2), F)
    drop = F(0)
    for cell in edge.cells:
        site = np.asarray(routes.sites[cell], F)
        zone = zone_at(site)
        x, y = site-a
        side = int(normal[0]*x + normal[1]*y >= 0)
        fades[side] = heights.parameters[cell, 0]
        if zone.u8(0x170) & 2:
            shoulders[side] = F(zone.f32(0x228))*F(.5)
            drop = min(drop, F(zone.f32(0x2a4)))
        else:
            shoulders[side] = 0
    inner = normal*half
    mid = inner + shoulders[:, None]*normal
    outer = mid + fades[:, None]*normal
    v = np.ones((12, 4), F)
    v[:, :2] = (a-inner, b-inner, a+inner, b+inner,
                a-mid[0], b-mid[0], a+mid[1], b+mid[1],
                a-outer[0], b-outer[0], a+outer[1], b+outer[1])
    v[0::2, 2], v[1::2, 2] = z[i], z[j]
    v[4:, 2] -= drop
    v[8:, 3] = 0
    indices = [[0, 1, 2], [2, 1, 3], [4, 5, 0], [0, 5, 1], [2, 3, 6], [6, 3, 7],
               [8, 9, 4], [4, 9, 5], [6, 7, 10], [10, 7, 11]]
    return v[indices]


def _road_graph(config, row, routes, heights):
    """Shared op 168 junction data before either road drawing or asset generation."""
    zones = config.records("zone_data")

    def zone_at(point):
        return zones[heights.labels[heights.corners._nearest(*point)]-1]

    widths = np.asarray(row["road_widths"], F)
    usable = {k for k, (edge, width) in enumerate(zip(routes.edges, widths, strict=True))
              if width and min(edge.cells) >= 0 and edge.vertices[0] != edge.vertices[1]}
    z = np.zeros(len(routes.vertices), F)
    intersections = {}
    threshold = F(0)
    # +FAD130. A disabled junction starts at zero, even when the earlier
    # height pass assigned the corresponding vertex a nonzero value.
    vertices = np.asarray(routes.vertices, F)
    for i, (center, links, flags) in enumerate(zip(vertices, routes.vertex_edges,
                                                   row["vertex_flags"], strict=True)):
        zone = zone_at(center)
        if not (flags & 2 and zone.u8(0x170) & 2):
            continue
        threshold = max(threshold, F(zone.f32(0x1a0)))
        z[i] = heights.junctions[i]
        directions = []
        radius = F(0)
        for k in links[:16]:
            if k not in usable:
                continue
            u, v = np.asarray(routes.edges[k].points, F) - center
            d = u if u@u > v@v else v
            length = np.sqrt(d[0]*d[0] + d[1]*d[1])
            if not length:
                raise ValueError("Zero length city road")
            directions.append(d*(F(1)/length))
            radius = max(radius, widths[k]*F(.5))
        if directions:
            intersections[i] = _Intersection(center, np.asarray(directions), radius, F(zone.f32(0x228))*F(.5))
    # +FAD450 repeats the short-link leveling after the zone/flag test.
    for k in sorted(usable):
        edge = routes.edges[k]
        dx, dy = np.subtract(*edge.points, dtype=F)
        if np.sqrt(dx*dx + dy*dy) < threshold:
            i, j = edge.vertices
            z[i] = z[j] = (z[i]+z[j])*F(.5)
    return widths, sorted(usable), intersections, z, zone_at


def road_draws(config, row, routes, heights):
    """Op 168 height draws. The subsequent road asset pass has separate outputs."""
    widths, usable, intersections, z, zone_at = _road_graph(config, row, routes, heights)
    angles = np.arange(21, dtype=F)/F(20)*TAU
    circle = np.array([(cos_approx(t), sin_approx(t)) for t in angles], F)
    for i, junction in intersections.items():
        yield _intersection_triangles(junction, z[i], circle)
    for k in usable:
        edge = routes.edges[k]
        if all(i in intersections for i in edge.vertices):
            triangles = _road_strip(edge, widths[k]*F(.5), intersections, z, routes, heights, zone_at)
            if triangles is not None:
                yield triangles


def city_draws(config, fields, row, routes, heights, quarter):
    """Yield post-water surfaces in recipe order."""
    region = config.region(fields)
    passes = flatten_passes(region)
    if 169 in passes:
        yield from heights.regions.values()
    if 170 not in passes:
        return
    lots = row.get("city_lots", []) + row.get("wall_stamps", [])
    poses = lots + row["location_stamps"]
    weights = [F(p["city_weight"]) for p in lots] + _location_weights(config, row)
    zones = config.records("zone_data")
    for cell, j, target in _targets(region, row, routes, heights, quarter, poses):
        if not weights[j]:
            continue
        p = poses[j]
        # +FB5F39. The stamp center and current route site need not
        # resolve to the same zone. In particular the arc count may differ.
        nearest = heights.corners._nearest(F(p["x"]), F(p["y"]))
        zone = zones[heights.labels[nearest]-1]
        if not zone.u8(0x170) & 2:
            continue
        stamp = config.stamps[int(p["stamp_id"], 16)]
        yield stamp_triangles(p, stamp, target, weights[j], heights.parameters[cell, 1], zone.u8(0x1a4))
    if 168 in passes:
        yield from road_draws(config, row, routes, heights)


def render_city(surface, draws, gpu):
    """Rasterize ordered (x, y, metres, mask) triangles into a copy of the R32 input."""
    base = np.asarray(surface)
    if (base.ndim != 2 or base.shape[0] != base.shape[1] or not 0 < len(base) <= 4096
            or base.dtype != F or not np.isfinite(base).all()):
        raise ValueError("Invalid city base surface")
    geometry = list(draws)
    if not geometry:
        return base.copy()
    vertices = np.concatenate(geometry, axis=0, dtype="<f4")
    if (vertices.ndim != 3 or vertices.shape[1:] != (3, 4)
            or not 0 < 3*len(vertices) <= 4_000_000 or not np.isfinite(vertices).all()):
        raise ValueError("Invalid city draw geometry")
    vertices[..., :2] = vertices[..., :2]*F(1/1024)-F(1)
    payload = b"".join((struct.pack("<II", len(base), 1), base.tobytes(),
                        struct.pack("<I", 3*len(vertices)), vertices.tobytes()))
    result = subprocess.run([str(Path(gpu).resolve(strict=True)), "city"], input=payload,
                            check=True, stdout=subprocess.PIPE)
    return np.frombuffer(result.stdout, dtype="<f4").reshape(base.shape)


def flatten_city(config, fields, row, routes, heights, quarter, surface, gpu):
    """Post-water terrain through the last draw before the second readback."""
    return render_city(surface, city_draws(config, fields, row, routes, heights, quarter), gpu)
