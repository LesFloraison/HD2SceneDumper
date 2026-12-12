"""Independently reconstruct skinned world positions from the local GLB cache.

This audit does not invoke the exporter, Filediver or the skin baker. It
evaluates each influence in game world space, without inverting the unit root.
"""

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct

import numpy as np

import cape_skin
from glb import Model
from mod.read_nodes import BOUND, LOCAL, NAME_READ, PARENT, WORLD, read_nodes
from unit_bindings import _thin


MODEL_CACHE = Path(__file__).resolve().parent / ".cache" / "models"
_ERRORS = (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError,
           struct.error, np.linalg.LinAlgError, FloatingPointError)


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _model(resource):
    _check(re.fullmatch(r"0x[0-9a-f]{16}", resource), "Invalid skin resource hash")
    paths = list(MODEL_CACHE.glob(f"*/{resource}.unit.glb"))
    _check(paths, f"Missing cached GLB for {resource}")
    if len(paths) > 1:
        _check(len({hashlib.sha256(p.read_bytes()).digest() for p in paths}) == 1,
               f"Ambiguous cached GLB versions for {resource}")
    model = Model(paths[0])
    doc = model.doc
    roots = doc["scenes"][doc.get("scene", 0)]["nodes"]
    _check([doc["nodes"][i].get("extras", {}).get("hash") for i in roots] == [resource+".unit"],
           "Foreign GLB resource tag")
    return model


def _mesh(folder, asset):
    path = folder / Path(asset["geometry"]).name
    placements = folder / Path(asset["instances"]).name
    _check(placements.stat().st_size == 64, "Expected one skin instance")
    pose = np.fromfile(placements, "<f4").reshape(4, 4).astype(float)
    _check(np.isfinite(pose).all() and np.array_equal(pose[:, 3], [0, 0, 0, 1]),
           "Invalid skin instance matrix")
    nv, nt = map(int, np.fromfile(path, "<u4", count=2))
    _check(nv and nt and path.stat().st_size == 8+32*nv+16*nt, "Invalid skin mesh length")
    local = np.fromfile(path, "<f4", count=nv*8, offset=8).reshape(nv, 8)[:, :3]
    world = local @ pose[:3, :3] + pose[3, :3]
    _check(np.isfinite(world).all(), "Nonfinite skin positions")
    faces = np.fromfile(path, "<u4", offset=8+32*nv).reshape(nt, 4)
    return world, faces[:, :3]


def _groups(folder, info, assets, model, names):
    """Recover the compacted vertex ranges from each group's source primitives."""
    original = list(model.parts("unit"))
    _check(info["parts"] == [name for name, _, _ in original], "Source primitive inventory changed")
    by_name, seen = defaultdict(list), set()
    for key in info["assets"]:
        asset = assets[key]
        members = set(asset["parts"])
        _check(members and not seen.intersection(members), "Duplicate or empty mesh group")
        seen.update(members)
        if not members.intersection(names):
            continue
        parts = [p for p in original if p[0] in members]
        _check(asset["parts"] == [p[0] for p in parts], "Skin primitive order or count changed")
        world, faces = _mesh(folder, asset)
        v = t = 0
        for name, primitive, basis in parts:
            attrs = primitive["attributes"]
            pos = model.array(attrs["POSITION"])
            raw = (model.array(primitive["indices"]).reshape(-1, 3) if "indices" in primitive
                   else np.arange(len(pos)).reshape(-1, 3))
            _check(raw.size and raw.min() >= 0 and raw.max() < len(pos), "Bad source indices")
            # Geometry conversion drops triangles with repeated indices. The
            # recorded weight digest covers the full original index buffer.
            good = np.all(np.diff(np.sort(raw.astype(np.int64), axis=1), axis=1) > 0, axis=1)
            used, mapped = np.unique(raw[good], return_inverse=True)
            next_v, next_t = v + len(used), t + int(good.sum())
            _check(len(used) and np.array_equal(np.sort(faces[t:next_t], axis=1),
                                                np.sort(mapped.reshape(-1, 3)+v, axis=1)),
                   "Skin triangle topology differs from GLB")
            if name in names:
                _check(np.array_equal(basis, np.diag([1., -1., 1., 1.])), "Unsupported skin basis")
                if info["skin"]["resource"] == cape_skin.RESOURCE:
                    _check(cape_skin.verified_streams(model, name, primitive), "Unverified cape source data")
                by_name[name].append((attrs, np.unique(raw), used, world[v:next_v]))
            v, t = next_v, next_t
        _check(v == len(world) and t == len(faces), "Skin geometry count mismatch")
    _check(seen == set(info["parts"]) and set(by_name) == names, "Missing skin group or part")
    return by_name


