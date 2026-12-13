"""Match F9 decal boxes to the material overrides in their captured levels.

Run python decal_bindings.py captures/<id> to print the audit as JSON. Only
the main payloads of the captured levels and their referenced prefabs are
extracted, in a temporary directory. A package override does not prove the
runtime material was unchanged.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np


DECAL_HASH = "0x1b798f4f99a0b8c8"  # core/stingray_renderer/helper_units/decals/decal_box
SLOT = 0x130F2A92  # high 32 bits of Stingray IdString64("decal"), also the g_box material slot
XY_LIMIT_M = .001
BASIS_LIMIT = .0001


def _json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{16}", value):
        raise ValueError("Invalid level resource ID")
    return value.lower()


def _levels(keys, cfg, kind="level"):
    """Use the embedded resource ID for both named and hash-only Filediver outputs."""
    id_offset = {"level": 0xf0, "prefab": 8}[kind]
    keys = sorted(keys)
    found = {}
    game, tool = Path(cfg["game"]).resolve(), Path(cfg["filediver"]).resolve()
    for start in range(0, len(keys), 256):
        batch = keys[start:start + 256]
        pattern = batch[0] if len(batch) == 1 else "{" + ",".join(batch) + "}"
        with TemporaryDirectory() as tmp:
            run = subprocess.run([str(tool), "-g", str(game), "-o", tmp, "-T", kind,
                                  f"--{kind}-format", "raw", "--raw-format", "main", "-i", pattern],
                                 cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 timeout=300, encoding="utf-8", errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if run.returncode:
                raise ValueError(f"Filediver {kind} extraction failed: {run.stdout[-500:]}")
            for file in Path(tmp).rglob(f"*.{kind}.main"):
                raw = file.read_bytes()
                if len(raw) < id_offset + 8:
                    raise ValueError(f"Truncated {kind} payload")
                key = f"0x{struct.unpack_from('<Q', raw, id_offset)[0]:016x}"
                if key not in batch:
                    raise ValueError(f"Unexpected embedded {kind} ID")
                if key in found and found[key] != raw:
                    raise ValueError(f"Conflicting raw {kind} data for {key}")
                found[key] = raw
    return found


def _pose(data):
    pose = np.asarray(data, dtype=float).reshape(4, 4)
    if not np.isfinite(pose).all() or not np.allclose(pose[:, 3], [0, 0, 0, 1], atol=1e-5):
        raise ValueError("Invalid captured decal or stamp pose")
    return pose


def _local(values):
    # Stingray stores its basis vectors as rows. Apply signed local scale
    # before the parent rotation so mirrored and nonuniform decals stay distinct.
    px, py, pz, x, y, z, w, sx, sy, sz = values
    if not np.isfinite(values).all() or abs(x*x + y*y + z*z + w*w - 1) > .001:
        raise ValueError("Invalid local decal transform")
    m = np.eye(4)
    m[:3, :3] = [[1-2*(y*y+z*z), 2*(x*y+w*z), 2*(x*z-w*y)],
                 [2*(x*y-w*z), 1-2*(x*x+z*z), 2*(y*z+w*x)],
                 [2*(x*z+w*y), 2*(y*z-w*x), 1-2*(x*x+y*y)]]
    m[:3, :3] *= np.array([sx, sy, sz])[:, None]
    m[3, :3] = [px, py, pz]
    return m


def _parse_level(key, raw):
    """Read only the direct unit records. Nested prefabs have their own format."""
    if (len(raw) < 0x100 or struct.unpack_from("<I", raw)[0] != 0x014A1A7F
            or struct.unpack_from("<Q", raw, 0xf0)[0] != int(key, 16)):
        raise ValueError(f"Unrecognized level header or mismatched ID for {key}")
    count = struct.unpack_from("<I", raw, 4)[0]
    start, end = struct.unpack_from("<II", raw, 0xb4)
    if start < 0x100 + 96*count or not start + 4 <= end <= len(raw):
        raise ValueError(f"Invalid unit or material table bounds for {key}")
    overrides = {}
    cursor = start + 4
    for _ in range(struct.unpack_from("<I", raw, start)[0]):
        if cursor + 8 > end:
            raise ValueError("Truncated material override entry")
        index, slots = struct.unpack_from("<II", raw, cursor)
        cursor += 8
        if index >= count or cursor + 12*slots > end:
            raise ValueError("Invalid material override index or slot count")
        for _ in range(slots):
            slot, material = struct.unpack_from("<IQ", raw, cursor)
            if slot == SLOT:
                if index in overrides or not material:
                    raise ValueError("Ambiguous or empty decal slot override")
                overrides[index] = (f"0x{material:016x}", cursor + 4)
            cursor += 12
    if cursor != end:
        raise ValueError("Unexpected material override table layout")
    records = []
    for index in range(count):
        off = 0x100 + 96*index
        if struct.unpack_from("<Q", raw, off + 16)[0] != int(DECAL_HASH, 16):
            continue
        pose = _local(struct.unpack_from("<10f", raw, off + 32))
        records.append((index, pose, overrides.get(index)))
    return records


def _u32(data, at):
    if at + 4 > len(data):
        raise ValueError("Truncated prefab table")
    return struct.unpack_from("<I", data, at)[0]


def _id(data, at):
    if at + 8 > len(data):
        raise ValueError("Truncated resource ID")
    return f"0x{struct.unpack_from('<Q', data, at)[0]:016x}"


def _unit_id(unit):
    value = unit.get("unit_id")
    if isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{16}", value):
        return int(value, 16) or None
    return None


def _entries(data, field, size):
    """Prefab unit and material tables hold offsets relative to their table."""
    table = _u32(data, field)
    if not table:
        return []
    count = _u32(data, table)
    end = table + 4 + 4*count
    if table < 56 or end > len(data):
        raise ValueError("Invalid prefab table")
    offsets = []
    for cursor in range(table + 4, end, 4):
        entry = table + _u32(data, cursor)
        if entry < end or entry + size > len(data):
            raise ValueError("Invalid prefab entry offset")
        offsets.append(entry)
    return offsets


def _references(data, start, count, base=0):
    # Both the level and prefab reference tables use 72-byte records.
    if start + count*72 > len(data):
        raise ValueError("Truncated prefab reference list")
    return [(base + pos, _local(struct.unpack_from("<10f", data, pos + 16)), _id(data, pos + 8))
            for pos in range(start, start + 72*count, 72)]


@dataclass
class _Prefab:
    key: str
    base: int  # embedded prefab offset within the level, or 0 for a separate payload
    records: list
    links: list


def _embedded_namespace(data, units, observed):
    """Embedded prefabs have their own namespace, absent from the level header.

    Accept an XOR key only if at least three different source records agree
    with live IDs of the same resource types, including a non-decal sibling.
    Repeated instances of one record provide only one vote.
    """
    votes = defaultdict(dict)
    for pos in units:
        record, resource = struct.unpack_from("<Q", data, pos)[0], _id(data, pos + 8)
        if not record:
            continue
        for uid in observed.get(resource, ()):
            votes[record ^ uid][record] = resource
    keys = [key for key, evidence in votes.items()
            if key and len(evidence) >= 3 and DECAL_HASH in evidence.values() and len(set(evidence.values())) > 1]
    return keys[0] if len(keys) == 1 else None


def _prefab(data, key, base=0, observed=None):
    if (len(data) < 56 or _u32(data, 0) != 0x401b or _u32(data, 4) not in (0, 1)
            or _id(data, 8) != key or (base and _u32(data, 4) != 1)):
        raise ValueError(f"Invalid prefab header for {key}")
    units = _entries(data, 0x10, 112)
    # Group expansion indexes the serialized array, but material overrides
    # retain the authored unit index at +0x58. Sorting can permute the two.
    authored = {i: _u32(data, pos + 0x58) for i, pos in enumerate(units)
                if _id(data, pos + 8) == DECAL_HASH}
    decal_indices = set(authored.values())
    if any(index >= len(units) for index in decal_indices):
        raise ValueError("Invalid authored prefab decal index")
    overrides = {}
    for entry in _entries(data, 0x2c, 24):
        index, slots, slot, reserved, material = struct.unpack_from("<IIIIQ", data, entry)
        if index >= len(units):
            raise ValueError("Invalid prefab unit index")
        if index not in decal_indices:
            continue
        if slots != 1 or reserved or index in overrides:
            raise ValueError("Unsupported prefab decal override")
        if slot == SLOT and material:
            overrides[index] = (f"0x{material:016x}", base + entry + 16)
    records, namespace = [], None
    if overrides:
        namespace = _embedded_namespace(data, units, observed or {}) if base else int(key, 16)
    for i, index in authored.items():
        pos = units[i]
        record = struct.unpack_from("<Q", data, pos)[0]
        uid = record ^ namespace if record and namespace else None
        records.append((i, _local(struct.unpack_from("<10f", data, pos + 32)), overrides.get(index), uid))
    links = []
    refs = _u32(data, 0x18)
    if refs:
        if refs < 56 or _u32(data, refs + 4) != 8:
            raise ValueError("Invalid nested prefab reference header")
        links = _references(data, refs + 8, _u32(data, refs), base)
    return _Prefab(key, base, records, links)


def _roots(key, data, observed=None):
    if len(data) < 0x100 or _u32(data, 0) != 0x014a1a7f or _id(data, 0xf0) != key:
        raise ValueError(f"Invalid level header for {key}")
    count, start, embedded = struct.unpack_from("<III", data, 0x6c)
    if (count or embedded) and start < 0x100:
        raise ValueError("Missing level prefab records")
    roots = _references(data, start, count)
    poses, table, end = struct.unpack_from("<III", data, 0x7c)
    if embedded and not (start + (count + embedded)*72 <= poses
                         and poses + embedded*4 <= table and table + embedded*8 <= end <= len(data)):
        raise ValueError("Invalid embedded prefab table bounds")
    for i in range(embedded):
        pos = _u32(data, poses + 4*i)
        offset, size = struct.unpack_from("<II", data, table + 8*i)
        if pos != start + (count + i)*72 or offset < table + embedded*8 or offset + size > end:
            raise ValueError("Invalid embedded prefab offset")
        parent = _local(struct.unpack_from("<10f", data, pos + 8))
        roots.append((pos, parent, _prefab(data[offset:offset + size], key, offset, observed)))
    return roots


def _walk(links, external, parent, trail=(), visited=()):
    for at, local, target in links:
        if isinstance(target, str):
            if target in visited:
                raise ValueError("Cyclic prefab reference")
            prefab = external[target]
        else:
            prefab = target
        matrix, path = local @ parent, trail + (at,)
        for index, unit_pose, override, uid in prefab.records:
            yield prefab.key, prefab.base, index, override, unit_pose @ matrix, path, uid, unit_pose
        yield from _walk(prefab.links, external, matrix, path, visited + (prefab.key,))


def _aligned_match(authored, live, local):
    """A terrain tilt must be a proper rotation, preserving scale and shear.

    The game can align either the box or its parent. In the latter case
    remove the authored box offset before checking the pivot's world XY.
    """
    try:
        rotation = np.linalg.solve(authored[:3, :3], live[:3, :3])
        if (np.linalg.det(rotation) <= 0 or
                not np.allclose(rotation @ rotation.T, np.eye(3), atol=BASIS_LIMIT, rtol=0)):
            return None
        delta = authored - live
        xy = float(np.linalg.norm(delta[3, :2]))
        if xy <= XY_LIMIT_M:
            return "unit_id_and_box_xy", xy
        pivot = float(np.linalg.norm(np.linalg.solve(local, delta)[3, :2]))
        if pivot <= XY_LIMIT_M:
            return "unit_id_and_prefab_pivot_xy", pivot
    except np.linalg.LinAlgError:
        pass
    return None


def _bind_prefabs(units, levels, payloads, load, digests, prefab_digests, scene):
    """Match level-zero boxes only if all possible stamp parents are available."""
    keys = {_hash(stamp["hash"]) for stamp in levels.values()}
    if not keys.issubset(payloads):
        return []
    observed = defaultdict(set)
    for unit in scene["units"]:
        if not unit.get("level") and (uid := _unit_id(unit)):
            observed[unit["hash"].lower()].add(uid)
    roots = {key: _roots(key, payloads[key], observed) for key in keys}
    wanted = set()
    for links in roots.values():
        for _, _, target in links:
            if isinstance(target, str):
                wanted.add(target)
            else:
                wanted.update(ref for _, _, ref in target.links)
    external = {}
    while wanted:
        data = load(wanted) if load else {}
        if not wanted.issubset(data):
            return []
        for key in wanted:
            external[key] = _prefab(data[key], key)
            prefab_digests[key] = hashlib.sha256(data[key]).hexdigest()
        wanted = {k for prefab in external.values() for _, _, k in prefab.links} - external.keys()
    for key in keys:
        digests[key] = hashlib.sha256(payloads[key]).hexdigest()
    # A repeated stamp can reference alternative generation groups at identical
    # transforms. Keep every path, accepting ties only for the exact same
    # stamp, source resource, unit index and material slot in that resource.
    local = {k: list(_walk(links, external, np.eye(4))) for k, links in roots.items()}
    candidates, by_id = [], defaultdict(list)
    for level, stamp in levels.items():
        key = _hash(stamp["hash"])
        if not local[key]:
            continue
        parent = _pose(stamp["pose"])
        for src, base, index, override, pose, path, uid, unit_pose in local[key]:
            if uid:
                by_id[uid].append((len(candidates), unit_pose))
            candidates.append(((level, key, src, base, index, override), pose @ parent, path))
    if not candidates:
        return []
    poses = np.asarray([row[1] for row in candidates])
    selected, uses = [], Counter()
    for unit in units:
        pose = _pose(unit["pose"])
        xy = np.linalg.norm(poses[:, 3, :2] - pose[3, :2], axis=1)
        near = np.flatnonzero(xy <= XY_LIMIT_M)
        basis = np.abs(poses[near, :3, :3] - pose[:3, :3]).max(axis=(1, 2))
        indices = near[basis <= BASIS_LIMIT]
        alignment = {}
        if not len(indices):
            for i, unit_pose in by_id.get(_unit_id(unit), ()):
                match = _aligned_match(poses[i], pose, unit_pose)
                if match:
                    alignment[i] = match
            indices = np.asarray(list(alignment), dtype=int)
        uses.update(indices)
        if not len(indices) or len({candidates[i][0] for i in indices}) != 1:
            continue
        basis_error = float(np.abs(poses[indices, :3, :3] - pose[:3, :3]).max())
        evidence = dict(confidence=("unique_prefab_xy_and_basis_match" if len(indices) == 1
                                    else "same_prefab_slot_xy_and_basis_match"))
        if alignment:
            if len({kind for kind, _ in alignment.values()}) != 1:
                continue
            evidence = dict(confidence=alignment[indices[0]][0],
                            alignment_xy_error_m=max(v[1] for v in alignment.values()))
        selected.append((unit, indices, float(xy[indices].max()), basis_error, evidence))
    result = []
    for unit, indices, xy, basis, evidence in selected:
        (level, key, src, base, index, override), world, _ = candidates[indices[0]]
        if (not override or any(uses[i] != 1 for i in indices)
                or np.ptp(poses[indices, 3, 2]) > XY_LIMIT_M):
            continue
        result.append(dict(id=unit["id"], unit_id=unit.get("unit_id"), level=0, stamp_level=level,
                           level_hash=key, level_unit_index=None, prefab_hash=src, prefab_offset=base,
                           prefab_unit_index=index, reference_paths=[list(candidates[i][2]) for i in indices],
                           material=override[0], material_offset=override[1], slot=f"0x{SLOT:08x}",
                           pose=unit["pose"], xy_error_m=xy, basis_error=basis,
                           z_adjustment_m=float(_pose(unit["pose"])[3, 2] - world[3, 2]),
                           **evidence))
    return result


def _generated_prefabs(units, levels, payloads, load, digests, prefab_digests):
    """Bind chosen records directly by their static indices, including stacked boxes."""
    if not units:
        return []
    external = {_hash(u["prefab_hash"]) for u in units if u["prefab_offset"] == 0}
    raw = load(external) if external else {}
    records, bindings = {}, []

    def index(prefab):
        records[prefab.key, prefab.base] = {i: override for i, _, override, _ in prefab.records}

    for key in external:
        index(_prefab(raw[key], key))
        prefab_digests[key] = hashlib.sha256(raw[key]).hexdigest()
    for unit in units:
        level = unit["stamp_index"]+1
        key = _hash(levels[level]["hash"])
        src, base = _hash(unit["prefab_hash"]), unit["prefab_offset"]
        if base:
            if src != key:
                raise ValueError("Embedded decal belongs to a different level")
            if (src, base) not in records:
                data = payloads[key]
                digests[key] = hashlib.sha256(data).hexdigest()
                for _, _, obj in _roots(key, data):
                    if not isinstance(obj, str):
                        index(obj)
        pos = unit["source_index"]
        offsets = records.get((src, base), {})
        if pos not in offsets:
            raise ValueError("Invalid authored decal index")
        if not offsets[pos]:
            continue
        material, offset = offsets[pos]
        bindings.append(dict(id=unit["id"], unit_id=unit.get("unit_id"), level=0, stamp_level=level,
                             level_hash=key, level_unit_index=None, prefab_hash=src, prefab_offset=base,
                             prefab_unit_index=pos, material=material, material_offset=offset,
                             slot=f"0x{SLOT:08x}", pose=unit["pose"], confidence="generated_prefab_index"))
    return bindings


def _groups(scene, stamps):
    levels, boxes = {}, defaultdict(list)
    for stamp in stamps["levels"]:
        level = stamp["world_index"] + 1  # preserve holes in the captured world array
        if level <= 0 or level in levels:
            raise ValueError("Invalid or duplicate stamp world_index")
        levels[level] = stamp
    for unit in scene["units"]:
        if unit["hash"].lower() == DECAL_HASH:
            boxes[unit.get("level", 0)].append(unit)
    return levels, boxes


def bind_decals(scene, stamps, payloads, *, prefab_loader=None):
    """Return auditable, one-to-one level matches. Never synthesize missing units."""
    levels, boxes = _groups(scene, stamps)
    total = sum(map(len, boxes.values()))
    unowned = len(boxes.get(0, ()))
    reasons = Counter()
    parsed, digests, bindings, prefab_digests = {}, {}, [], {}
    for level, units in boxes.items():
        if not level:
            continue
        if str(scene.get("build")) != "25480438":
            reasons["unsupported_build"] += len(units)
            continue
        if level not in levels:
            reasons["missing_stamp"] += len(units)
            continue
        stamp = levels[level]
        key = _hash(stamp["hash"])
        if key not in payloads:
            reasons["missing_level_resource"] += len(units)
            continue
        if key not in parsed:
            parsed[key] = _parse_level(key, payloads[key])
            digests[key] = hashlib.sha256(payloads[key]).hexdigest()
        base = _pose(stamp["pose"])
        candidates = [(i, local @ base, override) for i, local, override in parsed[key]]
        options = []
        uses = Counter()
        for unit in units:
            pose = _pose(unit["pose"])
            matches = []
            for index, candidate, override in candidates:
                xy = float(np.linalg.norm(pose[3, :2] - candidate[3, :2]))
                basis = float(np.max(np.abs(pose[:3, :3] - candidate[:3, :3])))
                # Height is adjusted when the level is placed on mission terrain.
                # Preserve live Z and report its difference from the authored Z.
                if xy <= XY_LIMIT_M and basis <= BASIS_LIMIT:
                    matches.append((index, override, xy, basis, float(pose[3, 2] - candidate[3, 2])))
            confidence = "unique_level_xy_and_basis_match"
            if len(matches) > 1 and (uid := _unit_id(unit)):
                # In build 25480438 the record's first uint64 is namespaced
                # by XOR with the level ID. This distinguishes stacked boxes.
                record = uid ^ int(key, 16)
                exact = [m for m in matches if record and
                         struct.unpack_from("<Q", payloads[key], 0x100 + 96*m[0])[0] == record]
                if len(exact) == 1:
                    matches = exact
                    confidence = "level_unit_id_xy_and_basis_match"
            uses.update(m[0] for m in matches)
            options.append((unit, matches, confidence))
        for unit, matches, confidence in options:
            if not matches:
                reasons["no_transform_match"] += 1
            elif len(matches) != 1 or uses[matches[0][0]] != 1:
                reasons["ambiguous_transform"] += 1
            else:
                index, override, xy, basis, adjustment = matches[0]
                if not override:
                    reasons["no_slot_override"] += 1
                    continue
                material, offset = override
                bindings.append(dict(id=unit["id"], unit_id=unit.get("unit_id"), level=level,
                                     level_hash=key, level_unit_index=index, material=material,
                                     slot=f"0x{SLOT:08x}", material_offset=offset, pose=unit["pose"],
                                     xy_error_m=xy, basis_error=basis, z_adjustment_m=adjustment,
                                     confidence=confidence))
    if unowned and str(scene.get("build")) == "25480438":
        if scene.get("source") == "independent_generation" and all("prefab_hash" in u for u in boxes[0]):
            extra = _generated_prefabs(boxes[0], levels, payloads, prefab_loader, digests, prefab_digests)
        else:
            extra = _bind_prefabs(boxes[0], levels, payloads, prefab_loader, digests, prefab_digests, scene)
        bindings.extend(extra)
    else:
        extra = []
    if unowned > len(extra):
        reason = ("no_slot_override" if scene.get("source") == "independent_generation" and
                  all("prefab_hash" in u for u in boxes[0]) else "no_captured_level")
        reasons[reason] += unowned - len(extra)
    return dict(total=total, level_zero=unowned, matched=len(bindings), unresolved=total - len(bindings),
                unresolved_reasons=dict(reasons), runtime_material_verified=False,
                material_counts=dict(Counter(b["material"] for b in bindings)), level_sha256=digests,
                prefab_sha256=prefab_digests,
                xy_limit_m=XY_LIMIT_M, basis_limit=BASIS_LIMIT, bindings=bindings)


def resolve_decals(scene, source, cfg):
    """Read the capture's original stamps.json and extract only the needed levels."""
    path = Path(source) / "stamps.json"
    stamps = _json(path) if path.exists() else {"levels": []}
    levels, boxes = _groups(scene, stamps)
    wanted = {_hash(levels[i]["hash"]) for i in levels if i in boxes or boxes.get(0)}
    payloads = _levels(wanted, cfg) if wanted and str(scene.get("build")) == "25480438" else {}
    return bind_decals(scene, stamps, payloads, prefab_loader=lambda ids: _levels(ids, cfg, "prefab"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--settings", type=Path, default=Path(__file__).with_name("settings.json"))
    args = parser.parse_args()
    report = resolve_decals(_json(args.source / "scene.json"), args.source, _json(args.settings))
    print(json.dumps(report, allow_nan=False, indent=2))
