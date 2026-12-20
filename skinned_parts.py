"""Bake supported single-instance skins into root-local, static GLB attributes.

Only the indexed vertices of a matched part are changed. Unit visibility,
animation, cloth simulation and material selection are outside this operation.
"""

from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

import cape_skin
from glb import Model, local_matrix
from mod.read_nodes import BOUND, LOCAL, NAME_READ, PARENT, WORLD
from terrain_materials import _run
from unit_bindings import _BASIS, _check_bounds, _thin, _u32


# Game Z-up to Filediver Y-up, for row vectors. The posed overlay stays Z-up.
_GLTF = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1.]])
_ERRORS = (ValueError, KeyError, TypeError, IndexError, struct.error, np.linalg.LinAlgError)


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _groups(model):
    groups = defaultdict(list)
    for ordinal, (name, primitive, basis) in enumerate(model.parts("unit")):
        groups[name].append((ordinal, primitive, basis))
    return groups


def _weighted(parts):
    return all({"JOINTS_0", "WEIGHTS_0"} <= p["attributes"].keys() for _, p, _ in parts)


def _disk_mesh(resource, name):
    key = _thin(name)
    meshes = [x for x in resource.meshes if x.key == key]
    _require(len(meshes) == 1, "missing or ambiguous disk mesh")
    mesh = meshes[0]
    bounds_ok = (cape_skin.verified_node(resource, name, mesh) if resource.key == cape_skin.RESOURCE
                 else mesh.aabb_node == mesh.node)
    _require(mesh.skin >= 0 and bounds_ok and resource.names[mesh.node] == key
             and np.count_nonzero(resource.names == key) == 1, "unverified skin or mesh node")
    return mesh


def _live(resource, unit, nodes):
    _require(resource and nodes and str(nodes.metadata["build"]) == "25480438"
             and unit["hash"] == resource.key, "missing graph or wrong build")
    graph, meshes = nodes.unit_nodes(unit["id"]), nodes.unit_meshes(unit["id"])
    root = np.asarray(unit["pose"], "<f4").reshape(4, 4)
    _require(len(graph) == len(resource.bind) and len(meshes) == len(resource.meshes)
             and graph[0]["flags"] & WORLD and np.array_equal(graph[0]["world"], root)
             and np.linalg.matrix_rank(root[:3, :3]) == 3, "graph or root mismatch")
    return graph, meshes, root.astype(float)


def _local_matches(resource, graph, indices):
    """Validate the disk edge directly using the two captured poses."""
    rows = graph[indices]
    parents = graph[resource.parents[indices]]
    local = rows["local"].astype(float)
    transform = np.tile(np.eye(4), (len(rows), 1, 1))
    transform[:, :3, :3] = local[:, :9].reshape(-1, 3, 3) * local[:, 12:15, None]
    transform[:, 3, :3] = local[:, 9:12]
    error = np.abs(transform @ parents["world"] - rows["world"])
    return ((indices != 0) & ((rows["flags"] & (LOCAL | WORLD)) == LOCAL | WORLD)
            & ((parents["flags"] & WORLD) != 0)
            & (error[:, :3].max((1, 2)) < 1e-5) & (error[:, 3].max(1) < 1e-4))


def skin_links(bindings, units, nodes):
    """Index source skeletons whose full hierarchy reproduces the captured pose.

    Some attached character parts have identity locals and a copy of their
    owner's bone worlds. The index supplies corroboration, never replacement
    matrices. Exclude multiply referenced or ambiguous names within a skeleton.
    """
    links = defaultdict(list)
    if nodes is None:
        return links
    for key, entries in units.items():
        resource = bindings.get(key)
        if not resource or not any(m.skin >= 0 for m in resource.meshes):
            continue
        indices = np.arange(1, len(resource.bind))
        names, counts = np.unique(resource.names, return_counts=True)
        unique = set(names[counts == 1])
        by_name = {int(name): i for i, name in enumerate(resource.names) if name in unique}
        for unit in entries:
            try:
                graph, meshes, root = _live(resource, unit, nodes)
                if not _local_matches(resource, graph, indices).all():
                    continue
                anchors = {(int(m["name_key"]), int(m["node"])) for m in meshes
                           if m["flags"] & (BOUND | NAME_READ) == (BOUND | NAME_READ)}
                if any(m.skin >= 0 and (m.key, m.node) in anchors for m in resource.meshes):
                    links[root.tobytes()].append((unit["id"], resource, graph, by_name))
            except _ERRORS:
                continue
    return links


