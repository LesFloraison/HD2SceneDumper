"""Independent, bounded Voronoi graphs for the normal HD2 map pipeline.

The half-plane intersection only uses predicted site coordinates. An edge
has two cell IDs (the second is -1 at the square boundary) and two vertex
IDs. Route edge endpoints are rounded before welding, so their individual
points can differ from the stored vertex by a metre.
"""
from dataclasses import dataclass
import math

import numpy as np
from numpy import float32 as f32


Point = tuple[float, float]


@dataclass(frozen=True)
class Edge:
    vertices: tuple[int, int]
    cells: tuple[int, int]
    points: tuple[Point, Point]


@dataclass
class Diagram:
    sites: list[Point]
    vertices: list[Point]
    edges: list[Edge]
    cells: list[list[int]]
    vertex_edges: list[list[int]]

    def neighbors(self, cell: int) -> list[int]:
        """Adjacent cell IDs in the order in which their edges occur."""
        result = []
        for index in self.cells[cell]:
            a, b = self.edges[index].cells
            other = b if a == cell else a
            if other != -1:
                result.append(other)
        return result


def _clip(polygon, site, other, index):
    """Cut against one perpendicular bisector, preserving incoming edge labels."""
    sx, sy = site
    tx, ty = other
    dx, dy = tx - sx, ty - sy
    mx, my = (sx + tx) * .5, (sy + ty) * .5
    ax, ay, _ = polygon[-1]
    da = (ax - mx) * dx + (ay - my) * dy
    result = []
    for bx, by, label in polygon:
        db = (bx - mx) * dx + (by - my) * dy
        if (da > 0) != (db > 0):
            t = da / (da - db)
            result.append((ax + t * (bx - ax), ay + t * (by - ay),
                           label if da <= 0 else index))
        if db <= 0:
            result.append((bx, by, label))
        ax, ay, da = bx, by, db
    return result


def _line(site, other):
    x, y = site
    dx, dy = other - site
    half = f32(.5)
    c = dx * (x + half * dx) + dy * (y + half * dy)
    scale = dx if abs(dx) > abs(dy) else dy
    return dx / scale, dy / scale, c / scale


def _circumcenter(lines, sites, triangle, approximate):
    """+C0FD50. Find the disappearing arc via the cyclic order from +Y."""
    x, y = approximate
    left, middle, right = sorted(triangle, key=lambda i: math.atan2(
        float(sites[i, 0]) - x, float(sites[i, 1]) - y) % math.tau)
    for side in (left, right):
        i, j = sorted((side, middle))
        if (i, j) not in lines:
            lines[i, j] = _line(sites[i], sites[j])
    a, b, c = lines[min(left, middle), max(left, middle)]
    d, e, f = lines[min(right, middle), max(right, middle)]
    den = a*e - b*d
    if not den:
        return f32(x), f32(y)
    return (c*e - b*f) / den, (a*f - c*d) / den


