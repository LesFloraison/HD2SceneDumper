"""Weighted scene props and their authored model hierarchy, build 25480438."""
from dataclasses import dataclass
from pathlib import Path
import struct

import numpy as np

from decal_bindings import _entries, _hash, _id, _levels, _pose, _u32
from generation_alignment import _scale, quaternion
from generation_height import _extract
from generation_samples import _entity_table, _level
from generation_transforms import compose, matrix
from mission_objectives import _advance
from stingray_hash import id_string64


_CATEGORY, _MODEL = 0x2aa21bb6, 0xe319b6fa
_WEIGHT, _FORCED = 0xea446d65, 0x67e92a06
_PICKUP, _PROP = id_string64("pickup"), 0x7ec799fcac0a1bc2
_F = np.float32


@dataclass(frozen=True)
class _Site:
    unit: dict
    model: int
    weight: np.float32
    forced: bool


def _metadata(data):
    """Read the typed default values in the .unit metadata block."""
    if len(data) < 0x50:
        raise ValueError("Truncated prop unit")
    start = _u32(data, 0x4c)
    if not start:
        return {}
    if start+12 > len(data):
        raise ValueError("Truncated prop metadata header")
    end = start+4+_u32(data, start)
    pos = start+12
    if not pos <= end <= len(data):
        raise ValueError("Invalid prop metadata bounds")
    values = {}
    # +4 is the bucket count, not the number of entries. The serialized
    # length includes alignment bytes in every string.
    while pos < end:
        if pos+16 > end:
            raise ValueError("Truncated prop metadata entry")
        key, _, kind, size = struct.unpack_from("<4I", data, pos)
        pos += 16
        if pos+size > end:
            raise ValueError("Invalid prop metadata length")
        if kind == 3 and key in (_CATEGORY, _MODEL):
            text = data[pos:pos+size].split(b"\0", 1)[0].decode("utf-8")
            values[key] = id_string64(text)
        elif size == 4 and (key, kind) in ((_WEIGHT, 2), (_FORCED, 1)):
            values[key] = struct.unpack_from("<f" if kind == 2 else "<I", data, pos)[0]
        pos += size
    return values


def _overrides(unit, data):
    """Resolve a direct level unit or a selected prefab record."""
    index = unit["source_index"]
    if unit["level"]:
        if (not 0 <= index < _u32(data, 4) or
                _id(data, 0x110+96*index) != unit["hash"]):
            raise ValueError("Mismatched prop level record")
        pos = _u32(data, _u32(data, 0x10)+4*index)
    else:
        sources = _entries(data, 0x10, 112)
        if not 0 <= index < len(sources) or _id(data, sources[index]+8) != unit["hash"]:
            raise ValueError("Mismatched prop prefab record")
        pos = _u32(data, sources[index]+0x54)
        if pos:
            table = _u32(data, 0x20)
            if not table or pos >= _u32(data, table):
                raise ValueError("Invalid prop prefab data offset")
            pos += table+_u32(data, table+4)
    if not pos:
        return {}
    if pos+4 > len(data):
        raise ValueError("Invalid prop override offset")
    count = _u32(data, pos)
    pos += 4
    if pos+16*count > len(data):
        raise ValueError("Truncated prop overrides")
    result = {}
    for _ in range(count):
        depth, key, kind = struct.unpack_from("<3I", data, pos)
        if depth != 1 or kind not in (1, 2):
            raise ValueError("Unsupported prop override type")
        if (key, kind) in ((_WEIGHT, 2), (_FORCED, 1)):
            result[key] = struct.unpack_from("<f" if kind == 2 else "<I", data, pos+12)[0]
        pos += 16
    return result


def _sites(settings, units, levels, level_dir):
    # Only authored units have a source index. Later generated registry
    # entries must never enter the marker pool.
    sources = [u for u in units if "source_index" in u and (u["level"] or "stamp_index" in u)]
    ids = sorted({int(u["hash"], 16) for u in sources})
    tags = {}
    for i in range(0, len(ids), 256):
        for key, files in _extract(ids[i:i+256], "unit", settings).items():
            meta = _metadata(files[".main"])
            if meta.get(_CATEGORY) in (_PICKUP, _PROP):
                tags[key] = meta
    markers = []
    pickups = []
    for unit in sources:
        meta = tags.get(int(unit["hash"], 16))
        if meta:
            markers.append(unit)

    def level_key(unit):
        return _hash(levels[_level(unit)]["hash"])

    required = {level_key(u) for u in markers if u["level"] or u["prefab_offset"]}
    raw = {}
    if level_dir is not None:
        for key in required:
            file = Path(level_dir) / key[2:]
            if file.is_file():
                raw[key] = file.read_bytes()
    raw.update(_levels(required-raw.keys(), settings))
    external = {_hash(u["prefab_hash"]) for u in markers if not u["level"] and not u["prefab_offset"]}
    prefabs = _levels(external, settings, "prefab")
    sites = []
    for unit in sorted(markers, key=lambda u: (_level(u), not u["level"])):
        if unit["level"] or unit["prefab_offset"]:
            data = raw[level_key(unit)]
            if _id(data, 0xf0) != level_key(unit):
                raise ValueError("Mismatched prop level resource")
            if not unit["level"]:
                data = data[unit["prefab_offset"]:]
        else:
            data = prefabs[unit["prefab_hash"]]
        meta = tags[int(unit["hash"], 16)] | _overrides(unit, data)
        weight = _F(meta.get(_WEIGHT, 1))
        if not meta.get(_MODEL) or weight < 0 or not np.isfinite(weight):
            raise ValueError("Invalid prop model or weight")
        target = pickups if meta[_CATEGORY] == _PICKUP else sites
        target.append(_Site(unit, meta[_MODEL], weight, bool(meta.get(_FORCED, 0))))
    return sites, pickups


