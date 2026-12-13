"""Static level unit expansion for HD2 build 25480438.

All transforms are assembled from the authored level, generated stamp and
op94 height field. Unit IDs identify source records, not a live registry.
"""
from dataclasses import dataclass
from pathlib import Path
import struct

import numpy as np

from decal_bindings import _hash, _id, _levels, _local, _pose, _u32
from generation_height import _extract
from stingray_hash import id_string64


_RACE = {id_string64(tag) >> 32: i for i, tag in enumerate(("bugs", "cyborg", "illuminate"), 2)}
_TERRAIN = id_string64("terrain") >> 32
_EXPLORATION = 0x58af4304
# +F45EE7..+F46017. The two arrays encode inclusive difficulty limits.
_LOW = (0xd94dcae6, 0xc92b3052, 0xf362e9ab, 0xfd613d41, 0xf5fa013c,
        0x100c123c, 0x01caa2b5, 0xfd843ae4, 0x3479cbe4, 0x534c9f1c)
_HIGH = (0x95e01e74, 0xe2e51de7, 0x2946657a, 0x990163b1, 0x7ac89882,
         0x7dfc81fc, 0x07766715, 0xb06e1a5e, 0xe5f8a014, 0x8c0268e9)


@dataclass(frozen=True)
class Layer:
    name: int
    first: int
    last: int
    flags: int
    tags: tuple

    def active(self, fields, exploration):
        # +F45A10. The terrain and special outpost layers are not direct
        # ordinary level spawns. Empty tags are allowed for named layers too.
        if self.flags & 0xc0000000:
            return False
        for tag in self.tags:
            if tag in (_TERRAIN, 0x05cf546d, 0x2260c1ee):
                return False
            if tag in _RACE and _RACE[tag] != fields["race"]:
                return False
            if tag in _LOW and fields["difficulty"] < 1 + _LOW.index(tag):
                return False
            if tag in _HIGH and fields["difficulty"] > 1 + _HIGH.index(tag):
                return False
        return _EXPLORATION not in self.tags or bool(exploration and exploration in self.tags)


def layers(key, data):
    """Read the parallel name, range, flags and 32-tag arrays of a .level."""
    if len(data) < 256 or _u32(data, 0) != 0x014a1a7f or _id(data, 0xf0) != key:
        raise ValueError(f"Wrong level header or ID for {key}")
    count, ranges, info = (_u32(data, a) for a in (4, 0x84, 0xb8))
    if not 256+96*count <= ranges < info < len(data):
        raise ValueError("Invalid level unit table")
    n = _u32(data, info)
    if info+4+144*n != _u32(data, 0xcc) or info+4+144*n > len(data):
        raise ValueError("Invalid layer metadata")
    table = info+4
    names = {_u32(data, table+4*i): i for i in range(n)}
    size = _u32(data, ranges)
    if len(names) != n or ranges+4+12*size > info:
        raise ValueError("Invalid layer index")
    for j in range(size):
        name, first, last = struct.unpack_from("<3I", data, ranges+4+12*j)
        if not (first <= last <= count):
            raise ValueError("Invalid layer unit range")
        if not name and first == last:
            continue
        if name not in names:
            raise ValueError("Unknown level layer")
        offset = table+4*names[name]
        if (_u32(data, offset+4*n), _u32(data, offset+8*n)) != (last-first, first):
            raise ValueError("Conflicting layer unit range")
        tags = struct.unpack_from("<32I", data, table+16*n+128*names[name])
        yield Layer(name, first, last, _u32(data, offset+12*n), tuple(t for t in tags if t))


def _models(keys, cfg):
    result = {}
    for key, streams in _extract(keys, "unit", cfg).items():
        data = streams[".main"]
        if len(data) < 116 or _u32(data, 0x2c) != 10800438:
            raise ValueError("Unsupported unit payload")
        joints, meshes = _u32(data, 0x34), _u32(data, 0x64)
        n, m = _u32(data, joints), _u32(data, meshes)
        if (min(joints, meshes) < 116 or joints+16+136*n > len(data)
                or meshes+4+8*m > len(data)):
            raise ValueError("Invalid unit geometry bounds")
        result[key] = n, m
    return result


