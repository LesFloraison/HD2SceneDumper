"""Select reversible hides from the captured CPU mesh visibility byte.

Only zero disables every category. A nonzero mask is not proof of a draw.
The final GPU pass, LOD selection and per-material flags are not captured.
"""

from collections import Counter, defaultdict

import numpy as np

from mod.read_nodes import BOUND, MASK_READ, NAME_READ, WORLD
from unit_bindings import _thin


POND = "0x706528f935cde9e3"
RECT_POND = "0x9894214b0a055659"
# Duplicate pass node, visible node, visible name and triangle corner count.
POND_PARTS = {POND: (0xcb22a1ad, 0xb75e6b5f, "Circle", 90),
              RECT_POND: (0xc48cc50a, 0xbc734954, "Plane", 6)}
POD = "0x583ecde0d7718126"


def _surface_helpers(model, resource, entries, nodes):
    """Separate a terrain cutter and a coincident secondary water pass."""
    pond = POND_PARTS.get(resource.key)
    expected = {pond[0]: 2, pond[1]: 3} if pond else {0x55077c75: 80}
    disk = {m.key: m for m in resource.meshes}
    if len(disk) != len(resource.meshes) or not expected.keys() <= disk.keys():
        return set()
    for unit in entries:
        rows = nodes.unit_meshes(unit["id"])
        graph = nodes.unit_nodes(unit["id"])
        if (unit["hash"] != resource.key or len(rows) != len(disk) or len(graph) != len(resource.bind)
                or not np.all(rows["flags"] == (BOUND | NAME_READ | MASK_READ))):
            return set()
        for key, index in expected.items():
            match = rows[rows["name_key"] == key]
            if (len(match) != 1 or match[0]["visibility_raw"] != 255 or match[0]["node"] != index
                    or disk[key].node != index or not graph[index]["flags"] & WORLD
                    or not np.allclose(resource.bind[index] @ np.asarray(unit["pose"]).reshape(4, 4),
                                       graph[index]["world"], atol=1e-4, rtol=0)):
                return set()
    parts = list(model.parts("unit"))
    if len(parts) != 2 or any(p.get("material") is None for n,p,w in parts):
        return set()
    info = {n: (p.get("extras", {}).get("slot"),
                model.doc["materials"][p["material"]].get("extras", {}).get("filediver_material_name"))
            for n,p,w in parts}
    if not pond:
        if ("g_hellpod" in info and info.get("g_black_hole") ==
                ("0x88d9d34d", "content/fac_helldivers/hellpod/hellpod/hellpod_cutter")):
            return {"g_black_hole"}
        return set()
    helper = f"0x{pond[0]:08x}"
    if info != {helper: ("0x18ec8ec3", "0x39cf7cb7bc93335a"),
                pond[2]: ("0x772fdbbf", "0xce2befb49cf24c0a")}:
        return set()
    triangles = [model.array(p["attributes"]["POSITION"])[model.array(p["indices"]).ravel()]
                 for n,p,w in parts]
    if (triangles[0].shape == (pond[3], 3) and np.array_equal(*triangles)
            and np.array_equal(parts[0][2], parts[1][2])):
        return {helper}
    return set()