def _linked_pose(proof, graph, nodes, units):
    """For copied poses, recheck both captured graphs without reopening game archives."""
    owner = proof["linked_skeleton"]
    uid, attached, source = owner["unit_id"], owner["attached_nodes"], owner["nodes"]
    other = nodes.unit_nodes(uid)
    pending = set(proof["joints"]) | {proof["node"]}
    _check(len(other) and units[uid]["hash"] == owner["hash"] != units[int(graph[0]["unit"])]["hash"]
           and other[0]["flags"] & WORLD and np.array_equal(other[0]["world"], graph[0]["world"])
           and attached and len(attached) == len(source)
           and all(type(i) is int and i > 0 and i in pending for i in attached)
           and attached == sorted(set(attached))
           and all(type(i) is int and 0 <= i < len(other) for i in source),
           "Invalid linked skeleton mapping")
    flags = LOCAL | WORLD if "glb_mesh_bind" in proof else LOCAL | PARENT | WORLD
    _check(np.all(other["flags"][source] & WORLD)
           and np.all((graph["flags"][attached] & flags) == (LOCAL | WORLD))
           and np.all(graph["local"][attached] == [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1])
           and np.array_equal(other["world"][source], graph["world"][attached]),
           "Copied joint poses differ from linked skeleton")


def _part(model, name, proof, chunks, graph, meshes):
    key, node = proof["name_key"], proof["node"]
    matches = meshes[(meshes["name_key"] == key) & ((meshes["flags"] & NAME_READ) != 0)]
    _check(key == _thin(name) and len(matches) == 1 and matches[0]["flags"] & BOUND
           and type(node) is int and 0 <= node < len(graph) and matches[0]["node"] == node
           and graph[node]["flags"] & WORLD, "Runtime skin mesh mismatch")
    joints = proof["joints"]
    _check(joints and all(type(i) is int and 0 <= i < len(graph) for i in joints)
           and joints == sorted(set(joints)) and np.all(graph["flags"][joints] & WORLD)
           and len(proof["joint_keys"]) == len(joints)
           and all(type(k) is int and 0 <= k <= 0xffffffff for k in proof["joint_keys"]),
           "Missing or invalid joint nodes")
    bind = np.asarray(proof["bind"], dtype=float)
    _check(bind.shape == (len(joints), 4, 4) and np.isfinite(bind).all()
           and np.allclose(bind[:, :, 3], [0, 0, 0, 1], atol=1e-6, rtol=0), "Invalid bind matrices")
    if "glb_mesh_bind" in proof:
        mesh_bind = np.asarray(proof["glb_mesh_bind"], dtype=float)
        _check(cape_skin.verified_bind(name, node, bind, mesh_bind)
               and proof["linked_skeleton"]["attached_nodes"] == joints, "Unverified cape bind or owner")
    # Each solve maps the original GLB bind-space position directly into
    # captured world coordinates. There is no intermediate posed local mesh.
    captured = graph["world"][joints].astype(float)
    _check(np.allclose(captured[:, :, 3], [0, 0, 0, 1], atol=1e-6, rtol=0)
           and np.all(np.linalg.matrix_rank(captured[:, :3, :3]) == 3), "Invalid joint poses")
    joint_world = np.linalg.solve(bind, captured)
    digest, used_joints, errors = hashlib.sha256(), set(), []
    total = 0
    for attrs, raw, used, actual in chunks:
        _check({k for k in attrs if k.startswith(("JOINTS_", "WEIGHTS_"))} == {"JOINTS_0", "WEIGHTS_0"},
               "Unsupported skin attributes")
        ids = model.array(attrs["JOINTS_0"])[raw]
        weights = model.array(attrs["WEIGHTS_0"])[raw].astype(float)
        sums = weights.sum(axis=1, keepdims=True)
        _check(ids.dtype.kind == "u" and ids.shape == weights.shape == (len(raw), 4)
               and np.all((weights >= 0) & (weights <= 1)) and np.all(np.abs(sums-1) <= 2/1023 + 1e-6),
               "Invalid or unsupported vertex influences")
        weights /= sums
        digest.update(ids.tobytes())
        digest.update(weights.tobytes())
        used_joints.update(np.unique(ids[weights > 0]).tolist())
        _check(used_joints.issubset(joints), "Influence missing from joint table")
        total += len(raw)
        selected = np.searchsorted(raw, used)
        ids, weights = ids[selected], weights[selected]
        xyz = model.array(attrs["POSITION"])[used].astype(float)
        if "glb_mesh_bind" in proof:
            # The verified cape mesh bind is a pure translation. Recover the
            # original GPU positions before evaluating the world-space blend.
            xyz -= mesh_bind[3, :3]
        expected = np.zeros((len(used), 3))
        for i, joint in enumerate(joints):
            contribution = np.where(ids == joint, weights, 0.).sum(axis=1)
            keep = contribution > 0
            matrix = joint_world[i]
            points = xyz[keep] @ matrix[:3, :3] + matrix[3, :3]
            expected[keep] += points * contribution[keep, None]
        # Compare in millimetres, using the stored UE centimetres and game Y reflection.
        delta = np.linalg.norm(expected * [1000, -1000, 1000] - actual*10, axis=1)
        _check(np.isfinite(delta).all(), "Nonfinite skin position error")
        errors.append(delta)
    _check(total == proof["vertices"] and used_joints == set(joints), "Skin vertex or joint count mismatch")
    _check(digest.hexdigest() == proof["weights_sha256"], "Skin weights differ from archived digest")
    return np.concatenate(errors)


