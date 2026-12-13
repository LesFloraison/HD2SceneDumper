"""Vertical contacts against static stone actors in build 25480438."""
from dataclasses import dataclass
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import numpy as np

from generation_contact import _reciprocal
from generation_transforms import compose
from stingray_hash import id_string64
from terrain_materials import _pattern, _resource, _run
from unit_bindings import _u32, prepare_bindings


_STATIC, _COLLISION, _STONE = (id_string64(s) >> 32 for s in ("static", "collision", "stone"))
_FILTERS = {0x04a8fbf9, id_string64("default") >> 32}
_RADIUS = 64.  # Local metres. Includes the large outcrops in the sandy region.


@dataclass(frozen=True)
class _Sphere:
    center: np.ndarray
    radius: float


def _chunks(data):
    """Havok TAG0 chunk lengths include the header and two flag bits."""
    parts = {}
    start = 0
    while start < len(data):
        if start+8 > len(data):
            raise ValueError("Truncated Havok chunk")
        size, name = struct.unpack_from(">I4s", data, start)
        size &= 0x3fffffff
        if size < 8 or start+size > len(data) or name in parts:
            raise ValueError("Invalid Havok chunk")
        parts[name] = data[start+8:start+size]
        start += size
    return parts


def _convex_shapes(tag, transform):
    """Read the middle LOD and expand its compound instances into convex shapes."""
    parts = _chunks(_chunks(tag).get(b"TAG0", b""))
    index = _chunks(parts.get(b"INDX", b"")).get(b"ITEM", b"")
    if parts.get(b"SDKV") != b"20190100" or b"DATA" not in parts or not index or len(index)%12:
        raise ValueError("Unsupported Havok shape table")
    data = parts[b"DATA"]

    def item(i, stride):
        if not 0 < i < len(index)//12:
            raise ValueError("Invalid Havok item index")
        offset, count = struct.unpack_from("<II", index, 12*i+4)
        if not count or offset+stride*count > len(data):
            raise ValueError("Invalid Havok item bounds")
        return offset, count

    def visit(i, path, ancestors):
        if i in ancestors or len(ancestors) > 8:
            raise ValueError("Invalid collision shape hierarchy")
        origin, count = item(i, 0x48)
        if count != 1:
            raise ValueError("Expected a single collision shape")
        kind = data[origin+0x1a]
        if kind == 19:  # hknpLodShape, child item indices start at +0x40.
            yield from visit(_u32(data, origin+0x48), path, ancestors | {i})
        elif kind == 11:  # hknpCompoundShape
            first, n = item(_u32(data, origin+0x40), 0x70)
            for j in range(n):
                p = first+0x70*j
                child = _u32(data, p+0x50)
                if child:
                    local = np.frombuffer(data, "<f4", 16, p).reshape(4, 4).astype(float)
                    # Havok packs flags and indices into the unused W components.
                    local[:, 3] = (0, 0, 0, 1)
                    scale = np.frombuffer(data, "<f4", 3, p+0x40)
                    if not np.isfinite(scale).all() or np.any(scale == 0):
                        raise ValueError("Invalid collision shape scale")
                    yield from visit(child, path+((local, scale),), ancestors | {i})
        elif kind == 1:  # hknpSphereShape, a single support vertex plus a radius
            radius, = struct.unpack_from("<f", data, origin+0x20)
            first, n = item(_u32(data, origin+0x30), 16)
            center = np.frombuffer(data, "<f4", 3, first).astype(float)
            if n != 1 or not np.isfinite(center).all() or not np.isfinite(radius) or radius <= 0:
                raise ValueError("Invalid sphere collision shape")
            yield path, _Sphere(center, radius)
        elif kind == 0:  # hknpConvexShape
            radius, = struct.unpack_from("<f", data, origin+0x20)
            first, n = item(_u32(data, origin+0x44), 16)
            planes = np.frombuffer(data, "<f4", 4*n, first).reshape(n, 4).astype(float)
            if (n < 4 or not np.isfinite(planes).all() or not np.isfinite(radius) or radius < 0
                    or not np.allclose(np.linalg.norm(planes[:, :3], axis=1), 1, atol=1.e-4)):
                raise ValueError("Invalid convex hull planes")
            planes[:, 3] -= radius
            yield path, planes
        else:
            raise ValueError(f"Unsupported stone collision shape type {kind}")

    yield from visit(1, (transform,), set())


