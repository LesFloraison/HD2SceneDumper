"""Attach authored lights to F9 nodes or verified static scene placements.

SDK 20 exposes the per-unit count, not the current settings of each light.
Filediver's raw unit retains the light slots even on mesh-only GLB exports.
Intensity here is renderer RGB peak times the authored scalar, never lux.
"""

from collections import Counter
import math
import struct
import subprocess

import numpy as np

from mod.read_nodes import MASK_READ, WORLD
from unit_bindings import matches_hierarchy


# Filediver stingray/unit LightArray and Light, build 25480438. Validate the
# byte span against the next table, since a changed stride could otherwise
# point a light at a plausible but unrelated bone in the same unit.
_LIGHT = struct.Struct("<II16fII8f")
_SUN = "0x6c86c7947576caf8"  # core/units/light_source has a dummy omni slot.


def _slots(data):
    if len(data) < 116 or struct.unpack_from("<I", data, 0x2c)[0] != 10800438:
        raise ValueError("Unsupported unit version")
    offsets = struct.unpack_from("<17I", data, 0x30)
    start = offsets[2]
    if not start:
        return ()
    if start < 116 or start + 16 > len(data):
        raise ValueError("Invalid LightArray offset")
    count, = struct.unpack_from("<I", data, start)
    if not count:
        return ()
    end = min([len(data)] + [x for x in offsets if x > start])
    if count > 65535 or end != start + 16 + count * _LIGHT.size:
        raise ValueError("Invalid LightArray size")
    return tuple(_LIGHT.iter_unpack(data[start+16:end]))


def _attachment(unit, nodes, resource):
    graph = nodes.unit_nodes(unit["id"])
    meshes = nodes.unit_meshes(unit["id"])
    if (len(graph) != len(resource.bind) or len(meshes) != len(resource.meshes)
            or not len(graph) or not graph["flags"][0] & WORLD
            or not np.array_equal(graph["world"][0].ravel(), np.asarray(unit["pose"], dtype="<f4"))):
        return None, "binding_mismatch"
    if len(graph) > 1 and not matches_hierarchy(graph, resource.parents):
        return None, "hierarchy_mismatch"
    if len(meshes) and np.all(meshes["flags"] & MASK_READ) and not np.any(meshes["visibility_raw"]):
        return None, "hidden_meshes"
    return graph["world"], None


def _light(slot, pose):
    rgb, scalar, radius, cone = slot[2:5], slot[5], slot[7], slot[10]
    peak = max(rgb)
    if (not all(map(math.isfinite, (*rgb, scalar, radius))) or min(rgb) < 0
            or not 0 < peak * scalar <= 1e9 or not 0 < radius <= 10000):
        return None
    # Filediver's conversion rotates the GLTF -Z axis onto Stingray +Y.
    # Reflect Y only once, just like the captured perspective camera.
    forward = pose[1, :3].astype(float) * [1, -1, 1]
    length = math.hypot(*forward)
    if (not np.isfinite(pose).all() or not np.allclose(pose[:, 3], [0, 0, 0, 1], atol=1e-5)
            or length < 1e-6):
        return None
    spot = slot[19] == 1
    # Authored outer apertures reach pi. UE expects a half angle under 90
    # degrees. The preceding scalar is often > pi and is not an inner angle.
    if spot and not 0 < cone <= math.pi + 1e-6:
        return None
    return dict(type="spot" if spot else "point", node=slot[1],
                location=(pose[3, :3].astype(float) * [100, -100, 100]).tolist(),
                direction=(forward / length).tolist(), color=[v / peak for v in rgb],
                intensity=peak * scalar, range_cm=radius * 100,
                outer_angle=min(89., math.degrees(cone) / 2) if spot else 0.)


def _tables(bindings, stats):
    tables = {}
    for key, resource in bindings.items():
        if key == _SUN or resource.key != key:
            continue
        try:
            slots = _slots(resource.main)
        except ValueError:
            stats["invalid_resources"] += 1
            continue
        if slots:
            tables[key] = slots
    return tables


def _append(result, stats, skipped, unit, slots, poses, blocked=None):
    by_node = Counter(s[1] for s in slots)
    for index, slot in enumerate(slots):
        node = slot[1]
        if slot[19] not in (0, 1):
            skipped["unsupported_type"] += 1
        elif node >= len(poses):
            skipped["invalid_node"] += 1
        elif by_node[node] != 1:
            # e.g. mutually exclusive signal colours on a flashing lamp.
            skipped["ambiguous_node"] += 1
        elif blocked and node in blocked:
            skipped[blocked[node]] += 1
        elif (light := _light(slot, poses[node])) is not None:
            result.append(dict(unit=unit["id"], index=index, **light))
            stats[light["type"]] += 1
        else:
            skipped["invalid_or_dark"] += 1


