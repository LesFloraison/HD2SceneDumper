"""Clip fine Voronoi cells to the generated route polygons for op 3."""
import math

import numpy as np
from numpy import float32 as f32

from generation_voronoi import Diagram, Edge, clipped_rings
from generation_voronoi_regions import _contains
from generation_voronoi_segments import height_polygon, order_edges


def _cross(a, b, c, d):
    """+F248D0 intersection of two finite segments with a 10 cm margin."""
    x0, y0 = a
    x1, y1 = b
    x2, y2 = c
    x3, y3 = d
    u, v = x0 - x1, y0 - y1
    r, s = x2 - x3, y2 - y3
    den = u*s - v*r
    if not den:
        return None
    f = x0*y1 - y0*x1
    g = x2*y3 - y2*x3
    x, y = (r*f - u*g) / den, (s*f - v*g) / den
    margin = f32(.1)
    for p, q in ((a, b), (c, d)):
        if not (min(p[0], q[0]) <= x + margin and x - margin <= max(p[0], q[0])
                and min(p[1], q[1]) <= y + margin and y - margin <= max(p[1], q[1])):
            return None
    return x, y


def _cut(a, b, sides):
    boundary = None
    for i, (ends, chain) in enumerate(sides):
        cross = _cross(a, b, *ends)
        if cross is not None:
            boundary = i, cross
            for j in range(1, len(chain)):
                if (hit := _cross(a, b, chain[j], chain[j - 1])) is not None:
                    return i, hit
    for i, (_, chain) in enumerate(sides):
        for j in range(1, len(chain)):
            if (hit := _cross(a, b, chain[j], chain[j - 1])) is not None:
                return i, hit
    return boundary


def _close(routes, order, cuts):
    if len(cuts) < 2:
        return []
    (a, start), (b, end) = cuts[:2]
    if a == b:
        return [(start, end)]
    paths = []
    for step in (1, -1):
        i = a
        run = [start]
        while i != b:
            j = (i + step) % len(order)
            shared = set(routes.edges[order[i]].vertices) & set(routes.edges[order[j]].vertices)
            if not shared:
                break
            run.append(routes.vertices[min(shared)])
            i = j
        else:
            if sum(map(math.dist, run[1:-1], run[2:])) <= 50:
                paths.append(run + [end])
    if not paths:
        return []
    path = min(paths, key=len)
    return list(zip(path, path[1:]))


def fine_mesh(routes, paths, samples):
    """Return a Diagram with all fine cells in Poisson order and welded vertices."""
    all_sites = [p for points in samples for p in points]
    graph = Diagram(all_sites, [], [], [[] for _ in all_sites], [])
    buckets = {}

    def vertex(p):
        x, y = p = tuple(map(float, p))
        nearest = .1
        match = None
        for u in range(int(10*x)-1, int(10*x)+2):
            for v in range(int(10*y)-1, int(10*y)+2):
                for j in buckets.get((u, v), ()):
                    distance = math.dist(p, graph.vertices[j])
                    if distance < nearest:
                        nearest, match = distance, j
        if match is not None:
            return match
        index = len(graph.vertices)
        graph.vertices.append(p)
        graph.vertex_edges.append([])
        buckets.setdefault((int(x*10), int(y*10)), []).append(index)
        return index

    def append(i, j, p, q, reverse=False):
        edge = len(graph.edges)
        u, v = (vertex(q), vertex(p)) if reverse else (vertex(p), vertex(q))
        graph.edges.append(Edge((u, v), (i, j), (p, q)))
        graph.cells[i].append(edge)
        if j >= 0:
            graph.cells[j].append(edge)
        graph.vertex_edges[u].append(edge)
        graph.vertex_edges[v].append(edge)

    offset = 0
    for route, points in enumerate(samples):
        if not points:
            continue
        order = order_edges(routes, routes.cells[route])
        sides = [(np.asarray(routes.edges[e].points, f32), np.asarray(paths.get(e, ()), f32))
                 for e in order]
        polygon = height_polygon(routes, route, paths)
        x, y = zip(*polygon)
        rectangle = (min(x), min(y), max(x), max(y))
        indices = sorted(range(len(points)), key=lambda k: (points[k][1], points[k][0]))
        rings = list(clipped_rings([points[k] for k in indices], rectangle))
        ends = np.asarray([p for ring in rings for _, _, a, b in ring for p in (a, b)], f32)
        if not len(ends):
            offset += len(points)
            continue
        inside = iter(_contains(polygon, *ends.T))
        for i, ring in enumerate(rings):
            cuts = []
            for _, j, p, q in ring:
                a, b = next(inside), next(inside)
                if not (a or b) or math.dist(p, q) < .1:
                    continue
                if a != b:
                    hit = _cut(p, q, sides)
                    if hit is not None:
                        ex, ey = hit[1]
                        hit = hit[0], (min(rectangle[2], max(rectangle[0], ex)),
                                       min(rectangle[3], max(rectangle[1], ey)))
                        cuts.append(hit)
                        if a:
                            q = hit[1]
                        else:
                            p = hit[1]
                if (j < 0 or i < j) and math.dist(p, q) >= .1:
                    append(offset + indices[i], offset + indices[j] if j >= 0 else -1, p, q)
            caps = _close(routes, order, cuts)
            for p, q in caps:
                append(offset + indices[i], -1, p, q, len(caps) > 1)
        offset += len(points)
    return graph