def _quotas(entities, difficulty):
    """Ordinary missions share one profile. The special template differs."""
    if not 1 <= difficulty <= 10:
        raise ValueError("Expected difficulty in 1..10")
    data = _entity_table(entities, 0x7f05d34e)
    if len(data) != 0x7548:
        raise ValueError("Unexpected prop template table size")
    ids = [i for k, i in struct.iter_unpack("<QQ", data[:0x260]) if k and k != 0x84b4fd5378d79d27]
    if len(set(ids)) != 18 or max(ids) >= 19:
        raise ValueError("Invalid ordinary mission template index")
    profiles = {data[0x260+i*0x60c:0x3a0+i*0x60c] for i in ids}
    if len(profiles) != 1:
        raise ValueError("Inconsistent prop quotas")
    profile = profiles.pop()
    return tuple(_u32(profile, 0x28*j+4*(difficulty-1)) for j in range(8))


def _select(sites, seed, pickups, quotas):
    # +79c7aa, +79ca59. This stream starts one above the successful
    # layout seed. Group zero uses the minimum unconditionally.
    state = (seed+1) & 0xffffffff
    quotas = list(quotas)
    for j in (2, 4, 6):
        low, high = quotas[j:j+2]
        if high > low:
            state = _advance(state)
            quotas[j] += (state >> 32) % (high-low+1)
    for _ in range(min(pickups, quotas[0])):
        state = _advance(state)
    for forced in (False, True):
        pool = [s for s in sites if s.forced == forced]
        total = _F(0)
        for site in pool:
            total += site.weight
        for _ in range(len(pool) if forced else min(len(pool), quotas[2])):
            state = _advance(state)
            target = _F(state >> 32)*_F(2**-32)*total
            cumulative = _F(0)
            for i, site in enumerate(pool):
                cumulative += site.weight
                if cumulative >= target:
                    break
            yield site
            # +79e9d2. Do not recompute the sum after swapping the tail.
            total -= site.weight
            pool[i] = pool[-1]
            pool.pop()


def _children(entities, models):
    data = _entity_table(entities, 0xeba8f3d0)
    if len(data) != 0xe5de0:
        raise ValueError("Unexpected prop hierarchy table size")
    # +74889f, +749925, +749beb. Slots are independent. Two slots can
    # reference the same visual model at distinct attachment nodes.
    slots = ((0x80, 0xe7f88e90, None), (0x90, 0x23569738, None),
             (0xa0, 0x57520abf, None), (0x78, 0x4d25685a, 0x90812728))
    result = {}
    for model, index in struct.iter_unpack("<QQ", data[:0x17e0]):
        if model not in models:
            continue
        if index >= 192:
            raise ValueError("Invalid prop hierarchy index")
        links = []
        for offset, parent, child in slots:
            resource, = struct.unpack_from("<Q", data, 0x17e0+index*0x1308+offset)
            if resource:
                links.append((resource, parent, child))
        if links:
            result[model] = links
    return result


def _binds(data):
    """Map node hashes to their authored unit-space matrices."""
    joints = _u32(data, 0x34)
    count = _u32(data, joints)
    if not joints or not count or joints+16+136*count > len(data):
        raise ValueError("Invalid prop joint table")
    poses = np.frombuffer(data, "<f4", count*16, joints+16+64*count).reshape(count, 4, 4)
    keys = struct.unpack_from(f"<{count}I", data, joints+16+132*count)
    return dict(zip(keys, poses))


def _root(unit):
    pose = _pose(unit["pose"]).astype(np.float32)
    rot = matrix(quaternion(pose[None, :3, :3]))
    # The normalized basis is converted back into a pose. Preserve its
    # measured single-precision scale when rebuilding from the rotation.
    normalized = rot*(1/_scale(rot))[:, :, None]
    pose[:3, :3] = (rot*_scale(normalized)[:, :, None])[0]
    return pose


def scene_props(settings, units, levels, fields, seed, entities, level_dir=None):
    """Yield (model hash, source marker ID, initial pose) for ordinary missions.

    The input units are independent level and prefab rows. Only direct model
    references and their bind transforms are expanded, without simulating
    animation, collision response or runtime customization.
    """
    if not entities or not Path(entities).is_file():
        return
    sites, pickups = _sites(settings, units, levels, level_dir)
    quotas = _quotas(entities, fields["difficulty"])
    # The first pool is drawn without replacement. With enough slots and
    # strictly positive weights every candidate is selected, regardless of
    # draw order. Its models keep their authored pose until physics starts.
    if len(pickups) <= quotas[0] and all(s.weight > 0 for s in pickups):
        for site in pickups:
            yield site.model, site.unit["id"], _pose(site.unit["pose"])
    chosen = list(_select(sites, seed, len(pickups), quotas))
    children = _children(entities, {s.model for s in chosen})
    required = set(children) | {k for links in children.values() for k, _, node in links if node}
    binds = {k: _binds(v[".main"]) for k, v in _extract(required, "unit", settings).items()}
    for site in chosen:
        pose = _root(site.unit)
        yield site.model, site.unit["id"], pose
        for resource, parent, child in children.get(site.model, ()):
            local = binds[site.model].get(parent)
            if local is None:
                continue
            # Resolve the parent node in world space before applying the
            # child's inverse bind. Reassociating changes float32 translation.
            world = compose(local, pose)
            if child is not None:
                anchor = binds[resource].get(child)
                if anchor is None:
                    continue
                world = compose(np.linalg.inv(anchor), world)
            yield resource, site.unit["id"], world
