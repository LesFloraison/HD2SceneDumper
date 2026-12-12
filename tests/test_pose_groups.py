"""Offline per-part grouping and independent checks of the prepared job."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np

from check_capture import compare_units
from export_scene import positions
from mesh_visibility import visibility_rows
from mod.read_nodes import MESH, NODE, read_nodes
from pose_groups import partition, record_partition


HASH = "0x1111222233334444"
KEY = "SM_unit_" + HASH[2:]
LEFT, RIGHT = "0x12340001", "0x12340002"
NAMES = [LEFT, RIGHT, LEFT, "unbound"]
ROOTS = np.array([[[0, 2, 0, 0], [-.5, 0, 0, 0], [0, 0, 1, 0], [8, -4, 2, 1]],
                  [[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [-3, 5, 2, 1]]], "<f4")
DELTA = np.array([[.6, .8, 0, 0], [-.8, .6, 0, 0], [0, 0, 1, 0], [2, 3, 1, 1]])


class Model:
    """Two rigid nodes, including a multi-material part, plus an unmatched part."""

    def __init__(self, bind):
        self.doc = dict(scenes=[dict(nodes=[0])], nodes=[dict(extras=dict(hash=HASH+".unit"))])
        self.bind = bind

    def parts(self, kind):
        for name in NAMES:
            yield name, dict(attributes=dict(POSITION=1 if name == LEFT else 2),
                             extras=dict(slot="0x00000003")), np.diag([1, -1, 1, 1])

    def array(self, node):
        xyz = np.array([[0, 0, 0, 1], [1, 1, 0, 1], [0, 0, 1, 1]])
        return (xyz @ self.bind[node])[:, :3]


class PoseGroupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        bind = np.tile(np.eye(4), (3, 1, 1))
        # A shared pivot makes co-moving placements bit-identical after float32 capture.
        bind[1:, 3, 0] = 1.5
        names = [0, int(LEFT, 16), int(RIGHT, 16)]
        meshes = [SimpleNamespace(key=names[i], node=i, aabb_node=i, skin=-1, slots=(3,),
                                  bounds=np.array([[0, 0, 0], [1, 1, 1]])) for i in (1, 2)]
        self.resource = SimpleNamespace(key=HASH, names=np.array(names), bind=bind,
                                        parents=[0, 0, 0], meshes=meshes)
        self.model = Model(bind)
        self.entries, self.nodes, self.meshes = [], np.zeros((2, 3), NODE), np.zeros((2, 2), MESH)
        for i, uid in enumerate([41, 7]):
            self.entries.append(dict(id=uid, hash=HASH, meshes=2, nodes=3, pose=ROOTS[i].ravel().tolist()))
            nodes, runtime = self.nodes[i], self.meshes[i]
            nodes["unit"], nodes["index"], nodes["parent"] = uid, [0, 1, 2], [-1, 0, 0]
            nodes["flags"], nodes["world"] = 5, bind @ ROOTS[i]
            runtime["unit"], runtime["index"], runtime["flags"] = uid, [0, 1], 3
            runtime["node"], runtime["name_key"] = [2, 1], names[2:0:-1]
        scene = dict(build="25480438", units=self.entries, nodes_file="nodes.json")
        info = dict(version=1, build=scene["build"], source="scene.json.units", skipped_units=0,
                    nodes=dict(file="nodes.bin", format="<IIiI16f15f", stride=NODE.itemsize,
                               fields=list(NODE.names), flags=dict(world=1, local=2, parent=4),
                               count=6, world_valid=6, local_valid=0, parent_valid=6),
                    meshes=dict(file="meshes.bin", format="<IIiIII", stride=MESH.itemsize,
                                fields=list(MESH.names), flags=dict(node_valid=1, name_read=2, mask_read=4),
                                count=4, node_valid=4, mask_read=0),
                    camera_getter_available=False, validated_camera_count=0, camera_units=[])
        (self.path / "scene.json").write_text(json.dumps(scene))
        (self.path / "nodes.json").write_text(json.dumps(info))

    def move(self, instance, node):
        self.nodes["world"][instance, node] = self.resource.bind[node] @ DELTA @ ROOTS[instance]

    def prepare(self, missing_resource=False, masks=False):
        if masks:
            info = json.loads((self.path / "nodes.json").read_text())
            info["meshes"]["mask_read"] = int(np.count_nonzero(self.meshes["flags"] & 4))
            (self.path / "nodes.json").write_text(json.dumps(info))
        self.nodes.tofile(self.path / "nodes.bin")
        self.meshes.tofile(self.path / "meshes.bin")
        graph = read_nodes(self.path)
        resource = None if missing_resource else self.resource
        hidden = visibility_rows(self.model, resource, self.entries, graph) if masks else {}
        batches, evidence, stats = partition(self.model, resource, self.entries, graph, KEY, hidden)
        job, report = dict(assets=[]), {}
        for key, members, transforms in batches:
            path = self.path / (key + ".transforms")
            positions(transforms).tofile(path)
            parts = [name for name in NAMES if name in members]
            job["assets"].append(dict(key=key, instances=str(path), parts=parts))
            if parts[0] in hidden:
                job["assets"][-1]["masked_rows"] = sorted(hidden[parts[0]])
        record_partition(job, report, KEY, evidence, stats)
        self.job = json.loads(json.dumps(job))
        self.stats = report["rigid_parts"]
        self.info = self.job["unit_components"][KEY]
        return batches

    def audit(self, job=None, valid=True):
        issues = []
        result = compare_units(self.path, self.path, job or self.job, issues)
        if valid:
            self.assertFalse(issues, result)
            self.assertEqual(result["checked"], 2)
            self.assertEqual(result["placements"], 2 * len(self.job["assets"]))
        else:
            self.assertIn("prepared unit instances differ from captured records", issues)
            self.assertTrue(result["mismatched"] or result["missing"])
        return result

    def test_split_keeps_each_instance_once_per_group_and_both_materials(self):
        self.move(0, 1)
        base, moving = self.prepare()
        self.assertEqual(base[:2], (KEY, {RIGHT, "unbound"}))
        self.assertEqual(moving[:2], (KEY + "_part001", {LEFT}))
        np.testing.assert_array_equal(base[2], ROOTS)
        np.testing.assert_allclose(moving[2], [DELTA @ ROOTS[0], ROOTS[1]], atol=1e-6)
        self.assertEqual(self.info["unit_ids"], [41, 7])
        self.assertEqual(self.info["parts"], NAMES)
        self.assertEqual(self.job["assets"][1]["parts"], [LEFT, LEFT])
        self.assertEqual(self.stats, dict(disk=dict(missing=1), runtime=dict(verified=4),
                                         changed=1, extra_assets=1, candidates=2, parts=3, part_instances=6))
        self.assertEqual(self.audit()["verified_part_poses"], 4)

    def test_unbound_and_rest_poses_do_not_split(self):
        self.nodes["world"][0, 1, 3, 0] += 5e-5
        for missing in [True, False]:
            with self.subTest(missing=missing):
                batch, = self.prepare(missing)
                self.assertEqual(batch[:2], (KEY, set(NAMES)))
                np.testing.assert_array_equal(batch[2], ROOTS)
                self.assertEqual(self.stats["changed"], 0)
                self.assertEqual(self.audit()["verified_part_poses"], 0 if missing else 4)

    def test_identical_motion_merges_only_when_all_instances_match(self):
        self.move(0, 1)
        self.move(0, 2)
        base, moving = self.prepare()
        self.assertEqual((base[1], moving[1]), ({"unbound"}, {LEFT, RIGHT}))
        self.assertEqual(self.stats["changed"], 2)
        self.audit()
        self.move(1, 2)
        base, left, right = self.prepare()
        self.assertEqual((base[1], left[1], right[1]), ({"unbound"}, {LEFT}, {RIGHT}))
        self.assertEqual(self.stats["changed"], 3)
        self.audit()

    def test_one_unmatched_instance_keeps_its_own_root(self):
        self.move(0, 1)
        self.move(1, 1)
        self.meshes["name_key"][1, 1] = 999
        _, moving = self.prepare()
        self.assertEqual(self.info["bindings"][LEFT]["indices"], [0])
        np.testing.assert_array_equal(moving[2][1], ROOTS[1])
        self.assertEqual(self.audit()["verified_part_poses"], 3)

    def test_same_pose_different_visibility_needs_separate_instances(self):
        self.model.doc["nodes"].extend([dict(name=LEFT, mesh=0), dict(name=RIGHT, mesh=1)])
        self.meshes["flags"] = 7
        self.meshes["visibility_raw"] = [[255, 0], [0, 255]]
        self.assertEqual(len(self.prepare(masks=True)), 3)
        self.assertEqual(self.info["mask_zero"], {LEFT: [0], RIGHT: [1]})
        self.assertEqual(self.audit()["masked_placements"], 2)
        for invalid in ([], [False], [-1], [1], [0, 0], [2], [1, 0]):
            with self.subTest(invalid=invalid):
                job = deepcopy(self.job)
                item = next(a for a in job["assets"] if LEFT in a["parts"])
                item["masked_rows"] = invalid
                job["unit_components"][KEY]["mask_zero"][LEFT] = invalid or [0]
                self.audit(job, valid=False)
        # A serialized zero without MASK_READ must not hide the second unit.
        self.meshes["flags"][1, 0] = 3
        self.assertEqual(len(self.prepare(masks=True)), 2)
        self.assertEqual(self.info["mask_zero"], {LEFT: [0]})
        self.assertEqual(self.audit()["masked_placements"], 1)

    def test_rejects_duplicate_missing_and_reassigned_parts(self):
        self.move(0, 1)
        self.prepare()
        for label, edit in [
            ("duplicate asset", lambda a: a.append(a[1])),
            ("missing split", lambda a: a.pop()),
            ("missing root", lambda a: a.pop(0)),
            ("missing primitive", lambda a: a[1]["parts"].pop()),
            ("duplicate primitive", lambda a: a[1]["parts"].append(LEFT)),
            ("repeated part in both groups", lambda a: a[0]["parts"].append(a[1]["parts"].pop())),
            ("swapped pose files", lambda a: a[1].update(instances=a[0]["instances"])),
        ]:
            with self.subTest(label):
                job = deepcopy(self.job)
                edit(job["assets"])
                self.audit(job, valid=False)

    def test_rejects_forged_binding_or_unit_order(self):
        self.move(0, 1)
        self.prepare()
        for field, value in [("indices", [0, 0]), ("indices", [2]), ("indices", [1]),
                             ("indices", [False, True]),
                             ("node", 2), ("name_key", int(RIGHT, 16)), ("parent", 2),
                             ("bind", np.eye(4).ravel().tolist())]:
            with self.subTest(field=field, value=value):
                job = deepcopy(self.job)
                job["unit_components"][KEY]["bindings"][LEFT][field] = value
                self.audit(job, valid=False)
        self.info["unit_ids"].reverse()
        self.audit(valid=False)

    def test_rejects_malformed_bindings(self):
        self.prepare()
        for value in [None, []]:
            with self.subTest(bindings=value):
                self.info["bindings"] = value
                self.audit(valid=False)

    def test_rejects_damaged_matrix_and_missing_instances(self):
        self.move(0, 1)
        self.prepare()
        for asset in self.job["assets"]:
            path = Path(asset["instances"])
            raw = path.read_bytes()
            for index in [0, 12, 17, 30]:
                with self.subTest(asset=asset["key"], index=index):
                    values = np.frombuffer(raw, "<f4").copy()
                    values[index] += 2.
                    values.tofile(path)
                    self.audit(valid=False)
            path.write_bytes(raw[:-64])
            self.audit(valid=False)
            for n in (1, 2, 3):
                with self.subTest(extra_bytes=n):
                    path.write_bytes(raw + bytes(n))
                    self.audit(valid=False)
            path.write_bytes(raw)
        self.audit()