def _rows(stamps, cfg, level_dir, fields, locations):
    keys = {_hash(s["hash"]) for s in stamps}
    payloads = {}
    if level_dir is not None:
        for key in keys:
            path = Path(level_dir)/key[2:]
            if path.is_file():
                payloads[key] = path.read_bytes()
    payloads.update(_levels(keys-payloads.keys(), cfg))
    if payloads.keys() != keys:
        raise ValueError("Missing static level resources")
    groups = {key: list(layers(key, data)) for key, data in payloads.items()}
    tags = [loc.get("exploration_tag", 0) for loc in locations if int(loc["stamp_id"], 16)]
    for i, stamp in enumerate(stamps):
        key = _hash(stamp["hash"])
        world = _pose(stamp["pose"])
        data = payloads[key]
        for layer in groups[key]:
            if not layer.active(fields, tags[i] if i < len(tags) else 0):
                continue
            for j in range(layer.first, layer.last):
                pos = 256+96*j
                record, resource = struct.unpack_from("<Q8xQ", data, pos)
                local = _local(struct.unpack_from("<10f", data, pos+32))
                align, *normal = struct.unpack_from("<I3f", data, pos+80)
                if align not in (0, 1) or not np.isfinite(normal).all():
                    raise ValueError("Unsupported level alignment data")
                yield i, j, record ^ int(key, 16), resource, local @ world, align, normal


def _unit(v):
    length = np.linalg.norm(v, axis=1, keepdims=True)
    if not np.all(np.isfinite(length)) or np.any(length < 1e-8):
        raise ValueError("Invalid level surface normal")
    return v/length


def _place(poses, align, normals, height):
    """Sample the 4096-square op94 raster before terrain patch merging."""
    if height.shape != (4096, 4096) or height.dtype not in (np.dtype("<u2"), np.dtype("<f4")):
        raise ValueError("Expected the op94 R32 height field or a quantized u16 approximation")
    if height.dtype == np.dtype("<u2"):
        height = height.astype(np.float32)*(1000/65535)-500
    xy = poses[:, 3, :2].astype(np.float32)
    x, y = ((xy*np.array([1, -1], np.float32)+1024)*2).astype(np.int32).T
    if np.any((x < 1) | (x >= 4095) | (y < 1) | (y >= 4095)):
        raise ValueError("Level unit outside supported elevation field")
    poses[:, 3, 2] += height[y, x]
    if not align.any():
        return
    x, y = x[align], y[align]
    left, right, top = height[y+1, x-1], height[y+1, x+1], height[y-1, x]
    slope = _unit(np.stack((left-right, (left+right)*.5-top, np.ones(len(x))), axis=1))
    old = _unit(normals[align])
    new = _unit(old+slope-[0., 0., 1.])
    # Shortest rotation from the authored normal to its adjusted direction.
    axis = np.cross(old, new)
    dot = (old*new).sum(axis=1)
    basis = poses[align, :3, :3]
    a = axis[:, None, :]
    turn = np.cross(a, basis)
    poses[align, :3, :3] = basis + turn + np.cross(a, turn)/(1+dot[:, None, None])


def level_units(stamps, cfg, level_dir=None, height=None, *, fields=None, locations=(), first_id=1):
    """Yield authored units before op109 culling, mesh visibility and physics.

    Pass the accepted attempt's locations for exploration layer selection.
    Without a height field, Z is the authored, unadjusted local elevation.
    The default gate settings refer to the ordinary Durgen example.
    """
    if fields is None:
        fields = {"difficulty": 8, "race": 3}
    rows = list(_rows(stamps, cfg, level_dir, fields, locations))
    if not rows:
        return
    metadata = _models({r[3] for r in rows}, cfg)
    poses = np.stack([r[4] for r in rows])
    if height is not None:
        _place(poses, np.array([r[5] for r in rows], bool), np.array([r[6] for r in rows]), height)
    for k, (i, j, source, resource, *_) in enumerate(rows):
        nodes, meshes = metadata[resource]
        yield dict(id=first_id+k, hash=f"0x{resource:016x}", unit_id=f"0x{source:016x}",
                   meshes=meshes, terrains=0, nodes=nodes, level=i+1,
                   pose=poses[k].astype(np.float32).ravel().tolist(), source_index=j)