def _unit(key, info, folder, assets, units, nodes):
    skin = info["skin"]
    uid, resource = skin["unit_id"], skin["resource"]
    _check(skin["method"] == "linear_blend_root_local" and info["unit_ids"] == [uid]
           and key == "SM_unit_" + resource[2:] and units[uid]["hash"] == resource,
           "Unsupported skin method or unit binding")
    graph, meshes = nodes.unit_nodes(uid), nodes.unit_meshes(uid)
    _check(len(graph) and graph[0]["flags"] & WORLD and np.array_equal(
        graph[0]["world"].ravel(), np.asarray(units[uid]["pose"], "<f4")), "Skin unit root mismatch")
    names = set(skin["parts"])
    _check(names and not names.intersection(info["bindings"]), "Empty or doubly transformed skin")
    model = _model(resource)
    groups = _groups(folder, info, assets, model, names)
    for name, proof in skin["parts"].items():
        _check(("glb_mesh_bind" in proof) == (resource == cape_skin.RESOURCE),
               "Missing or unexpected mesh bind correction")
        if "linked_skeleton" in proof:
            _linked_pose(proof, graph, nodes, units)
        yield name, _part(model, name, proof, groups[name], graph, meshes)


def compare_skins(source, folder, job, issues):
    """Audit single-instance skin groups and append failures to the scene audit."""
    errors = {}
    result = dict(units=0, checked=0, parts=0, vertices=0, tolerance_mm=.1, over_tolerance=0,
                  mean_position_error_mm=0., max_position_error_mm=0., rms_position_error_mm=0.,
                  errors=errors)
    try:
        skins = {k: item for k, item in job.get("unit_components", {}).items() if "skin" in item}
        if not skins:
            return result
        result["units"] = len(skins)
        source, folder = Path(source), Path(folder)
        scene = json.loads((source/"scene.json").read_text(encoding="utf-8-sig"))
        nodes = read_nodes(source, scene)
        _check(nodes is not None, "Missing runtime nodes for skins")
        units = {unit["id"]: unit for unit in scene["units"]}
        assets = {asset["key"]: asset for asset in job["assets"]}
        _check(len(assets) == len(job["assets"]), "Duplicate asset key")
    except _ERRORS as exc:
        errors["inputs"] = str(exc)
        issues.append("unable to audit prepared skins")
        return result
    total = squares = 0.
    for key, info in skins.items():
        try:
            for name, delta in _unit(key, info, folder, assets, units, nodes):
                result["parts"] += 1
                result["vertices"] += len(delta)
                total += float(delta.sum())
                squares += float(delta @ delta)
                worst = float(delta.max())
                if worst >= result["max_position_error_mm"]:
                    result.update(max_position_error_mm=worst, worst_asset=key, worst_part=name)
                over = int(np.count_nonzero(delta > result["tolerance_mm"]))
                result["over_tolerance"] += over
                if over:
                    errors[key] = f"{name} has {over} vertices beyond tolerance"
            if key not in errors:
                result["checked"] += 1
        except _ERRORS as exc:
            errors[key] = str(exc)
    if result["vertices"]:
        result["mean_position_error_mm"] = total / result["vertices"]
        result["rms_position_error_mm"] = float(np.sqrt(squares / result["vertices"]))
    if errors:
        issues.append("prepared skin geometry differs or cannot be checked")
    return result