def extra_display_parts(model, resource, entries, nodes):
    """Separate Filediver display geometry from the runtime mesh inventory.

    The observed medium cape includes overlapping render alternatives. Keep
    the most detailed registered mesh visible for the static preview. This is
    not a captured LOD decision. Preserve the other parts as editor helpers.
    """
    if not resource or not nodes or str(nodes.metadata.get("build")) != "25480438":
        return set()
    if resource.key == POD or resource.key in POND_PARTS:
        return _surface_helpers(model, resource, entries, nodes)
    if resource.key not in ("0x4d1c334d294dfa97", "0x3c33cf10a26cbb3e"):
        return set()
    avatar = resource.key == "0x4d1c334d294dfa97"
    expected = ({0x4c3a8f75: 102} if avatar else
                {0xff2f36fa: 22, 0xa61438bc: 47, 0x2a928fcd: 48, 0x463c7e9c: 49})
    if (len(resource.meshes) != len(expected)
            or {m.key: m.node for m in resource.meshes} != expected):
        return set()
    for unit in entries:
        rows = nodes.unit_meshes(unit["id"])
        if (unit["hash"] != resource.key or len(rows) != len(expected)
                or not np.all(rows["flags"] == (BOUND | NAME_READ | MASK_READ))
                or {int(m["name_key"]): int(m["node"]) for m in rows} != expected
                or (not avatar and not np.all(rows["visibility_raw"] == 255))):
            return set()
    parts = [(n, p.get("material"), p.get("extras", {}).get("slot")) for n,p,_ in model.parts("unit")]
    display = "g_cape_standard_display"
    if avatar:
        if (len(parts) == 2 and (display, None, "0x093fc934") in parts
                and any(n == "g_body" and slot == "0xa5bdd780" for n, _, slot in parts)):
            return {display}
        return set()
    main = "g_medium_cape"
    alternatives = {main + suffix for suffix in ("_simple", "_simple_partial", "_simple_backpack",
                                                  "_lod0_backpack", "_lod0", "_lod1_backpack")}
    if (len(parts) == 7 and {n for n, _, _ in parts} == alternatives | {main}
            and len({mat for _, mat, _ in parts}) == 1
            and all(mat is not None and slot == "0xffcdb65b" for _, mat, slot in parts)):
        return alternatives
    return set()


def _matches(model, resource):
    # A baked skin overlays vertex arrays but keeps the same GLB inventory.
    doc = getattr(model, "source", model).doc
    roots = doc["scenes"][doc.get("scene", 0)]["nodes"]
    tags = [doc["nodes"][i].get("extras", {}).get("hash") for i in roots]
    if tags != [resource.key + ".unit"]:
        return {}
    # Several material primitives can share one node. Two different mesh
    # nodes resolving to one ThinHash make the correspondence ambiguous.
    glb_names = Counter(_thin(n.get("name", "")) for n in doc["nodes"] if "mesh" in n)
    disk_names = Counter(m.key for m in resource.meshes)
    joints = Counter(map(int, resource.names))
    disk = {m.key: m for m in resource.meshes}
    groups = defaultdict(list)
    for name, primitive, _ in model.parts("unit"):
        groups[name].append(primitive.get("extras", {}).get("slot"))
    result = {}
    for name, slots in groups.items():
        key = _thin(name)
        if not name or glb_names[key] != 1 or disk_names[key] != 1 or joints[key] != 1:
            continue
        mesh = disk[key]
        if (0 <= mesh.node < len(resource.names) and resource.names[mesh.node] == key
                and set(slots) <= {f"0x{s:08x}" for s in mesh.slots}):
            result[key] = (name, mesh.node)
    return result


def visibility_rows(model, resource, entries, nodes):
    """Return {emitted GLB part name: hidden indices in entries}, omitting empty sets.

    Never interpret a zero-filled missing mesh record as a visibility decision.
    Match each instance separately. Damaged and intact copies often coexist.
    """
    if not resource or nodes is None or str(nodes.metadata["build"]) != "25480438":
        return {}
    matches = _matches(model, resource)
    if not matches:
        return {}
    hidden = defaultdict(set)
    for index, unit in enumerate(entries):
        if unit["hash"] != resource.key:
            continue
        rows = nodes.unit_meshes(unit["id"])
        if (len(rows) != len(resource.meshes) or not np.all(rows["flags"] & NAME_READ)
                or not np.any(rows["visibility_raw"] == 0)):
            continue
        graph = nodes.unit_nodes(unit["id"])
        if (len(graph) != len(resource.bind) or not graph[0]["flags"] & WORLD
                or not np.array_equal(graph[0]["world"].ravel(), np.asarray(unit["pose"], "<f4").ravel())):
            continue
        counts = Counter(map(int, rows["name_key"]))
        for row in rows:
            key = int(row["name_key"])
            if (key not in matches or counts[key] != 1 or row["visibility_raw"] != 0
                    or not row["flags"] & MASK_READ or not row["flags"] & BOUND):
                continue
            name, node = matches[key]
            if int(row["node"]) == node and graph[node]["flags"] & WORLD:
                hidden[name].add(index)
    return dict(hidden)
