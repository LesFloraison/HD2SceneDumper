"""Shared footprint contacts for route attachment and terrain placement, ops 124 and 43."""
import math

import numpy as np

from generation_math import F


class _Rectangle:
    def __init__(self, corners, x, y, yaw):
        # +FCBDA0 builds the local polygon at yaw zero. Unlike bounds(),
        # collision then applies a separate cosf/sinf transform.
        self.x, self.y = x, y
        c, s = self.c, self.s = F(math.cos(yaw)), F(math.sin(yaw))
        self.vertices = tuple((x+(u*c-v*s), y+(u*s+v*c)) for u, v in corners)
        self.planes = []
        self.world_planes = []
        for (u, v), (a, b) in zip(corners, corners[1:] + corners[:1]):
            # box_corners returns the vertices in clockwise order.
            nx, ny = v-b, a-u
            inv = F(1)/np.sqrt(nx*nx + ny*ny)
            nx, ny = nx*inv, ny*inv
            offset = u*nx+v*ny
            self.planes.append((nx, ny, offset))
            self.world_planes.append((nx*c-ny*s, ny*c+nx*s, offset))


def _face_contact(rect, vertices, radius=F(0)):
    """Minimum translation to separate vertices from the rectangle's faces."""
    best = math.inf
    # Project both rounded world positions. Reusing the analytic local
    # offset gives a small false overlap on flush cardinal building lots.
    for (nx, ny, _), (a, b) in zip(rect.world_planes, rect.vertices):
        gap = min(x*nx + y*ny for x, y in vertices) - (a*nx + b*ny)
        if gap >= radius:
            return F(0), F(0), F(0)
        if radius-gap < best:
            best, dx, dy = radius-gap, nx, ny
    return best, dx, dy


def _reference(rect, nx, ny):
    i = next(i for i, normal in enumerate(rect.world_planes) if normal[:2] == (nx, ny))
    # Collision hulls have the opposite winding to the authoring corners.
    return rect.vertices[(i+1) % 4], rect.vertices[i]


def _incident(rect, nx, ny):
    i = min(range(4), key=lambda j: rect.world_planes[j][0]*nx + rect.world_planes[j][1]*ny)
    return rect.vertices[(i+1) % 4], rect.vertices[i]


def _clipped_depth(u, v, p, q, nx, ny):
    """+C0C9B0. Clip an incident edge and measure its first contact."""
    dx, dy = v[0]-u[0], v[1]-u[1]
    if not (dx or dy):
        return None
    inv = F(1)/np.sqrt(dx*dx + dy*dy)
    dx, dy = dx*inv, dy*inv
    for x, y, a, b in ((*u, -dx, -dy), (*v, dx, dy)):
        offset = x*a + y*b
        l = p[0]*a + p[1]*b - offset
        r = q[0]*a + q[1]*b - offset
        if (l < 0 and r < 0) or (l == 0 and r == 0):
            continue
        if l >= 0 and r >= 0:
            return None
        # +C0C850 emits the strictly interior vertex before the
        # intersection, even when the latter is an original endpoint.
        t = l/(l-r)
        intersection = p[0]+t*(q[0]-p[0]), p[1]+t*(q[1]-p[1])
        p, q = (q if l >= 0 else p), intersection
    # Recompute the face normal from the rounded reference endpoints.
    # At a cardinal rotation, the analytic normal can shift a one-metre
    # overlap past the configured tolerance by a single position ULP.
    nx, ny = (dy, -dx) if nx*dy >= ny*dx else (-dy, dx)
    offset = u[0]*nx+u[1]*ny
    for x, y in (p, q):
        depth = offset - (x*nx + y*ny)
        if depth >= 0:
            return depth
    return None


def _box_contact(a, b):
    # +C0E085 biases the choice of reference face. +FCC0B2 reads
    # the first clipped contact, which may be shallower than the SAT depth.
    depth, nx, ny = _face_contact(a, b.vertices)
    if not depth:
        return depth, nx, ny
    other, x, y = _face_contact(b, a.vertices)
    if not other:
        return other, x, y
    flip = depth*F(.95) >= other-F(.01)
    if flip:
        a, b, nx, ny = b, a, x, y
    depth = _clipped_depth(*_reference(a, nx, ny), *_incident(b, nx, ny), nx, ny)
    return depth or F(0), -nx if flip else nx, -ny if flip else ny


def _road_contact(rect, x, y, ex, ey, radius):
    """Capsule vs rectangle, including short segments near a corner."""
    depth, nx, ny = _face_contact(rect, ((x, y), (ex, ey)), radius)
    if depth <= 0:
        return None
    # A separating axis can also be perpendicular to the road, or join
    # a corner to the closest point on a rounded end.
    dx, dy = ex-x, ey-y
    length = np.sqrt(dx*dx+dy*dy)
    side = False
    if length:
        i, j = -dy/length, dx/length
        d = [(u-x)*i+(v-y)*j for u, v in rect.vertices]
        for gap, a, b in ((min(d), -i, -j), (-max(d), i, j)):
            if gap >= radius:
                return None
            if radius-gap < depth:
                depth, nx, ny = radius-gap, a, b
                side = True
    if depth > radius:
        if side:
            # +C0D883/+C0D95C use the inverse-transformed segment
            # with the transformed polygon. Preserve those coordinates.
            def local(a, b):
                i, j = a-rect.x, b-rect.y
                return i*rect.c+j*rect.s, j*rect.c-i*rect.s

            nx, ny = nx*rect.c+ny*rect.s, ny*rect.c-nx*rect.s
            u, v = local(x, y), local(ex, ey)
            if (v[1]-u[1])*nx < (v[0]-u[0])*ny:
                u, v = v, u
            delta = _clipped_depth(u, v, *_incident(rect, -nx, -ny), -nx, -ny)
        else:
            delta = _clipped_depth(*_reference(rect, nx, ny), (x, y), (ex, ey), nx, ny)
        if delta is None:
            return None
        return nx*(radius+delta), ny*(radius+delta)
    for u, v in rect.vertices:
        # Use the vector from the corner directly. Interpolating two
        # almost equal absolute positions can turn a flush face into a
        # small spurious end contact with the wrong normal.
        norm = dx*dx + dy*dy
        t = min(F(1), max(F(0), ((u-x)*dx + (v-y)*dy)/norm)) if norm else F(0)
        i, j = (x-u)+dx*t, (y-v)+dy*t
        length = np.sqrt(i*i+j*j)
        if length and all((p-u)*i+(q-v)*j <= 0 for p, q in rect.vertices):
            if length >= radius:
                return None
            if radius-length < depth:
                depth, nx, ny = radius-length, i/length, j/length
    return nx*depth, ny*depth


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