def _owner(links, root, resource, graph, missing):
    rows = graph[missing]
    _require(links and np.all(rows["flags"] & LOCAL)
             and np.all(rows["local"] == [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1]),
             "unconfirmed local hierarchy")
    matches = []
    for uid, other, worlds, by_name in links.get(root.tobytes(), []):
        if other.key == resource.key or not set(resource.names[missing]) <= by_name.keys():
            continue
        ids = [by_name[k] for k in resource.names[missing]]
        parents, counterparts = resource.parents[missing], other.parents[ids]
        if (np.array_equal(other.names[counterparts], resource.names[parents])
                and np.array_equal(worlds["world"][ids], rows["world"])
                and np.array_equal(worlds["world"][counterparts], graph["world"][parents])
                and np.all(graph["flags"][parents] & WORLD)):
            matches.append(dict(unit_id=uid, hash=other.key, nodes=ids,
                                attached_nodes=missing.tolist()))
    _require(len(matches) == 1, "missing or ambiguous linked skeleton")
    return matches[0]


def _motion(resource, graph, meshes, root, mesh, joints, links=None, proof=None):
    matches = meshes[(meshes["name_key"] == mesh.key) & ((meshes["flags"] & NAME_READ) != 0)]
    _require(len(matches) == 1 and matches[0]["flags"] & BOUND
             and matches[0]["node"] == mesh.node, "runtime mesh mismatch")
    indices = np.union1d(joints, [mesh.node])
    rows = graph[indices]
    recorded = (rows["flags"] & PARENT) != 0
    expected = np.where(indices, resource.parents[indices].astype(int), -1)
    _require(np.all(rows["flags"] & WORLD) and np.array_equal(rows["parent"][recorded], expected[recorded]),
             "runtime parent or world mismatch")
    pending = indices[~recorded & (indices != 0)]
    if len(pending):
        direct = _local_matches(resource, graph, pending)
        if proof is not None:
            proof["local_confirmed"] = pending[direct].tolist()
        if not direct.all() and resource.key != cape_skin.RESOURCE:
            owner = _owner(links, root, resource, graph, pending[~direct])
            if proof is not None:
                proof["linked_skeleton"] = owner
        if resource.key == cape_skin.RESOURCE:
            _require(mesh.node not in pending[~direct], "unconfirmed cape mesh parent")
    if resource.key == cape_skin.RESOURCE:
        # The cape joints are copied from the owning character. Require
        # corroborating poses even when the parent getter is available.
        owner = _owner(links, root, resource, graph, joints)
        if proof is not None:
            proof["linked_skeleton"] = owner
    world = graph["world"][joints]
    _require(np.isfinite(world).all() and np.allclose(world[:, :, 3], [0, 0, 0, 1], atol=1e-6, rtol=0)
             and np.all(np.linalg.matrix_rank(world[:, :3, :3]) == 3), "invalid joint matrices")
    diff = np.abs(world - resource.bind[joints] @ root)
    return bool(np.any(diff[:, :3] > 1e-6) or np.any(diff[:, 3] > 1e-4))


def skin_candidate(model, resource, entries, nodes, links=None):
    """Cheap preflight. Do not invoke Filediver for static, repeated or missing poses."""
    if len(entries) != 1 or not resource or not any(m.skin >= 0 for m in resource.meshes):
        return False
    try:
        graph, meshes, root = _live(resource, entries[0], nodes)
        groups = _groups(model)
    except _ERRORS:
        return False
    for name, parts in groups.items():
        if not _weighted(parts):
            continue
        try:
            mesh = _disk_mesh(resource, name)
            for _, p, _ in parts:
                attrs = p["attributes"]
                used = np.unique(model.array(p["indices"]))
                weights = model.array(attrs["WEIGHTS_0"])[used]
                joints = np.unique(model.array(attrs["JOINTS_0"])[used][weights > 0])
                if len(joints) and _motion(resource, graph, meshes, root, mesh, joints, links):
                    return True
        except _ERRORS:
            continue
    return False