def build_local_lights(scene, nodes, bindings):
    """Reuse checked .unit.main streams and native F9 tables, with no asset lookup."""
    stats = dict(source="unit_light_array_and_captured_nodes", approximate=True,
                 runtime_settings_verified=False, sdk_count_matches=0,
                 legacy_count_unknown=0, invalid_resources=0, skipped={}, point=0, spot=0)
    if (nodes is None or str(scene.get("build")) != "25480438" or scene.get("test_only")
            or scene.get("source") == "independent_generation"
            or nodes.metadata.get("build") != scene["build"]):
        return [], stats
    tables, skipped, result = _tables(bindings, stats), Counter(), []
    for unit in scene["units"]:
        key = unit["hash"].lower()
        slots = tables.get(key)
        if not slots:
            if key != _SUN and unit.get("lights"):
                skipped["missing_resource_units"] += 1
            continue
        if "lights" in unit:
            if type(unit["lights"]) is not int or unit["lights"] != len(slots):
                skipped["light_count_mismatch"] += len(slots)
                continue
            stats["sdk_count_matches"] += 1
        else:
            stats["legacy_count_unknown"] += 1
        poses, reason = _attachment(unit, nodes, bindings[key])
        if reason:
            skipped[reason] += len(slots)
            continue
        _append(result, stats, skipped, unit, slots, poses)
    stats["skipped"] = dict(skipped)
    return result, stats


def _authored(unit):
    return ("source_index" in unit
            and (unit.get("level", 0) > 0 or "prefab_hash" in unit or "root_index" in unit))


def _static_source(unit, units):
    if "marker_id" not in unit:
        return _authored(unit)
    # Only the fixed ground-attached marker pair has a validated final pose.
    # Pickups, rewards and other objects spawned from markers can move.
    from generation_markers import _PAIRS
    marker = units.get(unit["marker_id"])
    return (marker is not None and _authored(marker)
            and _PAIRS.get(int(marker["hash"], 16)) == (int(unit["hash"], 16), True))


def _dynamic_joints(cfg, tables, bindings, stats):
    """Reuse the independent physics parser. Unverified resources stay dark."""
    from compare_physics import _DYNAMIC, _physics, actor_bindings, joint_names
    keys = sorted(k for k in tables if all(m.skin == -1 for m in bindings[k].meshes))
    dynamic = {}
    if not keys:
        return dynamic
    try:
        physics = _physics(keys, cfg)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        stats["physics_error"] = str(exc)
        return dynamic
    for key, data in physics.items():
        try:
            actors = actor_bindings(data, int(key, 16), joint_names(bindings[key].main))
        except ValueError:
            stats["invalid_resources"] += 1
            continue
        dynamic[key] = {a["joint"] for a in actors if a["kind"] == _DYNAMIC}
    return dynamic


def _blocked_nodes(resource, unit, visibility, dynamic):
    from generation_visibility import hidden_rows
    hidden = hidden_rows(resource, [unit], visibility)
    # The whole fixture or just its parent assembly can be hidden. Debris
    # and other dynamic siblings do not affect the intact static lamp.
    disabled = {m.node for i, m in enumerate(resource.meshes) if i in hidden}
    disabled.difference_update(m.node for i, m in enumerate(resource.meshes) if i not in hidden)
    if len(hidden) == len(resource.meshes):
        disabled.add(0)
    blocked = dict.fromkeys(disabled, "hidden_meshes")
    blocked.update(dict.fromkeys(dynamic, "dynamic_attachment"))
    # _parse_unit verified that every parent precedes its children.
    for i, parent in enumerate(resource.parents[1:], 1):
        if parent in blocked:
            blocked[i] = blocked[parent]
    return blocked


def build_static_lights(scene, bindings, visibility, visible_ids, cfg):
    """Compose checked disk world binds with the generated game-space root."""
    stats = dict(source="unit_light_array_and_static_bind", approximate=True,
                 runtime_settings_verified=False, invalid_resources=0, skipped={}, point=0, spot=0)
    if (scene.get("source") != "independent_generation" or scene.get("test_only")
            or str(scene.get("build")) != "25480438"):
        return [], stats
    tables, skipped, result = _tables(bindings, stats), Counter(), []
    dynamic = _dynamic_joints(cfg, tables, bindings, stats)
    units = {u["id"]: u for u in scene["units"]}
    for unit in scene["units"]:
        key = unit["hash"].lower()
        slots = tables.get(key)
        if not slots:
            continue
        resource = bindings[key]
        if (unit["id"] not in visible_ids or unit["id"] in visibility.markers
                or unit.get("missing_model") or unit.get("trigger_area")):
            skipped["hidden_or_unmapped"] += len(slots)
        elif (unit.get("nodes") != len(resource.bind) or unit.get("meshes") != len(resource.meshes)
              or not resource.meshes):
            skipped["binding_mismatch"] += len(slots)
        elif any(m.skin != -1 for m in resource.meshes):
            skipped["skinned_unit"] += len(slots)
        elif key not in dynamic:
            skipped["unverified_physics"] += len(slots)
        elif (unit.get("damage_state") or unit.get("damage_visibility")
              or not _static_source(unit, units)):
            skipped["unverified_placement"] += len(slots)
        else:
            root = np.asarray(unit["pose"], dtype=float)
            if (root.shape != (16,) or not np.isfinite(root).all()
                    or not np.array_equal(root[3::4], [0, 0, 0, 1])
                    or np.linalg.matrix_rank(root.reshape(4, 4)[:3, :3]) < 3):
                skipped["invalid_root"] += len(slots)
                continue
            poses = resource.bind @ root.reshape(4, 4)
            blocked = _blocked_nodes(resource, unit, visibility, dynamic[key])
            _append(result, stats, skipped, unit, slots, poses, blocked)
    stats["skipped"] = dict(skipped)
    return result, stats