def clipped_rings(points, rectangle):
    """Float32 projected edge endpoints for a Y/X sorted route or fine diagram."""
    lo, bottom, hi, top = rectangle
    frame = [(lo, bottom, -1), (hi, bottom, -1), (hi, top, -1), (lo, top, -1)]
    sites = np.asarray(points, f32)
    polygons, lines = [], {}
    for i, site in enumerate(points):
        polygon = frame
        # Stop when the entire polygon lies closer to i than any remaining site.
        delta = sites - sites[i]
        dist = np.sum(delta*delta, axis=1)
        radius2 = math.inf
        for n in np.argsort(dist):
            j = int(n)
            if j == i:
                continue
            if dist[j] > radius2 * 4.01:
                break
            polygon = _clip(polygon, site, points[j], j)
            radius2 = max((x-site[0])**2 + (y-site[1])**2 for x, y, _ in polygon)
        # On a regular city lattice, four or more sites may share one
        # corner. Clipping against a diagonal can add a zero-length edge
        # on just one of the cells. Remove it before assigning neighbours.
        polygon = [point for k, point in enumerate(polygon)
                   if math.dist(point[:2], polygon[k-1][:2]) >= 1e-7]
        polygons.append(polygon)
        for _, _, j in polygon:
            if j > i:
                lines[i, j] = _line(sites[i], sites[j])
    centers = {}
    for i, polygon in enumerate(polygons):
        ring = []
        first = (math.inf, 0)
        for k, (x, y, j) in enumerate(polygon):
            previous = polygon[k-1]
            if j < 0:
                ring.append((0, -1, tuple(map(f32, previous[:2])), (f32(x), f32(y))))
                continue
            following = polygon[(k+1) % len(polygon)]
            a, b, c = lines[min(i, j), max(i, j)]
            ends = []
            for (u, v), neighbor in ((previous[:2], previous[2]), ((x, y), following[2])):
                if neighbor >= 0:
                    tri = tuple(sorted((i, j, neighbor)))
                    if tri not in centers:
                        centers[tri] = _circumcenter(lines, sites, tri, (u, v))
                    u, v = centers[tri]
                    if a == 1:
                        u = c - b*v
                    else:
                        v = c - a*u
                elif u in (lo, hi) and b:
                    u = f32(u)
                    v = (c - a*u) / b
                elif a:
                    v = f32(v)
                    u = (c - b*v) / a
                ends.append((f32(u), f32(v)))
            p, q = _oriented(*ends, points[min(i, j)], points[max(i, j)])
            angle = math.atan2(float(p[1] + q[1]) * .5 - points[i][1],
                               float(p[0] + q[0]) * .5 - points[i][0]) % math.tau
            first = min(first, (angle, len(ring)))
            ring.append((angle, j, p, q))
        for k, (_, j, p, q) in enumerate(ring):
            if j >= 0:
                continue
            for previous, other in ((True, ring[k-1]), (False, ring[(k+1) % len(ring)])):
                if other[1] < 0:
                    continue
                if previous:
                    p = min(other[2:], key=lambda pt: math.dist(p, pt))
                else:
                    q = min(other[2:], key=lambda pt: math.dist(q, pt))
            ring[k] = 0, -1, p, q
        yield ring[first[1]:] + ring[:first[1]]


def _on_border(point, site, other, lo, hi):
    """Evaluate the normalized bisector at the frame, with native float32 rounding."""
    a, b, c = _line(np.asarray(site, f32), np.asarray(other, f32))
    px, py = map(np.float32, point)
    if px in (lo, hi) and b:
        py = (c - a * px) / b
    elif py in (lo, hi) and a:
        px = (c - b * py) / a
    return float(px), float(py)


def _ring(sites, array, index, lo, hi):
    """Return the cyclic edge order, starting at the first interior edge by angle."""
    site = sites[index]
    sx, sy = site
    polygon = [(lo, lo, -1), (hi, lo, -1), (hi, hi, -1), (lo, hi, -1)]
    delta = array - array[index]
    dist = np.einsum("ij,ij->i", delta, delta)
    count = min(16, len(sites))
    handled = set()
    # If d > 2R then the bisector cannot cut a polygon wholly inside radius R.
    # Expand the neighbourhood near the rim, where the square extends past
    # the original disk. No arbitrary limit on neighbour distance is needed.
    radius2 = math.inf
    while True:
        candidates = np.argpartition(dist, count - 1)[:count]
        for j in sorted(map(int, candidates), key=lambda n: (dist[n], n)):
            if j == index or j in handled or dist[j] > 4 * radius2:
                continue
            polygon = _clip(polygon, site, sites[j], j)
            handled.add(j)
            radius2 = max((x - sx)**2 + (y - sy)**2 for x, y, _ in polygon)
        if count == len(sites) or dist[candidates].max() > 4 * radius2:
            break
        count = min(count * 2, len(sites))
    ring = []
    first = (math.inf, 0)
    for i, (x, y, neighbor) in enumerate(polygon):
        a = polygon[i - 1][:2]
        b = (x, y)
        if math.dist(a, b) < 1e-7:
            continue
        if neighbor >= 0:
            angle = math.atan2((a[1] + y) * .5 - sy, (a[0] + x) * .5 - sx) % math.tau
            first = min(first, (angle, len(ring)))
        ring.append((a, b, neighbor))
    # The two incident edges share exactly the same coordinate, including
    # rounding of the bisector where it intersects the square.
    for i, (a, b, neighbor) in enumerate(ring):
        if neighbor < 0:
            continue
        for point, current in ((a, i - 1), (b, i)):
            if (point[0] in (lo, hi)) == (point[1] in (lo, hi)):
                continue
            p = _on_border(point, sites[min(index, neighbor)], sites[max(index, neighbor)], lo, hi)
            following = (current + 1) % len(ring)
            ring[current] = ring[current][0], p, ring[current][2]
            ring[following] = p, ring[following][1], ring[following][2]
    start = first[1]
    return ring[start:] + ring[:start]


