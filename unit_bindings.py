"""Associate rigid Filediver parts with captured UnitMesh and UnitWorldPose.

Filediver --model-no-bones bakes bind matrices into the Z-up vertices of the
supported units. All matrices here use game metres and row vectors. Apply
export_scene.positions only after resolving a part's complete placement.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory

import numpy as np

from mod.read_nodes import BOUND, NAME_READ, PARENT, WORLD, LOCAL
from terrain_materials import _pattern, _resource, _run


_LOG = logging.getLogger(__name__)
_BASIS = np.diag([1., -1., 1., 1.])
_AABB_TOLERANCE = 1.e-4  # metres


def _thin(name):
    if re.fullmatch(r"0x[0-9a-fA-F]{8}", name):
        return int(name, 16)
    return int(_resource(name)[:10], 16)


@dataclass
class _Mesh:
    key: int
    node: int
    aabb_node: int
    skin: int
    bounds: np.ndarray
    slots: tuple
    groups: tuple = ()


@dataclass
class _Resource:
    key: str
    bind: np.ndarray
    parents: np.ndarray
    names: np.ndarray
    meshes: list
    main: bytes = field(default=b"", repr=False)


@dataclass
class CompiledParts:
    key: str
    node_count: int = 0
    mesh_count: int = 0
    parents: tuple = ()
    rigid_only: bool = False
    parts: dict = field(default_factory=dict)
    reasons: Counter = field(default_factory=Counter)
    runtime: Counter = field(default_factory=Counter)


def _u32(data, offset):
    if offset + 4 > len(data):
        raise ValueError("Truncated unit field")
    return struct.unpack_from("<I", data, offset)[0]


def _parse_unit(key, data):
    # Filediver stingray/unit JointList and MeshInfoList for game build 25480438.
    if len(data) < 116 or _u32(data, 0x2c) != 10800438:
        raise ValueError("Unsupported unit version")
    joints, table = _u32(data, 0x34), _u32(data, 0x64)
    n, count = _u32(data, joints), _u32(data, table)
    if (min(joints, table) < 116 or not 0 < n <= 65535 or not 0 < count <= 65535
            or joints + 16 + 136*n > len(data) or table + 4 + 8*count > len(data)):
        raise ValueError("Invalid unit table bounds")
    offset = joints + 16
    local = np.frombuffer(data, "<f4", 16*n, offset).reshape(n, 16)
    bind = np.frombuffer(data, "<f4", 16*n, offset + 64*n).reshape(n, 4, 4).astype(float)
    parents = np.frombuffer(data, "<u2", 2*n, offset + 128*n).reshape(n, 2)[:, 1]
    names = np.frombuffer(data, "<u4", n, offset + 132*n)
    if (parents[0] != 0 or np.any(parents[1:] >= np.arange(1, n))
            or not np.isfinite(bind).all() or not np.allclose(bind[0], np.eye(4), atol=1e-6)
            or not np.allclose(bind[:, :, 3], [0, 0, 0, 1], atol=1e-6)):
        raise ValueError("Invalid unit bind graph")
    # Verify the accumulated matrices independently using local R, T, S.
    reconstructed = np.tile(np.eye(4), (n, 1, 1))
    reconstructed[:, :3, :3] = local[:, :9].reshape(n, 3, 3) * local[:, 12:15, None]
    reconstructed[:, 3, :3] = local[:, 9:12]
    if not np.allclose(reconstructed @ bind[parents], bind, atol=1e-4, rtol=0):
        raise ValueError("Unit local poses disagree with bind matrices")

    meshes = []
    for i in range(count):
        start = table + _u32(data, table + 4 + 4*i)
        name = _u32(data, table + 4 + 4*(count + i))
        if start < table + 4 + 8*count or start + 128 > len(data) or _u32(data, start + 40) != name:
            raise ValueError("Invalid unit mesh table or conflicting name keys")
        aabb, transform, _, skin = struct.unpack_from("<IIIi", data, start + 44)
        if transform >= n or aabb >= n:
            raise ValueError("Invalid mesh transform index")
        slots, slot_offset = struct.unpack_from("<II", data, start + 104)
        if slot_offset < 128 or start + slot_offset + slots*4 > len(data):
            raise ValueError("Invalid unit material slot table")
        keys = struct.unpack_from(f"<{slots}I", data, start + slot_offset)
        bounds = np.frombuffer(data, "<f4", 6, start + 8).reshape(2, 3)
        # Optional evidence for a mesh with one omitted material. Bad or
        # absent group metadata must never enable the full-buffer fallback.
        n_groups, group_offset = struct.unpack_from("<II", data, start + 120)
        groups = ()
        if (n_groups == slots and group_offset >= slot_offset + 4*slots
                and start + group_offset + 24*n_groups <= len(data)):
            groups = tuple(struct.unpack_from("<6I", data, start + group_offset + 24*j)
                           for j in range(n_groups))
        meshes.append(_Mesh(name, transform, aabb, skin, bounds, keys, groups))
    return _Resource(key, bind, parents, names, meshes, data)


def prepare_bindings(cfg, resource_keys):
    """Read only .unit.main metadata for the requested resources, once per job."""
    ids = sorted({h for h in resource_keys if re.fullmatch("0x[0-9a-f]{16}", h)})
    result = {}
    for i in range(0, len(ids), 400):
        batch = set(ids[i:i+400])
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            _run(cfg["game"], cfg["filediver"], out, "unit", _pattern(batch),
                 "--model-format", "raw", "--raw-format", "main")
            for path in out.rglob("*.unit.main"):
                key = _resource(path.relative_to(out).as_posix().removesuffix(".unit.main"))
                if key not in batch:
                    continue
                try:
                    result[key] = _parse_unit(key, path.read_bytes())
                except (ValueError, OSError) as exc:
                    _LOG.warning("No verified bind data for %s: %s", key, exc)
    return result


def _check_bounds(model, parts, mesh, inverse):
    # Primitive accessors can contain unrelated vertices from shared buffers.
    # Compute one box over just the indexed triangles of this mesh.
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for primitive, world in parts:
        if (not np.array_equal(world, _BASIS)
                or primitive.get("extras", {}).get("slot") not in {f"0x{k:08x}" for k in mesh.slots}):
            return False
        xyz = model.array(primitive["attributes"]["POSITION"])
        if "indices" in primitive:
            used = np.unique(model.array(primitive["indices"]))
            if not len(used) or used[0] < 0 or used[-1] >= len(xyz):
                return False
            xyz = xyz[used]
        if not len(xyz):
            return False
        local = xyz @ inverse[:3, :3] + inverse[3, :3]
        lo, hi = np.minimum(lo, local.min(0)), np.maximum(hi, local.max(0))
    return np.allclose([lo, hi], mesh.bounds, rtol=0, atol=_AABB_TOLERANCE)


def _shared_bounds(model, parts, mesh, inverse):
    """Verify a shared vertex buffer when one material's faces are absent.

    Filediver can omit one material but retain its vertices. The disk groups
    must prove that every material uses the same complete range. Filediver
    rebases indices to that range and can duplicate it for each primitive.
    """
    groups = getattr(mesh, "groups", ())
    if (len(groups) != len(parts) + 1 or len(groups) != len(mesh.slots)
            or len(set(mesh.slots)) != len(groups)):
        return False
    first, count = groups[0][1:3]
    next_index = groups[0][3]
    expected = {}
    for i, (slot, start, size, offset, indices, group) in enumerate(groups):
        if (slot != i or group != 0 or (start, size) != (first, count)
                or not indices or indices % 3 or offset != next_index):
            return False
        expected[f"0x{mesh.slots[i]:08x}"] = indices
        next_index += indices
    slots = [p.get("extras", {}).get("slot") for p, _ in parts]
    if slots != [slot for slot in expected if slot in slots]:
        return False
    positions = None
    for (primitive, world), slot in zip(parts, slots):
        if not np.array_equal(world, _BASIS) or "indices" not in primitive:
            return False
        xyz = model.array(primitive["attributes"]["POSITION"])
        raw = model.array(primitive["indices"])
        if (xyz.shape != (count, 3) or raw.dtype.kind != "u" or raw.size != expected[slot]
                or raw.max() >= count or (positions is not None and not np.array_equal(positions, xyz))):
            return False
        positions = xyz
    local = positions @ inverse[:3, :3] + inverse[3, :3]
    return np.allclose([local.min(0), local.max(0)], mesh.bounds, rtol=0, atol=_AABB_TOLERANCE)


def compile_parts(model, resource):
    """Check names, slots, bind pose and geometry once per GLB, before instancing."""
    groups = defaultdict(list)
    for name, primitive, world in model.parts("unit"):
        groups[name].append((primitive, world))
    compiled = CompiledParts(resource.key if resource else "")
    roots = model.doc["scenes"][model.doc.get("scene", 0)]["nodes"]
    tags = [model.doc["nodes"][i].get("extras", {}).get("hash") for i in roots]
    if not resource or tags != [resource.key + ".unit"]:
        compiled.reasons["missing" if not resource else "resource_mismatch"] = len(groups)
        return compiled
    compiled.node_count = len(resource.bind)
    compiled.mesh_count = len(resource.meshes)
    compiled.parents = tuple(map(int, resource.parents))
    compiled.rigid_only = all(m.skin == -1 for m in resource.meshes)
    disk = defaultdict(list)
    for mesh in resource.meshes:
        disk[mesh.key].append(mesh)
    hashes = Counter(_thin(name) for name in groups)
    for name, parts in groups.items():
        key = _thin(name)
        if any(any(k.startswith(("JOINTS_", "WEIGHTS_")) for k in p["attributes"]) for p, _ in parts):
            compiled.reasons["nonrigid"] += 1
            continue
        if not name or key not in disk:
            compiled.reasons["missing"] += 1
            continue
        if hashes[key] != 1 or len(disk[key]) != 1 or np.count_nonzero(resource.names == key) != 1:
            compiled.reasons["ambiguous"] += 1
            continue
        mesh = disk[key][0]
        node = mesh.node
        if mesh.skin != -1:
            compiled.reasons["nonrigid"] += 1
            continue
        if mesh.aabb_node != node or resource.names[node] != key:
            compiled.reasons["node_mismatch"] += 1
            continue
        bind = resource.bind[node]
        if np.linalg.matrix_rank(bind[:3, :3]) != 3:
            compiled.reasons["nonrigid"] += 1
            continue
        inverse = np.linalg.inv(bind)
        if not _check_bounds(model, parts, mesh, inverse) and not _shared_bounds(model, parts, mesh, inverse):
            compiled.reasons["geometry_mismatch"] += 1
            continue
        compiled.parts[name] = (key, node, int(resource.parents[node]), inverse)
    return compiled


def matches_hierarchy(graph, parents):
    """Validate every disk edge against both live transform streams.

    Early captures interpreted UnitSceneGraphParent as a packed field. Their
    flagged non-root values are -1 for parent 0 and 0 for parent 1. Accept
    this signature only with full numerical evidence for the disk hierarchy.
    """
    p = np.asarray(parents, dtype=np.int64)
    if (len(p) != len(graph) or len(p) < 2 or p[0] != 0 or np.any(p < 0)
            or np.any(p[1:] >= np.arange(1, len(p)))
            or not np.all(graph["flags"] & WORLD) or not np.all(graph["flags"][1:] & LOCAL)):
        return False
    marked = (graph["flags"] & PARENT) != 0
    if not np.array_equal(graph["parent"][1:][marked[1:]], p[1:][marked[1:]]):
        if (marked[0] or not np.array_equal(marked[1:], p[1:] <= 1)
                or not np.array_equal(graph["parent"][marked], p[marked] - 1)):
            return False
    local = graph["local"][1:].astype(float)
    m = np.tile(np.eye(4), (len(local), 1, 1))
    m[:, :3, :3] = local[:, :9].reshape(-1, 3, 3) * local[:, 12:15, None]
    m[:, 3, :3] = local[:, 9:12]
    delta = np.abs(m @ graph["world"][p[1:]] - graph["world"][1:])
    return bool(delta[:, :3].max() < 1e-5 and delta[:, 3].max() < 1e-4)


def resolve_parts(compiled, unit_record, node_data, hierarchy_names=None):
    """Return verified replacements only. Unlisted names keep the old root pose.

    Look up runtime meshes by their validated name keys. Neither their ordinal
    nor their visibility byte determines a node or authorizes hiding geometry.
    """
    stats = compiled.runtime
    if not compiled.parts:
        return {}
    if node_data is None or unit_record["hash"] != compiled.key:
        stats["missing"] += len(compiled.parts)
        return {}
    if str(node_data.metadata["build"]) != "25480438":
        stats["build_mismatch"] += len(compiled.parts)
        return {}
    uid = unit_record["id"]
    rows = node_data.unit_meshes(uid)
    nodes = node_data.unit_nodes(uid)
    if len(rows) != compiled.mesh_count or len(nodes) != compiled.node_count:
        stats["missing"] += len(compiled.parts)
        return {}
    root = np.asarray(unit_record["pose"], dtype="<f4").reshape(4, 4)
    if not nodes[0]["flags"] & WORLD or not np.array_equal(nodes[0]["world"], root):
        stats["root_mismatch"] += len(compiled.parts)
        return {}
    by_name = defaultdict(list)
    for row in rows:
        if row["flags"] & NAME_READ:
            by_name[int(row["name_key"])].append(row)
    poses = {}
    # In old recordings a static mesh with a null graph pointer has no
    # runtime name. Its unique disk joint is usable only if the *whole* unit
    # has empty mesh rows, no skin, and a verified local-to-world hierarchy.
    static = (compiled.rigid_only and not by_name and not np.any(rows["flags"])
              and np.all(rows["node"] == -1))
    graph_ok = None
    for name, (key, node, parent, inverse) in compiled.parts.items():
        candidates = by_name.get(key)
        if not candidates and not static:
            stats["missing"] += 1
            continue
        if candidates and len(candidates) != 1:
            stats["ambiguous"] += 1
            continue
        live = nodes[node]
        if (not static and not candidates[0]["flags"] & BOUND) or not live["flags"] & WORLD:
            stats["missing"] += 1
            continue
        if not static and int(candidates[0]["node"]) != node:
            stats["node_mismatch"] += 1
            continue
        if static or (node and live["flags"] & PARENT and live["parent"] != parent):
            if graph_ok is None:
                graph_ok = matches_hierarchy(nodes, compiled.parents)
            if not graph_ok:
                stats["node_mismatch"] += 1
                continue
            if hierarchy_names is not None:
                hierarchy_names.add(name)
            stats["disk_graph" if static else "recovered_parent"] += 1
        # Vertices already include bind[node]. Undo it exactly once, then
        # apply the live node's complete world transform, including the root.
        matrix = inverse @ live["world"]
        # PerInstanceSMData stores all three axes. Preserve shear from
        # hierarchical nonuniform scaling, but reject singular transforms.
        if (not np.isfinite(matrix).all()
                or not np.allclose(matrix[:, 3], [0, 0, 0, 1], atol=1.e-5, rtol=0)
                or np.linalg.matrix_rank(matrix[:3, :3]) != 3):
            stats["nonrigid"] += 1
            continue
        stats["verified"] += 1
        poses[name] = matrix
    return poses
