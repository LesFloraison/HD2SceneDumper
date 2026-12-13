"""Vertical ground contacts on HD2's regular triangulated terrain."""
import numpy as np


def surface_height(height, xy):
    """Sample game XY in metres on the two triangles between pixel centres.

    Used by scene props placed on the final terrain mesh. The procedural
    scatter sampler uses a different coordinate convention and filtering.
    Collision with other scene geometry is not represented here.
    """
    if height.shape != (4096, 4096) or height.dtype != np.dtype("<u2"):
        raise ValueError("Expected a 4096-square u16 surface")
    points = np.asarray(xy, np.float32)
    if points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all():
        raise ValueError("Expected finite XY pairs")
    if np.any(np.abs(points) > 1024):
        raise ValueError("Ground contact outside terrain")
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