def _oriented(a, b, site, other):
    """Choose the native line parameter direction, independent of cell winding."""
    dx, dy = other[0] - site[0], other[1] - site[1]
    axis = 1 if abs(dx) > abs(dy) or dx == dy else 0
    return (a, b) if a[axis] < b[axis] else (b, a)


def _endpoint(p, routes):
    if routes:
        return tuple(float(math.floor(x + .5)) for x in p)
    return tuple(float(np.float32(x)) for x in p)


def _route_order(site, edge):
    a, b = edge.points
    return math.atan2((a[1] + b[1]) * .5 - site[1], (a[0] + b[0]) * .5 - site[0])


def build_diagram(sites, bounds, *, routes=False) -> Diagram:
    """Construct the grid (op 37) or initial route-cell graph (ops 7 and 18).

    Sites must have passed disk culling already. Their original enumeration
    does not matter. Bounds are (lo, hi) or (lo, hi, cutoff) in metres.
    """
    lo, hi = map(float, bounds[:2])
    if not (0 <= lo < hi <= 65536):
        raise ValueError("Expected finite square bounds in world coordinates")
    points = [(float(np.float32(x)), float(np.float32(y))) for x, y in sites]
    if not points or len(set(points)) != len(points) or not all(
            lo <= x <= hi and lo <= y <= hi for x, y in points):
        raise ValueError("Expected nonempty, distinct sites within the square")
    points.sort(key=lambda p: (p[1], p[0]))
    if routes:
        rings = [[(tuple(map(float, a)), tuple(map(float, b)), j) for _, j, a, b in row]
                 for row in clipped_rings(points, (lo, lo, hi, hi))]
    else:
        array = np.asarray(points, dtype=np.float64)
        rings = [_ring(points, array, i, lo, hi) for i in range(len(points))]
    vertices = []
    lookup = {}
    if not routes:
        # +C12090 builds a linked list by prepending each new corner, starting
        # between the first two edges of each site. +F3FE51 walks that list.
        for ring in rings:
            for _, b, _ in ring:
                lookup.setdefault(_endpoint(b, False), None)
        vertices = list(reversed(lookup))
        lookup = {v: i for i, v in enumerate(vertices)}

    def vertex(point, limit):
        if point in lookup:
            return lookup[point]
        if not routes:
            raise ValueError("Inconsistent Voronoi vertex")
        # +FD0751..+FD0A1D. Weld integer sites at squared distance < 1.21.
        x, y = point
        for candidate in ((x - 1, y), (x, y - 1), (x, y + 1), (x + 1, y)):
            if candidate in lookup and lookup[candidate] < limit:
                return lookup[candidate]
        lookup[point] = len(vertices)
        vertices.append(point)
        return len(vertices) - 1

    edges = []
    cell_map = {}
    seen = set()
    for i, ring in enumerate(rings):
        for a, b, j in ring:
            if j >= 0:
                pair = min(i, j), max(i, j)
                if pair in seen:
                    continue
                seen.add(pair)
                a, b = _oriented(a, b, points[i], points[j])
            a, b = _endpoint(a, routes), _endpoint(b, routes)
            if a == b:
                continue
            # Both nearest-vertex searches precede insertion at +FD0751.
            # A short edge with two new endpoints retains both vertices.
            limit = len(vertices)
            p, q = vertex(a, limit), vertex(b, limit)
            if p == q:
                continue
            cells = []
            for k in (i, j):
                if k >= 0:
                    cell_map.setdefault(k, len(cell_map))
                cells.append(cell_map.get(k, -1))
            edges.append(Edge((p, q), tuple(cells), (a, b)))
    if len(cell_map) != len(points):
        raise ValueError("A Voronoi cell collapsed")
    result = Diagram([points[i] for i in cell_map], vertices, edges,
                     [[] for _ in points], [[] for _ in vertices])
    for i, edge in enumerate(edges):
        for v in edge.vertices:
            result.vertex_edges[v].append(i)
        for c in edge.cells:
            if c != -1:
                result.cells[c].append(i)
    if routes:
        for p, ids in zip(result.sites, result.cells):
            ids.sort(key=lambda i: _route_order(p, edges[i]))
    return result