def _rig(model, resource):
    doc = model.doc
    root, = doc["scenes"][doc.get("scene", 0)]["nodes"]
    skin, = doc["skins"]
    bones = skin["joints"]
    _require(doc["nodes"][root]["extras"]["hash"] == resource.key + ".unit"
             and skin["name"] == resource.key and skin["skeleton"] == root
             and len(set(bones)) == len(bones) == len(resource.bind), "foreign skeleton")
    parents = defaultdict(list)
    for i, n in enumerate(doc["nodes"]):
        for child in n.get("children", []):
            parents[child].append(i)
    worlds = np.empty_like(resource.bind)
    for i, bone in enumerate(bones):
        node = doc["nodes"][bone]
        name = node["name"]
        key = int(name[5:], 16) if re.fullmatch("Bone_[0-9a-fA-F]{8}", name) else _thin(name)
        parent = resource.parents[i]
        _require(key == resource.names[i] and parents[bone] == [bones[parent] if i else root],
                 "joint key or parent mismatch")
        worlds[i] = local_matrix(node).T @ (worlds[parent] if i else np.eye(4))
    a = doc["accessors"][skin["inverseBindMatrices"]]
    _require(a["type"] == "MAT4" and a["componentType"] == 5126 and a["count"] == len(bones)
             and "sparse" not in a and doc["bufferViews"][a["bufferView"]].get("byteStride", 64) == 64,
             "invalid inverse bind accessor")
    ibm = np.frombuffer(model.view(a["bufferView"]), "<f4", 16*len(bones),
                        a.get("byteOffset", 0)).reshape(-1, 4, 4)
    rest = resource.bind @ _GLTF
    _require(np.allclose(worlds, rest, atol=1e-5, rtol=0)
             and np.allclose(rest @ ibm, np.eye(4), atol=1e-5, rtol=0), "inverse bind or hierarchy mismatch")
    return {n["name"] for n in doc["nodes"] if n.get("skin") == 0 and "mesh" in n}


def _palette(resource, mesh):
    # Stingray SkeletonMapList: each material's remap indexes BoneIndices.
    # The raw palette matrices take mesh-local vertices into joint space.
    data = resource.main
    table = _u32(data, 0x58)
    _require(table and mesh.skin < _u32(data, table), "missing skeleton palette")
    start = table + _u32(data, table + 4 + 4*mesh.skin)
    count, transforms, indices, remaps = struct.unpack_from("<4I", data, start)
    _require(0 < count <= len(resource.bind), "invalid palette length")
    matrices = np.frombuffer(data, "<f4", count*16, start+transforms).reshape(-1, 4, 4)
    ids = np.frombuffer(data, "<u4", count, start+indices)
    _require(np.all(ids < len(resource.bind)) and len(set(ids)) == count, "invalid palette indices")
    target = np.eye(4) if resource.key == cape_skin.RESOURCE else resource.bind[mesh.node]
    valid = np.max(np.abs(matrices @ resource.bind[ids] - target), axis=(1, 2)) <= 1e-5
    offset = start + remaps
    _require(_u32(data, offset) == len(mesh.slots), "material remap mismatch")
    result = {}
    for i, slot in enumerate(mesh.slots):
        pos, n = struct.unpack_from("<II", data, offset+4+8*i)
        remap = np.frombuffer(data, "<u4", n, offset+pos)
        _require(np.all(remap < count) and slot not in result, "ambiguous joint remap")
        result[slot] = set(ids[remap[valid[remap]]])
    return result


def _compare(model, rig, static, other, palette):
    ordinal, p, w = static
    _, q, rw = other
    attrs, rig_attrs = p["attributes"], q["attributes"]
    slot = int(p["extras"]["slot"], 16)
    _require(np.array_equal(w, _BASIS) and np.array_equal(w, rw) and p["extras"]["slot"] == q["extras"]["slot"]
             and attrs.keys() == rig_attrs.keys() and slot in palette
             and {k for k in attrs if k.startswith(("JOINTS_", "WEIGHTS_"))} == {"JOINTS_0", "WEIGHTS_0"},
             "basis, material or attributes mismatch")
    indices = model.array(p["indices"])
    _require(indices.size and indices.size % 3 == 0 and np.array_equal(indices, rig.array(q["indices"])),
             "triangle mismatch")
    used = np.unique(indices)
    values = {}
    for name, idx in attrs.items():
        x, y = model.array(idx)[used], rig.array(rig_attrs[name])[used]
        if name in ("POSITION", "NORMAL", "TANGENT"):
            _require(np.allclose(x[:, :3] @ _GLTF[:3, :3], y[:, :3], rtol=0, atol=1e-5)
                     and np.array_equal(x[:, 3:], y[:, 3:]), "vertex frame mismatch")
        else:
            _require(np.array_equal(x, y), "vertex data mismatch")
        values[name] = x
    return _influences(ordinal, used, values["JOINTS_0"], values["WEIGHTS_0"], palette[slot])


