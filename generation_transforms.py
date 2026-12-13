"""Single-precision row-vector transforms from static Stingray level resources."""

import numpy as np


def _flush(values):
    """Use signed zero for subnormal float32s without changing the process FP mode."""
    return np.where(np.abs(values) < np.finfo(np.float32).tiny,
                    np.copysign(np.float32(0), values), values)


def matrix(quaternion):
    """Build one or more unscaled bases from XYZW, preserving operation order."""
    q = np.asarray(quaternion, dtype=np.float32)
    if q.ndim == 0 or q.shape[-1] != 4:
        raise ValueError("Expected XYZW quaternion")
    # The game flushes subnormal SSE values at the arithmetic step that
    # produces them. Waiting until after a parent rotation can also change
    # the low bits of a normal component through addition.
    x, y, z, w = np.moveaxis(_flush(q), -1, 0)
    length2 = ((x*x + y*y) + z*z) + w*w
    if not np.all(np.isfinite(length2)) or np.any(length2 < 1e-12):
        raise ValueError("Invalid quaternion")
    # Build 25480438, +D6846. Exported rotations need not have length 1.
    k = _flush(np.float32(2.) / length2)
    xx, yy, zz = _flush(np.stack((x*k, y*k, z*k)))
    xy, xz, yz, wx, wy, wz = _flush(np.stack((x*yy, x*zz, y*zz, w*xx, w*yy, w*zz)))
    basis = np.stack([1-y*yy-z*zz, xy+wz, xz-wy,
                      xy-wz, 1-x*xx-z*zz, yz+wx,
                      xz+wy, yz-wx, 1-x*xx-y*yy], axis=-1)
    return _flush(basis).reshape(q.shape[:-1]+(3, 3))


def local_pose(values):
    """Convert the position, XYZW and axis scales of authored records to matrices."""
    v = np.asarray(values, dtype=np.float32)
    if v.ndim == 0 or v.shape[-1] != 10 or not np.all(np.isfinite(v)):
        raise ValueError("Invalid authored transform")
    result = np.zeros(v.shape[:-1]+(4, 4), dtype=np.float32)
    basis = matrix(v[..., 3:7])
    # Scale each row in one product. Normalizing before multiplying by
    # the authored scale rounds twice and shifts attached objects.
    squared = basis*basis
    length = np.sqrt(squared[..., 0]+squared[..., 1]+squared[..., 2])
    result[..., :3, :3] = basis*(v[..., 7:10]/length)[..., None]
    result[..., 3, :3] = v[..., :3]
    result[..., 3, 3] = 1
    return result


def compose(local, parent):
    """Affine product, with no fused multiply-add or implicit BLAS reordering."""
    a = np.asarray(local, dtype=np.float32)
    b = np.asarray(parent, dtype=np.float32)
    if a.shape[-2:] != (4, 4) or b.shape[-2:] != (4, 4):
        raise ValueError("Expected row-vector transforms")
    # A small yaw can put an otherwise normal basis component into the
    # subnormal range. SSE discards that product before accumulating it.
    a, b = _flush(a), _flush(b)
    result = _flush(a[..., :, 0, None]*b[..., None, 0, :])
    for k in (1, 2):
        result = _flush(result + _flush(a[..., :, k, None]*b[..., None, k, :]))
    result[..., 3, :] = _flush(result[..., 3, :] + b[..., 3, :])
    return result
