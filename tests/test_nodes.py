"""Portable fixtures for the HellForge graph sidecar. No game or SDK needed."""

import json
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from mod.read_nodes import read_nodes


ROOT = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 3, 4.5, -6, 1]
CHILD = [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 2, 0, -3, 5, 6, 1]
LOCAL = [0, 1, 0, -1, 0, 0, 0, 0, 1, 1.5, 2, 3, 1, 1, 2]


class NodeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "节点 fixture"
        self.path.mkdir()
        self.scene = dict(build="25480438", nodes_file="nodes.json", camera=CHILD, units=[
            dict(id=0xF0000042, nodes=2, meshes=2, pose=ROOT),
            dict(id=5, nodes=1, meshes=0, pose=ROOT),
            dict(id=6, nodes=1, meshes=1, pose=ROOT),
            dict(id=7, nodes=2, meshes=3, pose=ROOT)])
        self.info = dict(
            version=1, build="25480438", source="scene.json.units", skipped_units=1,
            nodes=dict(file="nodes.bin", format="<IIiI16f15f", stride=140,
                       fields=["unit", "index", "parent", "flags", "world", "local"],
                       flags=dict(world=1, local=2, parent=4), count=4,
                       world_valid=3, local_valid=1, parent_valid=3),
            meshes=dict(file="meshes.bin", format="<IIiIII", stride=24,
                        fields=["unit", "index", "node", "flags", "name_key", "visibility_raw"],
                        flags=dict(node_valid=1, name_read=2, mask_read=4), count=3,
                        node_valid=2, mask_read=1, visibility_semantics_verified=False),
            camera_getter_available=True, validated_camera_count=1, active_camera_verified=False,
            camera_units=[dict(unit=0xF0000042, count=2, cameras=[
                dict(index=1, node=1, render_id=3, pose=CHILD, near=.25, far=1000, vertical_fov=1.25,
                     projection_type=1, matches_last_render=True)])])
        self.nodes = [[0xF0000042, 0, -1, 5, *ROOT, *([0] * 15)],
                      [0xF0000042, 1, 0, 7, *CHILD, *LOCAL],
                      [5, 0, -1, 0, *([0] * 31)],
                      [6, 0, -1, 5, *ROOT, *([0] * 15)]]
        self.meshes = [[0xF0000042, 0, 1, 7, 0x810000f1, 0xfe],
                       [0xF0000042, 1, 0, 3, 0x1234, 0],
                       [6, 0, -1, 0, 0, 0]]

    def write(self):
        (self.path / "scene.json").write_text(json.dumps(self.scene), encoding="utf8")
        (self.path / "nodes.json").write_text(json.dumps(self.info), encoding="utf8")
        for key, rows in (("nodes", self.nodes), ("meshes", self.meshes)):
            raw = b"".join(struct.pack(self.info[key]["format"], *r) for r in rows)
            (self.path / (key + ".bin")).write_bytes(raw)

    def test_old_capture_does_not_open_unpublished_files(self):
        del self.scene["nodes_file"]
        self.assertIsNone(read_nodes(self.path, self.scene))
        self.write()
        self.assertIsNone(read_nodes(self.path))

    def test_lookup_and_coverage(self):
        self.write()
        data = read_nodes(self.path)
        self.assertEqual((data.nodes.dtype.itemsize, data.meshes.dtype.itemsize), (140, 24))
        self.assertFalse(data.nodes.flags.writeable or data.meshes.flags.writeable)
        np.testing.assert_array_equal(data.unit_nodes(0xF0000042)["world"][1].ravel(), CHILD)
        np.testing.assert_array_equal(data.unit_nodes(0xF0000042)["local"][1], LOCAL)
        self.assertEqual(data.unit_nodes(0xF0000042)["parent"].tolist(), [-1, 0])
        self.assertEqual(data.unit_meshes(0xF0000042)["node"].tolist(), [1, 0])
        self.assertEqual(int(data.unit_meshes(6)[0]["node"]), -1)
        self.assertEqual(len(data.unit_meshes(5)), 0)
        self.assertEqual(len(data.unit_nodes(7)), 0)
        summary = json.loads(json.dumps(data.summary(), allow_nan=False))
        self.assertEqual(summary["skipped_units"], 1)
        self.assertEqual(summary["root_matches"], 2)
        self.assertEqual(summary["root_invalid"], 1)
        self.assertEqual(summary["nodes"]["expected"], 6)
        self.assertEqual(summary["nodes"]["nonroot_world_valid"], 1)
        self.assertEqual(summary["meshes"]["expected"], 6)
        self.assertEqual(summary["meshes"]["raw_mask_histogram"], {"0xfe": 1})
        self.assertFalse(summary["meshes"]["visibility_semantics_verified"])
        self.assertEqual(summary["cameras"], dict(getter_available=True, declared=2, validated=1,
                                                  matches_last_render=1, active_camera_verified=False))

    def test_no_tables_for_skipped_units(self):
        self.nodes.clear()
        self.meshes.clear()
        self.info["nodes"].update(count=0, world_valid=0, local_valid=0, parent_valid=0)
        self.info["meshes"].update(count=0, node_valid=0, mask_read=0)
        self.info.update(skipped_units=4, camera_units=[], validated_camera_count=0)
        self.write()
        self.assertEqual(read_nodes(self.path).summary()["units_captured"], 0)

    def test_reject_bad_file_and_metadata(self):
        self.write()
        (self.path / "meshes.bin").write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            read_nodes(self.path)
        self.info["nodes"]["file"] = "../outside.bin"
        self.write()
        with self.assertRaises(ValueError):
            read_nodes(self.path)
        self.info["nodes"]["file"] = "nodes.bin"
        self.info["meshes"]["mask_read"] = 3
        self.write()
        with self.assertRaises(ValueError):
            read_nodes(self.path)

    def test_reject_invalid_associations(self):
        for row, index, value in ((self.meshes[0], 2, 2), (self.nodes[1], 2, 1),
                                  (self.nodes[2], 0, 777), (self.nodes[1], 1, 9),
                                  (self.nodes[1], 4, float("nan")), (self.meshes[1], 3, 4),
                                  (self.meshes[0], 5, 256)):
            with self.subTest(index=index, value=value):
                old, row[index] = row[index], value
                self.write()
                with self.assertRaises(ValueError):
                    read_nodes(self.path)
                row[index] = old
        self.info["camera_units"][0]["cameras"][0]["node"] = 0
        self.write()
        with self.assertRaisesRegex(ValueError, "camera"):
            read_nodes(self.path)

    def test_changed_root_counted_separately(self):
        self.scene["units"][0]["pose"] = CHILD
        self.write()
        result = read_nodes(self.path, self.scene).summary()
        self.assertEqual((result["root_matches"], result["root_mismatches"]), (1, 1))
