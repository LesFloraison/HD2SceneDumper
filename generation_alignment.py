"""Single-precision level attachment and SpeedTree orientation math."""
import numpy as np

from generation_transforms import matrix


def _half_angle(dot):
    """Half the angle between normals, retaining the float32 acos reduction."""
    dot = np.clip(dot, -1, 1).astype(np.float32)
    result = np.arccos(dot.astype(np.float64)).astype(np.float32)*.5
    # For small rotations use acos(d)/2 = asin(sqrt((1-d)/2)).
    # The single-precision runtime approximates asin(x)-x by x*P(x²)/Q(x²).
    # Splitting the square root compensates cancellation in the final sum.
    small = (dot >= .5) & (dot < 1)
    t = (1-dot[small])*.5
    p = (((-.013381929136812687 - t*.003961374517530203)*t
          - .05652986839413643)*t + .18416160345077515)*t
    q = 1.1049696207046509 - t*.8364112973213196
    x = np.sqrt(t)
    hi = (x.view(np.uint32) & 0xffff0000).view(np.float32)
    lo = (t-hi*hi)/(x+hi)
    result[small] = (x*(p/q)+lo)+hi
    return result


def _length(v):
    sq = v*v
    return np.sqrt(sq[..., 0] + sq[..., 1] + sq[..., 2])


def _unit(v):
    n = _length(v)[..., None]
    return np.divide(v, n, out=np.zeros_like(v), where=n >= np.float32(.0001))


def _scale(basis):
    magnitude = _length(basis)
    if not np.isfinite(magnitude).all() or np.any(magnitude < 1e-5):
        raise ValueError("Invalid level rotation basis")
    # A mirror reverses all three signed scales before extracting a rotation.
    handedness = np.sum(basis[:, 0] * np.cross(basis[:, 1], basis[:, 2]), axis=1)
    return np.where(handedness[:, None] < 0, -magnitude, magnitude)


def quaternion(basis):
    """Matrix to XYZW with row lengths removed. Stingray +62a8b0."""
    basis = np.asarray(basis, dtype=np.float32)
    m = basis / _scale(basis)[:, :, None]
    diag = np.diagonal(m, axis1=1, axis2=2)
    trace = diag[:, 0]+diag[:, 1]+diag[:, 2]+1
    q = np.empty((len(m), 4), np.float32)
    positive = trace >= 1
    r = m[positive]
    s = np.sqrt(trace[positive])*2
    inv = 1/s
    q[positive, 3] = s * -.25
    for i in range(3):
        j, k = (i+1)%3, (i+2)%3
        q[positive, i] = (r[:, k, j]-r[:, j, k])*inv
    indices = np.where(~positive)[0]
    d = diag[indices]
    i = np.where(d[:, 0] > d[:, 1], 0, 1)
    i = np.where(d[:, 2] > d[np.arange(len(d)), i], 2, i)
    j, k = (i+1)%3, (i+2)%3
    s = np.sqrt(m[indices, i, i]-m[indices, j, j]-m[indices, k, k]+1)*2
    inv = 1/s
    q[indices, i] = s*.25
    q[indices, j] = (m[indices, j, i]+m[indices, i, j])*inv
    q[indices, k] = (m[indices, k, i]+m[indices, i, k])*inv
    q[indices, 3] = -(m[indices, k, j]-m[indices, j, k])*inv
    return q


def _adjust(q, normal, slope):
    # +d6029. The author supplies a unit normal. Its Z component
    # attenuates the sampled Z, while XY add in world coordinates.
    combined = normal+slope
    combined[:, 2] = normal[:, 2]*slope[:, 2]
    adjusted = _unit(combined)
    dot = np.sum(normal*adjusted, axis=1)
    turn = dot < 1
    axis = _unit(np.cross(normal[turn], adjusted[turn]))
    half = _half_angle(dot[turn]).astype(np.float64)
    a, b, c = (axis * np.sin(half).astype(np.float32)[:, None]).T
    d = np.cos(half).astype(np.float32)
    x, y, z, w = q[turn].T
    q[turn] = np.stack((x*d + w*a + z*b - y*c,
                        w*b + y*d + x*c - z*a,
                        w*c + z*d + y*a - x*b,
                        w*d - x*a - y*b - z*c), axis=1)
    return q


def place(poses, align, normals, height, *, targets=None):
    """Attach to op 94, or to a per-instance constant surface for a fixed stamp."""
    if height.shape != (4096, 4096) or height.dtype not in (np.dtype("<u2"), np.dtype("<f4")):
        raise ValueError("Expected the op94 R32 height field or a quantized u16 approximation")
    if height.dtype == np.dtype("<u2"):
        height = height.astype(np.float32)*(1000/65535)-500

    # +F47041..+F4713F. FLT_MAX selects the map, all other heights
    # (including zero) select a 2x2 texture filled with the stamp value.
    sentinel = np.finfo(np.float32).max
    if targets is not None:
        targets = np.array([sentinel if z is None else z for z in targets], np.float32)
        if targets.shape != (len(poses),) or not np.isfinite(targets).all():
            raise ValueError("Invalid stamp height targets")
        if np.all(targets == sentinel):
            targets = None

    def sample(xy, fixed):
        if fixed is not None:
            use_map = fixed == sentinel
            result = fixed.copy()
            result[use_map] = sample(xy[use_map], None)
            return result
        # +d5dd0. Flip the row after integer conversion. Negating Y
        # before conversion chooses a different row at exact boundaries.
        x, y = ((xy/2048+.5)*4096).astype(np.int32).T
        if np.any((x < 0) | (x >= 4096) | (y < 0) | (y >= 4096)):
            raise ValueError("Level unit outside supported elevation field")
        return height[4095-y, x]

    xy = poses[:, 3, :2].astype(np.float32)
    poses[:, 3, 2] = poses[:, 3, 2].astype(np.float32)+sample(xy, targets)
    if not align.any():
        return
    xy = xy[align]
    if targets is not None:
        targets = targets[align]
    normal = np.asarray(normals[align], np.float32)
    if not np.isfinite(normal).all() or np.any(_length(normal) < 1e-5):
        raise ValueError("Invalid level surface normal")

    def corner(dx, dy):
        point = xy + np.array([dx, dy], np.float32)
        return np.column_stack((point, sample(point, targets)))

    right = corner(.5, -.5)
    left = corner(-.5, -.5)
    top = corner(0, .5)
    slope = _unit(np.cross(right-left, top-right))
    basis = poses[align, :3, :3].astype(np.float32)
    rotation = matrix(_adjust(quaternion(basis), normal, slope))
    # +d6d1f. Reapply the original signed scale along each basis vector.
    poses[align, :3, :3] = rotation * (_scale(basis)/_scale(rotation))[:, :, None]


def tree_axes(basis):
    """Convert the final static-tree quaternion as mod/terrain.h does."""
    x, y, z, w = quaternion(basis).T
    s = 2 / (x*x + y*y + z*z + w*w)
    up = np.stack((s*(x*z+w*y), s*(y*z-w*x), 1-s*(x*x+y*y)), axis=1)
    right = np.stack((1-s*(y*y+z*z), s*(x*y+w*z), s*(x*z-w*y)), axis=1)
    return up, right
