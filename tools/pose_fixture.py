"""Create a diagnostic input snapshot using a local wall's real bind poses.

Run python tools/pose_fixture.py in the repository. This does not import a map.
"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import export_scene as ex
from assets import resolve_assets
from glb import Model
from mod.read_nodes import BOUND, LOCAL, MASK_READ, MESH, NAME_READ, NODE, PARENT, WORLD, read_nodes
from unit_bindings import compile_parts, prepare_bindings, resolve_parts


RESOURCE = "0xbcfa04e9bdfc80d6"
MOVING = "g_rubble_02"
OUTPUT = ROOT / ".cache" / "pose-fixture"


def _instance(resource, root, moving_node, delta, uid):
    world = resource.bind @ root
    world[moving_node] = resource.bind[moving_node] @ delta @ root
    local = world @ np.linalg.inv(world[resource.parents])
    local[0] = root
    scales = np.linalg.norm(local[:, :3, :3], axis=2)
    rotations = local[:, :3, :3] / scales[:, :, None]
    np.testing.assert_allclose(rotations @ rotations.transpose(0, 2, 1),
                               np.tile(np.eye(3), (len(world), 1, 1)), atol=1e-5)
    nodes = np.zeros(len(world), NODE)
    nodes["unit"] = uid
    nodes["index"] = np.arange(len(nodes))
    nodes["world"] = world
    nodes["local"] = np.column_stack((rotations.reshape(-1, 9), local[:, 3, :3], scales))
    nodes["parent"] = resource.parents
    nodes["parent"][0] = -1
    nodes["flags"] = WORLD | LOCAL | PARENT
    # Shuffle runtime ordinals to ensure the importer uses names and graph links.
    meshes = np.array([(uid, i, m.node, BOUND | NAME_READ, m.key, 0)
                       for i, m in enumerate(reversed(resource.meshes))], dtype=MESH)
    unit = dict(id=uid, hash=RESOURCE, nodes=len(nodes), meshes=len(meshes), terrains=0,
                level=0, pose=root.ravel().tolist())
    return unit, nodes, meshes


def make(folder=OUTPUT):
    settings = ROOT / "settings.json"
    cfg = ex.DEFAULTS | (ex.read(settings) if settings.exists() else {})
    resource = prepare_bindings(cfg, [RESOURCE])[RESOURCE]
    with TemporaryDirectory() as cache:
        models = resolve_assets({RESOURCE}, set(), cfg["game"], cfg["filediver"], Path(cache))
        compiled = compile_parts(Model(models["unit", RESOURCE]), resource)
    if set(compiled.parts) != {MOVING, "g_rubble_01", "g_se_wallmed_wall_full"}:
        raise ValueError(f"Unexpected wall geometry or bind data {compiled.reasons}")
    node = compiled.parts[MOVING][1]
    if node in resource.parents:
        raise ValueError("Expected a leaf node")

    # Row-vector rotation before nonuniform root scaling produces genuine shear.
    first = np.array([[0, 2, 0, 0], [-.5, 0, 0, 0], [0, 0, 1, 0], [8, -4, 2, 1.]])
    second = np.array([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [-3, 5, 2, 1.]])
    delta = np.array([[.6, .8, 0, 0], [-.8, .6, 0, 0], [0, 0, 1, 0], [2, 3, 1, 1.]])
    units, nodes, meshes = zip(_instance(resource, first, node, delta, 1),
                               _instance(resource, second, node, np.eye(4), 2))
    nodes, meshes = np.concatenate(nodes), np.concatenate(meshes)
    scene = dict(version=1, build="25480438", source="pose_fixture", test_only=True, terrain=False,
                 world_count=len(units), units=units, camera=None, nodes_file="nodes.json")
    info = dict(version=1, build=scene["build"], source="scene.json.units", skipped_units=0,
                nodes=dict(file="nodes.bin", format="<IIiI16f15f", stride=NODE.itemsize,
                           fields=list(NODE.names), flags=dict(world=WORLD, local=LOCAL, parent=PARENT),
                           count=len(nodes), world_valid=len(nodes), local_valid=len(nodes),
                           parent_valid=len(nodes)),
                meshes=dict(file="meshes.bin", format="<IIiIII", stride=MESH.itemsize,
                            fields=list(MESH.names), flags=dict(node_valid=BOUND, name_read=NAME_READ,
                                                               mask_read=MASK_READ),
                            count=len(meshes), node_valid=len(meshes), mask_read=0,
                            visibility_semantics_verified=False),
                camera_getter_available=False, validated_camera_count=0, active_camera_verified=False,
                camera_units=[])
    folder.mkdir(parents=True, exist_ok=True)
    nodes.tofile(folder / "nodes.bin")
    meshes.tofile(folder / "meshes.bin")
    ex.write(folder / "nodes.json", info)
    ex.write(folder / "scene.json", scene)

    data = read_nodes(folder)
    for unit, root in zip(units, (first, second)):
        poses = resolve_parts(compiled, unit, data)
        for name in compiled.parts:
            expected = delta @ first if unit["id"] == 1 and name == MOVING else root
            np.testing.assert_allclose(poses[name], expected, rtol=0, atol=1e-6)
    return folder


if __name__ == "__main__":
    print(make())
