"""Single-precision level attachment and SpeedTree orientation math."""
import ctypes
import sys

import numpy as np

from generation_transforms import matrix


def _trig(name, fallback):
    # The Windows build calls single-precision UCRT functions. Rounding a
    # double result instead changes a few rotations by one float32 ULP.
    if sys.platform == "win32":
        function = getattr(ctypes.CDLL("ucrtbase.dll"), name)
        function.argtypes = [ctypes.c_float]
        function.restype = ctypes.c_float
        return np.vectorize(function, otypes=[np.float32])
    return fallback


_acos = _trig("acosf", np.arccos)
_sin = _trig("sinf", np.sin)
_cos = _trig("cosf", np.cos)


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
    half = _acos(np.maximum(dot[turn], -1))*.5
    a, b, c = (axis * _sin(half)[:, None]).T
    d = _cos(half)
    x, y, z, w = q[turn].T
    q[turn] = np.stack((x*d + w*a + z*b - y*c,
                        w*b + y*d + x*c - z*a,
                        w*c + z*d + y*a - x*b,
                        w*d - x*a - y*b - z*c), axis=1)
    return q


def place(poses, align, normals, height):
    """Apply op 94 point heights and optional three-point slope alignment."""
    if height.shape != (4096, 4096) or height.dtype not in (np.dtype("<u2"), np.dtype("<f4")):
        raise ValueError("Expected the op94 R32 height field or a quantized u16 approximation")
    if height.dtype == np.dtype("<u2"):
        height = height.astype(np.float32)*(1000/65535)-500

    def sample(xy):
        # +d5dd0. Flip the row after integer conversion. Negating Y
        # before conversion chooses a different row at exact boundaries.
        x, y = ((xy/2048+.5)*4096).astype(np.int32).T
        if np.any((x < 0) | (x >= 4096) | (y < 0) | (y >= 4096)):
            raise ValueError("Level unit outside supported elevation field")
        return height[4095-y, x]

    xy = poses[:, 3, :2].astype(np.float32)
    poses[:, 3, 2] = poses[:, 3, 2].astype(np.float32)+sample(xy)
    if not align.any():
        return
    xy = xy[align]
    normal = np.asarray(normals[align], np.float32)
    if not np.isfinite(normal).all() or np.any(_length(normal) < 1e-5):
        raise ValueError("Invalid level surface normal")

    def corner(dx, dy):
        point = xy + np.array([dx, dy], np.float32)
        return np.column_stack((point, sample(point)))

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
