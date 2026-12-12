"""Build an orthonormal UE static-mesh frame in the final, reflected coordinates."""

import numpy as np


def _dot(a, b):
    return np.einsum("ij,ij->i", a, b)


def _unit(v):
    length = np.sqrt(_dot(v, v))
    ok = np.isfinite(length) & (length > 1e-12)
    return np.divide(v, length[:, None], out=np.zeros_like(v), where=ok[:, None])


def _project(v, n):
    return v - n * _dot(v, n)[:, None]


def tangents(xyz, normals, uv, faces, original, *, stats=None):
    """Return (T.x,T.y,T.z,sign) where UE uses B = sign * cross(N,T).

    Transform the source XYZ tangent by the same linear map as positions before
    calling. Pass None for absent tangents or regenerated UVs. Filediver's W
    can vary inside one ordinary triangle and is constant on SpeedTree assets.
    A vertex shared by incompatible UV frames gets its strongest incident
    triangle. This function leaves the mesh topology and authored normals intact.
    """
    xyz = np.asarray(xyz, dtype=np.float64)
    normals = np.asarray(normals, dtype=np.float64)
    uv = np.asarray(uv, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.intp)
    count = len(xyz)
    if xyz.shape != (count, 3) or normals.shape != xyz.shape or uv.shape != (count, 2):
        raise ValueError("Invalid tangent frame attributes")
    if faces.ndim != 2 or faces.shape[1] != 3 or (faces.size and (faces.min() < 0 or faces.max() >= count)):
        raise ValueError("Invalid tangent triangle indices")
    if not np.isfinite(normals).all() or np.any(_dot(normals, normals) < 1e-16):
        raise ValueError("Tangent frame requires finite, nonzero normals")
    n = _unit(normals)
    t = np.zeros_like(n)
    if original is not None:
        source = np.asarray(original, dtype=np.float64)
        if source.shape != xyz.shape:
            raise ValueError("Expected transformed XYZ tangents")
        source = np.where(np.isfinite(source).all(axis=1, keepdims=True), source, 0.)
        t = _project(_unit(source), n)
    authored = _dot(t, t) > 1e-12
    t = _unit(t)
    sign = np.ones(count)
    best = np.zeros(count)
    seen = np.zeros(count, dtype=np.uint8)
    has_sign = np.zeros(count, dtype=bool)

    # Bound temporary allocations for large combined rock and POI meshes.
    valid = np.isfinite(xyz).all(axis=1) & np.isfinite(uv).all(axis=1)
    for start in range(0, len(faces), 65536):
        tri = faces[start:start+65536]
        tri = tri[valid[tri].all(axis=1)]
        i, j, k = tri.T
        e1, e2 = xyz[j]-xyz[i], xyz[k]-xyz[i]
        a, b = uv[j]-uv[i], uv[k]-uv[i]
        det = a[:, 0]*b[:, 1] - a[:, 1]*b[:, 0]
        area = np.linalg.norm(np.cross(e1, e2), axis=1)
        # Prefer large triangles with well-conditioned UVs. The denominator
        # treats all three corners symmetrically and is independent of UV units.
        uv_size = _dot(a, a) + _dot(b, b) + _dot(a-b, a-b)
        ok = (np.abs(det) > 1e-10*uv_size) & (area > 1e-12)
        if not ok.any():
            continue
        weight = area[ok]*np.abs(det[ok])/uv_size[ok]
        e1, e2 = e1[ok], e2[ok]
        a, b = a[ok], b[ok]
        # Only directions matter. Multiplication by sign(det) avoids dividing
        # by tiny UV areas, while retaining mirrored-island orientation.
        orientation = np.sign(det[ok])[:, None]
        du = _unit((e1*b[:, 1:2]-e2*a[:, 1:2])*orientation)
        dv = _unit((e2*a[:, 0:1]-e1*b[:, 0:1])*orientation)
        for ids in tri[ok].T:
            nn = n[ids]
            candidate = t[ids]
            missing = ~authored[ids]
            if missing.any():
                projected = _project(du[missing], nn[missing])
                parallel = _dot(projected, projected) < 1e-12
                if parallel.any():
                    projected[parallel] = np.cross(dv[missing][parallel], nn[missing][parallel])
                candidate[missing] = _unit(projected)
            evidence = _dot(np.cross(nn, candidate), dv)
            reliable = np.abs(evidence) > 1e-6
            score = weight * np.where(reliable, np.abs(evidence), 1e-8)
            score[_dot(candidate, candidate) < .5] = 0
            if stats is not None:
                np.bitwise_or.at(seen, ids, np.where(reliable, np.where(evidence < 0, 1, 2), 0).astype("u1"))
            better = score > best[ids]
            np.maximum.at(best, ids, score)
            take = better & (score == best[ids])
            dst = ids[take]
            sign[dst] = np.where(evidence[take] < -1e-6, -1., 1.)
            has_sign[dst] = reliable[take]
            t[dst] = candidate[take]

    fallback = ~authored & (best == 0)
    if fallback.any():
        # Pick the Cartesian axis least aligned with each normal.
        axis = np.eye(3)[np.argmin(np.abs(n[fallback]), axis=1)]
        t[fallback] = _unit(_project(axis, n[fallback]))
    if stats is not None:
        for name, mask in (("original", authored), ("uv_generated", ~authored & ~fallback),
                           ("axis_fallback", fallback), ("sign_fallback", ~has_sign),
                           ("conflicting_signs", seen == 3)):
            stats[name] = stats.get(name, 0) + int(np.count_nonzero(mask))
    return np.column_stack((t, sign)).astype("<f4")