def _rock_shapes(data):
    """Walk the Stingray physics actor and shape tables, ignoring auxiliary actors."""
    if len(data) < 0x60 or data[0x48:0x4c] != b"PR  " or _u32(data, 0x10) != len(data):
        raise ValueError("Invalid physics resource")
    base = _u32(data, 0x4c)
    if (base < 0x60 or data[base:base+4] != b"AR  "
            or base+8+4*_u32(data, base+4) > len(data)):
        raise ValueError("Missing physics actor table")
    for i in range(_u32(data, base+4)):
        actor = base+_u32(data, base+8+4*i)
        if _u32(data, actor+4) != _STATIC or _u32(data, actor+8) != _COLLISION:
            continue
        count = _u32(data, actor+0x38)
        if not count:
            continue
        if actor+0x3c+4*count > len(data):
            raise ValueError("Invalid actor shape count")
        first = actor+_u32(data, actor+0x3c)
        if _u32(data, first+4) != _STONE or _u32(data, first+8) not in _FILTERS:
            continue
        for j in range(count):
            shape = actor+_u32(data, actor+0x3c+4*j)
            offset = _u32(data, shape+0x8c)
            if not offset:
                continue
            header = shape+offset
            limit = header+_u32(data, shape+0x88)
            if (offset < 0x90 or limit > len(data) or data[header:header+4] != b"SH  "):
                raise ValueError("Missing physics shape")
            start = header+_u32(data, header+8)
            end = start+_u32(data, header+12)
            if start < header+0x10 or end > limit:
                raise ValueError("Truncated collision shape")
            local = np.frombuffer(data, "<f4", 16, shape+16).reshape(4, 4)
            yield from _convex_shapes(data[start:end], local)


def _load(settings, keys):
    # Many units (e.g. markers) have no corresponding .physics resource.
    ids = sorted(set(keys))
    shapes = {}
    for i in range(0, len(ids), 512):
        batch = set(ids[i:i+512])
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            _run(settings["game"], settings["filediver"], out, "physics", _pattern(batch),
                 "--raw-format", "main")
            for path in out.rglob("*.physics.main"):
                key = _resource(path.relative_to(out).as_posix().removesuffix(".physics.main"))
                if key in batch:
                    data = path.read_bytes()
                    if (len(data) < 16 or struct.unpack_from("<QQ", data) !=
                            (id_string64("physics"), int(key, 16))):
                        raise ValueError("Mismatched physics resource")
                    hulls = list(_rock_shapes(data))
                    if hulls:
                        shapes[key] = hulls
    # Actors are relative to the named joint. Some outcrops have an offset
    # collision node even though the outer shape transform is the identity.
    bindings = prepare_bindings(settings, shapes)
    for key, hulls in shapes.items():
        model = bindings.get(key)
        if model is None or np.count_nonzero(model.names == _COLLISION) != 1:
            raise ValueError(f"Missing or ambiguous collision joint for {key}")
        node, = np.flatnonzero(model.names == _COLLISION)
        shapes[key] = [((path[0] @ model.bind[node], *path[1:]), planes)
                       for path, planes in hulls]
    return shapes


def _world(path, pose):
    world = path[0] @ pose
    for local, scale in path[1:]:
        child = local.copy()
        child[:3, :3] *= scale[:, None]
        world = child @ world
    return world


def _sphere_interval(sphere, origin, direction):
    """Intersect a local line with a sphere, including nonuniform parent scale."""
    offset = origin-sphere.center
    direction = np.asarray(direction, float)
    length2 = direction @ direction
    middle = -(offset @ direction)/length2
    closest = offset + middle[..., None]*direction
    remaining = sphere.radius*sphere.radius - np.sum(closest*closest, axis=-1)
    half = np.sqrt(np.maximum(remaining, 0.)/length2)
    return middle-half, middle+half, remaining >= 0


def _tops(planes, pose, xy):
    """Clip vertical lines to a convex shape. Return the upper endpoint or -inf."""
    if isinstance(planes, _Sphere):
        inverse = np.linalg.inv(pose[:3, :3])
        origin = (np.column_stack((xy, np.zeros(len(xy)))) - pose[3, :3]) @ inverse
        _, upper, inside = _sphere_interval(planes, origin, inverse[2])
        return np.where(inside, upper, -np.inf)
    # Row-vector poses map local points to world. Plane coefficients are columns.
    a, b, c, d = np.linalg.solve(pose, planes.T)
    rhs = -(xy[:, :1]*a + xy[:, 1:]*b + d)
    heights = np.divide(rhs, c, out=np.zeros_like(rhs), where=c != 0.)
    lower = np.max(heights, axis=1, where=c < 0, initial=-np.inf)
    upper = np.min(heights, axis=1, where=c > 0, initial=np.inf)
    inside = (lower <= upper) & np.all(rhs[:, c == 0] >= 0, axis=1)
    return np.where(inside & np.isfinite(upper), upper, -np.inf)


