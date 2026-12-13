"""Vertical ground contacts on HD2's regular triangulated terrain."""
import numpy as np


def _validate(height, points, width):
    if height.shape != (4096, 4096) or height.dtype != np.dtype("<u2"):
        raise ValueError("Expected a 4096-square u16 surface")
    points = np.asarray(points, np.float32)
    if points.ndim != 2 or points.shape[1] != width or not np.isfinite(points).all():
        raise ValueError(f"Expected finite vectors of length {width}")
    if np.any(np.abs(points[:, :2]) > 1024):
        raise ValueError("Ground contact outside terrain")
    return points


def surface_height(height, xy):
    """Interpolate the ideal two triangles between terrain sample centres."""
    points = _validate(height, xy, 2)
    # Samples span [-1023.75, 1023.75]. Clamp the outer half-texel.
    uv = np.clip(points*2+np.float32(2047.5), 0, 4095)
    ij = np.minimum(uv.astype(np.int32), 4094)
    i, j = ij.T
    x, y = (uv-ij.astype(np.float32)).T
    field = height[::-1]

    def sample(dx, dy):
        z = field[j+dy, i+dx].astype(np.float32)
        return (z-np.float32(32767.5))*np.float32(1000/65535)

    # Both faces share the southwest-to-northeast diagonal.
    a, d = sample(0, 0), sample(1, 1)
    b = np.where(x > y, sample(1, 0), sample(0, 1))
    return a + (b-a)*np.abs(x-y) + (d-a)*np.minimum(x, y)


def _terrain_cosine():
    """Residual cosine of the terrain body's quarter-turn about X."""
    f = np.float32
    # Matrix -> normalized quaternion -> matrix -> shape quaternion.
    scale = np.sqrt(f(2))*f(2)
    x, w = f(2)/scale, scale*f(.25)
    norm = f(1)/np.sqrt(x*x+w*w)
    x, w = x*norm, w*norm
    sine, cosine = f(2)*x*w, f(1)-f(2)*x*x
    trace = f(1)+cosine+cosine+f(1)
    x = (sine+sine)*(f(.5)/np.sqrt(trace))
    return f(1)-f(2)*x*x


def _reciprocal(distance):
    """Intel RCPPS estimate and one single-precision Newton step, positive d."""
    mantissa, exponent = np.frexp(distance)
    # Bucket midpoint in [0.5, 1). Round its reciprocal to 12 fraction
    # bits before undoing the exponent. Only the estimate uses double.
    midpoint = (np.floor(mantissa.astype(np.float64)*4096)+.5)/4096
    estimate = np.ldexp(np.rint(4096/midpoint)/4096, -exponent).astype(np.float32)
    return (np.float32(2)-distance*estimate)*estimate


def terrain_contact(height, xyz, *, limit=None):
    """Vertical contact of a marker with the final heightfield, in world metres.

    Each segment spans 500 m either side of the source Z. If it misses,
    preserve that Z. A prior hit can limit the tested fraction. With a
    limit, a miss returns -inf for composition with the prior hit.
    """
    x, y, z = _validate(height, xyz, 3).T
    if limit is None:
        fraction_cap, miss = np.float32(1), z
    else:
        fraction_cap = np.asarray(limit, np.float32)
        if (fraction_cap.shape != z.shape or not np.isfinite(fraction_cap).all()
                or np.any((fraction_cap <= 0) | (fraction_cap > 1))):
            raise ValueError("Expected one positive segment fraction up to 1 per point")
        miss = np.float32(-np.inf)
    c = _terrain_cosine()
    # Body origin (-1023.75, 1023.75, -500), local Y up. Transform
    # the origin and direction separately to retain the rounded rotation.
    top = z+np.float32(500)
    delta = (z-np.float32(500))-top
    rel_y = y-np.float32(1023.75)
    origin = (top+500)+c*rel_y
    depth = -rel_y+c*(top+500)
    drift = c*delta
    u = np.clip(2*(x+np.float32(1023.75)), 0, 4095)
    i = np.minimum(u.astype(np.int32), 4094)
    du = u-i.astype(np.float32)

    def intersection(at_depth):
        # Local Z increases towards the south, following storage order.
        v = np.clip(at_depth*2, 0, 4095)
        j = np.minimum(v.astype(np.int32), 4094)
        north = du+(v-j.astype(np.float32)) <= 1
        corner = (~north).astype(np.float32)
        step = np.float32(1000/65535)
        nw = height[j, i].astype(np.float32)*step
        ne = height[j, i+1].astype(np.float32)*step
        sw = height[j+1, i].astype(np.float32)*step
        se = height[j+1, i+1].astype(np.float32)*step
        # Dot both endpoints with the triangle normal relative to its
        # right-angle vertex. The other two vertices share the diagonal.
        nx = np.where(north, nw-ne, sw-se)
        nz = np.where(north, nw-sw, ne-se)
        dx = (du-corner)*nx
        dy = origin-np.where(north, nw, se)
        dz = depth*2-j.astype(np.float32)-corner
        start = dx+dy+dz*nz
        end = dx+(dy+delta*fraction_cap)+(dz+drift*2*fraction_cap)*nz
        # The triangle is tested on the shortened segment. Map its local
        # fraction back to the full ray before reconstructing the hit.
        distance = start-end
        inv = _reciprocal(np.where(distance > 0, distance, np.float32(1)))
        return np.where(distance > 0, start*inv*fraction_cap, np.float32(-1))

    # A very small drift can cross a cell edge. Resolve the face at
    # the first estimated contact, then evaluate the original segment.
    fraction = intersection(depth+drift*np.float32(.5))
    fraction = intersection(depth+drift*fraction)
    hit = origin+delta*fraction
    world = (hit+c*(depth+drift*fraction))-500
    return np.where((fraction >= 0) & (fraction <= fraction_cap), world, miss)