def _influences(ordinal, used, joints, weights, allowed):
    weights = weights.astype(float)
    sums = weights.sum(axis=1, keepdims=True)
    # Packed 10-bit weights can miss unity by two quantization steps.
    error = float(np.max(np.abs(sums-1)))
    _require(joints.dtype.kind == "u" and weights.shape == joints.shape == (len(used), 4)
             and np.all(weights >= 0) and np.all(weights <= 1) and error <= 2/1023 + 1e-6
             and set(np.unique(joints[weights > 0])) <= allowed, "unverified weights or palette")
    return ordinal, used, joints, weights / sums, error


@dataclass
class _Compiled:
    model: object
    resource: object
    parts: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)


def _compile(model, resource, rig):
    result = _Compiled(model, resource)
    groups, rig_groups = _groups(model), _groups(rig)
    supported = _rig(rig, resource)
    root, = model.doc["scenes"][model.doc.get("scene", 0)]["nodes"]
    _require(model.doc["nodes"][root]["extras"]["hash"] == resource.key + ".unit", "foreign static model")
    skipped = {}
    for name, parts in groups.items():
        if not _weighted(parts):
            continue
        try:
            mesh = _disk_mesh(resource, name)
            _require(name in supported and len(parts) == len(rig_groups[name]), "missing rigged part")
            inv = np.linalg.inv(resource.bind[mesh.node])
            prims = [(p, w) for _, p, w in parts]
            # Filediver can drop a collision material while leaving its vertices
            # in a shared buffer. The complete accessor must still match the box.
            full = [({k: v for k, v in p.items() if k != "indices"}, w) for p, w in prims]
            _require(_check_bounds(model, prims, mesh, inv)
                     or (len(mesh.slots) > len(parts) and _check_bounds(model, full, mesh, inv)),
                     "disk bounds mismatch")
            palette = _palette(resource, mesh)
            arrays = [_compare(model, rig, p, q, palette) for p, q in zip(parts, rig_groups[name])]
            joints = np.unique(np.concatenate([j[w > 0] for _, _, j, w, _ in arrays]))
            result.parts[name] = mesh, joints, arrays
        except _ERRORS as exc:
            skipped[name] = str(exc)
    result.stats.update(compiled_parts=len(result.parts), skipped=skipped)
    return result


def _compile_cape(model, resource):
    """Use the archived GPU comparison in place of the collision mesh's AABB."""
    root, = model.doc["scenes"][model.doc.get("scene", 0)]["nodes"]
    _require(model.doc["nodes"][root]["extras"]["hash"] == resource.key + ".unit", "foreign cape model")
    result = _Compiled(model, resource)
    skipped = {}
    for name, parts in _groups(model).items():
        try:
            mesh = _disk_mesh(resource, name)
            (ordinal, p, basis), = parts
            _require(np.array_equal(basis, _BASIS) and cape_skin.verified_streams(model, name, p),
                     "unverified cape geometry")
            attrs = p["attributes"]
            used = np.unique(model.array(p["indices"]))
            ids = model.array(attrs["JOINTS_0"])[used]
            weights = model.array(attrs["WEIGHTS_0"])[used]
            allowed = _palette(resource, mesh)[mesh.slots[0]]
            arrays = [_influences(ordinal, used, ids, weights, allowed)]
            joints = np.unique(ids[weights > 0])
            _require(cape_skin.verified_bind(name, mesh.node, resource.bind[joints], resource.bind[mesh.node]),
                     "unverified cape bind")
            result.parts[name] = mesh, joints, arrays
        except _ERRORS as exc:
            skipped[name] = str(exc)
    result.stats.update(compiled_parts=len(result.parts), skipped=skipped, source="cape_gpu_reference")
    return result


def compile_skin(cfg, model, resource):
    """Cross-check static geometry and skin data against an independent rig export."""
    try:
        _require(re.fullmatch("0x[0-9a-f]{16}", resource.key), "invalid resource ID")
        if resource.key == cape_skin.RESOURCE:
            return _compile_cape(model, resource)
        with TemporaryDirectory() as tmp:
            _run(cfg["game"], cfg["filediver"], Path(tmp), "unit", resource.key,
                 "--model-format", "glb", "--unit-png-compression", "fast")
            path, = Path(tmp).rglob("*.unit.glb")
            return _compile(model, resource, Model(path))
    except _ERRORS + (OSError, subprocess.SubprocessError) as exc:
        return _Compiled(model, resource, stats=dict(compiled_parts=0, error=str(exc)))