def _dot(rows, v):
    return (rows[..., 0]*v[0]+rows[..., 1]*v[1])+rows[..., 2]*v[2]


def _cast(planes, path, pose, xyz, limit):
    """One downward cast in shape space. Return fraction and world Z on entry."""
    # A shortened ray still uses the original start and direction for the hit.
    top = np.asarray(xyz, np.float32).copy()
    bottom = top[2]-np.float32(500)
    top[2] += np.float32(500)
    world = compose(path[0], pose)
    inverse = world[:3, :3]
    if not np.allclose(inverse @ inverse.T, np.eye(3), atol=1.e-5):
        inverse = np.linalg.inv(inverse).T
    origin = _dot(inverse, top-world[3, :3])
    delta = inverse[:, 2]*(bottom-top[2])
    # +D81F8F..+D8217A applies the reciprocal estimate even for unit scale.
    for local, scale in path[1:]:
        local = local.astype(np.float32)
        reciprocal = np.sign(scale)*_reciprocal(np.abs(scale))
        origin = _dot(local[:3, :3], origin-local[3, :3])*reciprocal
        delta = _dot(local[:3, :3], delta)*reciprocal
        local[:3, :3] *= scale[:, None]
        world = compose(local, world)

    if isinstance(planes, _Sphere):
        enter, _, inside = _sphere_interval(planes, origin, delta)
        if not inside or not 0 < enter <= limit:
            return None
        fraction = np.float32(enter)
        z = _dot(world[:3, 2], origin+delta*fraction)+world[3, 2]
        return fraction, z
    p = planes.astype(np.float32)

    def distance(v):
        # +D2CCE4..+D2CD65 groups X/Y and Z/adjusted plane constant.
        return (p[:, 0]*v[0]+p[:, 1]*v[1]) + (p[:, 2]*v[2]+p[:, 3])

    start, end = distance(origin), distance(origin+delta*limit)
    if np.any((start >= 0) & (end >= 0)):
        return None
    entering, exiting = start >= 0, end >= 0
    if not entering.any():
        return None
    # +D2CD73..+D2CFB3. Take the last entry and first exit across all faces.
    enter = np.max(start[entering]*_reciprocal(start[entering]-end[entering]))
    if exiting.any():
        leave = np.min(-start[exiting]*_reciprocal(end[exiting]-start[exiting]))
        if enter > leave:
            return None
    fraction = enter*limit
    # +D2D341..+D2D3A9 constructs the hit locally before returning to world.
    z = _dot(world[:3, 2], origin+delta*fraction)+world[3, 2]
    return fraction, z


def rock_heights(settings, units, xy, *, fractions=False):
    """Return stone Z or -inf. XY casts an infinite line, XYZ the game's segment."""
    points = np.asarray(xy, float)
    if points.ndim != 2 or points.shape[1] not in (2, 3) or not np.isfinite(points).all():
        raise ValueError("Expected finite XY or XYZ points")
    if fractions and points.shape[1] != 3:
        raise ValueError("Segment fractions require XYZ points")
    xy = points[:, :2]
    closest = np.ones(len(xy), np.float32)
    result = np.full(len(xy), -np.inf, np.float32)
    candidates = []
    for unit in units:
        if not unit.get("meshes"):
            continue
        pose = np.asarray(unit["pose"], float).reshape(4, 4)
        limit = _RADIUS*np.max(np.linalg.norm(pose[:3, :3], axis=1))
        delta = xy-pose[3, :2]
        nearby = np.flatnonzero(np.sum(delta*delta, axis=1) <= limit*limit)
        if len(nearby):
            candidates.append((unit["hash"], pose, nearby))
    shapes = _load(settings, (key for key, _, _ in candidates))
    for key, pose, nearby in candidates:
        limits = {}
        for path, planes in shapes.get(key, ()):
            tops = _tops(planes, _world(path, pose), xy[nearby])
            if points.shape[1] == 2:
                result[nearby] = np.maximum(result[nearby], tops)
                continue
            # Reuse the current fraction across children of the same actor.
            # The world broad-phase visit order between actors is unknown.
            for j in nearby[np.isfinite(tops)]:
                hit = _cast(planes, path, pose, points[j], limits.get(j, np.float32(1)))
                if hit is not None:
                    limits[j], z = hit
                    if 0 < limits[j] <= closest[j]:
                        result[j], closest[j] = z, limits[j]
    return (result, closest) if fractions else result


def rock_contacts(settings, units, xy, terrain_z):
    """Prefer stone where it protrudes above the independently sampled terrain."""
    height = np.asarray(terrain_z, np.float32)
    if height.shape != (len(xy),):
        raise ValueError("Expected one terrain height per point")
    return np.maximum(height, rock_heights(settings, units, xy))