class _Posed:
    """Read-only overlay. A shared GLB accessor may be posed differently per primitive."""
    def __init__(self, source, arrays):
        self.source, self.arrays = source, arrays

    @property
    def material_source(self):
        return self.source

    def parts(self, kind):
        for ordinal, (name, p, world) in enumerate(self.source.parts(kind)):
            if ordinal in self.arrays:
                attrs = dict(p["attributes"])
                for channel in self.arrays[ordinal]:
                    attrs[channel] = (ordinal, channel)
                p = dict(p, attributes=attrs)
            yield name, p, world

    def array(self, index):
        if isinstance(index, tuple):
            return self.arrays[index[0]][index[1]]
        return self.source.array(index)

    def material(self, *args, **kwargs):
        return self.source.material(*args, **kwargs)


def _pose_vertices(model, primitive, used, joints, weights, palette):
    # Filediver's Z-up vertices include the mesh bind already. Blend joint
    # matrices in root space so the original instance transform is applied once.
    blend = np.einsum("ij,ijkl->ikl", weights, palette[np.where(weights > 0, joints, 0)])
    axes = blend[:, :3, :3]
    _require(np.all(np.linalg.det(axes) > 1e-8), "degenerate skin basis")
    arrays = {}
    for channel in ("POSITION", "NORMAL", "TANGENT"):
        if channel not in primitive["attributes"]:
            continue
        arr = model.array(primitive["attributes"][channel]).copy()
        original = arr[used, :3].astype(float)
        linear = np.linalg.inv(axes).transpose(0, 2, 1) if channel == "NORMAL" else axes
        posed = np.einsum("ij,ijk->ik", original, linear)
        if channel == "POSITION":
            posed += blend[:, 3, :3]
            distances = np.linalg.norm(posed - original, axis=1)
        else:
            lengths = np.linalg.norm(posed, axis=1, keepdims=True)
            posed /= np.maximum(lengths, 1e-10)
        arr[used, :3] = posed
        _require(np.isfinite(arr[used]).all(), "nonfinite baked attributes")
        arrays[channel] = arr
    return arrays, distances


def bake_skin(compiled, unit, nodes, links=None):
    """Return a Model-compatible overlay, or None to retain all original geometry."""
    model, resource = compiled.model, compiled.resource
    applied, updates, skipped = {}, {}, {}
    compiled.stats.update(baked_parts=0, moved_vertices=0, runtime_skipped=skipped)
    compiled.evidence = dict(resource=resource.key, unit_id=unit["id"], method="linear_blend_root_local",
                             parts=applied, cloth_verified=False, visibility_verified=False)
    if not compiled.parts:
        return None
    try:
        graph, meshes, root = _live(resource, unit, nodes)
        inverse_root = np.linalg.inv(root)
    except _ERRORS as exc:
        skipped["graph"] = str(exc)
        return None
    primitives = list(model.parts("unit"))
    for name, (mesh, joints, arrays) in compiled.parts.items():
        try:
            proof = {}
            if not _motion(resource, graph, meshes, root, mesh, joints, links, proof):
                continue
            palette = np.zeros_like(resource.bind)
            palette[joints] = np.linalg.inv(resource.bind[joints]) @ graph["world"][joints] @ inverse_root
            if resource.key == cape_skin.RESOURCE:
                mesh_bind = resource.bind[mesh.node]
                palette[joints] = np.linalg.inv(mesh_bind) @ palette[joints]
                proof["glb_mesh_bind"] = mesh_bind.tolist()
            pending, digest = {}, hashlib.sha256()
            moved = total = 0
            largest = 0.
            for idx, used, ids, weights, _ in arrays:
                pending[idx], distances = _pose_vertices(model, primitives[idx][1], used, ids, weights, palette)
                total += len(used)
                moved += int(np.count_nonzero(distances > 1e-4))
                largest = max(largest, float(distances.max()))
                digest.update(ids.tobytes())
                digest.update(weights.tobytes())
            if not moved:
                continue
            updates.update(pending)
            applied[name] = dict(proof, node=mesh.node, name_key=mesh.key, palette=mesh.skin, joints=joints.tolist(),
                                 joint_keys=resource.names[joints].tolist(), bind=resource.bind[joints].tolist(),
                                 weights_sha256=digest.hexdigest(), vertices=total, moved_vertices=moved,
                                 max_weight_sum_error=max(row[-1] for row in arrays), max_displacement_m=largest)
            compiled.stats["moved_vertices"] += moved
        except _ERRORS as exc:
            skipped[name] = str(exc)
    compiled.stats["baked_parts"] = len(applied)
    return _Posed(model, updates) if updates else None
