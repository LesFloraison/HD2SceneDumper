"""Small binary unit, shared GLB buffer and reordered runtime graph."""

import struct
import unittest
from unittest.mock import Mock, patch

import numpy as np

from mod.read_nodes import MESH, NODE
import unit_bindings as ub


HASH = "0x0123456789abcdef"
PART, KEY = "g_rubble_01", 4294958844
TABLE = 128 + 16 + 3 * 136
PIVOT = np.array([[0, 1, 0, 0], [-1, 0, 0, 0], [0, 0, 1, 0], [1, 2, 3, 1.]])
CHILD = np.eye(4)
CHILD[3, :3] = [0, 0, 4]
ROOT = np.array([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [-12, 17, 9, 1.]])
POINTS = np.array([[0, 0, 0, 1], [1, 0, 0, 1], [0, 2, 0, 1], [0, 0, 3, 1]])


def unit_bytes():
    data = bytearray(TABLE + 20 + 2*132)
    struct.pack_into("<I", data, 0x2c, 10800438)
    struct.pack_into("<I", data, 0x34, 128)
    struct.pack_into("<I", data, 0x64, TABLE)
    struct.pack_into("<I", data, 128, 3)
    for i, (local, bind) in enumerate(zip([np.eye(4), PIVOT, CHILD], [np.eye(4), PIVOT, CHILD @ PIVOT])):
        struct.pack_into("<16f", data, 144 + i*64, *local[:3, :3].ravel(), *local[3, :3], 1, 1, 1, 0)
        struct.pack_into("<16f", data, 144 + (3+i)*64, *bind.ravel())
    struct.pack_into("<6H3I", data, 144 + 6*64, 0, 0, 1, 0, 2, 1, 10, 11, KEY)
    struct.pack_into("<5I", data, TABLE, 2, 20, 152, 11, KEY)
    for i, key in enumerate([11, KEY]):
        start = TABLE + 20 + i*132
        struct.pack_into("<6f", data, start + 8, 0, 0, 0, 1, 2, 3)
        struct.pack_into("<4Ii", data, start + 40, key, i+1, i+1, 0, -1)
        struct.pack_into("<2I", data, start + 104, 1, 128)
        struct.pack_into("<I", data, start + 128, 0x1234abcd)
    return data


class Model:
    def __init__(self):
        self.doc = dict(scenes=[dict(nodes=[0])], nodes=[dict(extras=dict(hash=HASH+".unit"))])
        self.primitives = [dict(attributes=dict(POSITION=0), indices=i, extras=dict(slot="0x1234abcd"))
                           for i in (1, 2)]
        xyz = (POINTS @ CHILD @ PIVOT)[:, :3]
        self.buffers = [np.vstack([xyz, [900, -800, 700]]), np.array([0, 1, 2]), np.array([0, 1, 3])]

    def parts(self, kind):
        for p in self.primitives:
            yield PART, p, np.diag([1., -1., 1., 1.])

    def array(self, i):
        return self.buffers[i]


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.model = Model()
        self.resource = ub._parse_unit(HASH, unit_bytes())
        self.compiled = ub.compile_parts(self.model, self.resource)
        self.unit = dict(id=50, hash=HASH, pose=ROOT.ravel().tolist())
        self.meshes = np.array([(50, 0, 2, 7, KEY, 0), (50, 1, 1, 7, 11, 255)], dtype=MESH)
        self.nodes = np.zeros(3, dtype=NODE)
        self.nodes["flags"], self.nodes["parent"] = 7, [-1, 0, 1]
        self.nodes["world"] = self.resource.bind @ ROOT
        self.graph = Mock(metadata=dict(build="25480438"))
        self.graph.unit_nodes.return_value = self.nodes
        self.graph.unit_meshes.return_value = self.meshes

    def test_bind_and_independent_motion(self):
        self.assertEqual(self.compiled.parts[PART][:3], (KEY, 2, 1))
        rest = ub.resolve_parts(self.compiled, self.unit, self.graph)
        np.testing.assert_allclose(rest[PART], ROOT)
        live = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [3, -2, 1, 1.]]) @ PIVOT @ ROOT
        self.nodes["world"][2] = live
        self.meshes["visibility_raw"][0] = 255
        moved = ub.resolve_parts(self.compiled, self.unit, self.graph)
        np.testing.assert_allclose(POINTS @ CHILD @ PIVOT @ moved[PART], POINTS @ live)
        self.assertEqual(self.compiled.runtime, dict(verified=2))
        self.graph.unit_meshes.assert_called_with(50)
        self.graph.unit_nodes.assert_called_with(50)

    def test_runtime_rejects_conflicts(self):
        for column, index, value, reason in [
            (self.meshes["node"], 0, 1, "node_mismatch"),
            (self.meshes["name_key"], 0, 111, "missing"),
            (self.meshes["name_key"], 1, KEY, "ambiguous"),
            (self.meshes["flags"], 0, 1, "missing"),
            (self.meshes["flags"], 0, 2, "missing"),
            (self.nodes["parent"], 2, 0, "node_mismatch"),
            (self.nodes["flags"], 2, 6, "missing"),
            (self.nodes["world"], (0, 3, 0), 99, "root_mismatch"),
            (self.nodes["world"], (2, 0, 3), .15, "nonrigid"),
            (self.nodes["world"], (2, 0, 0), 0, "nonrigid"),
        ]:
            with self.subTest(reason=reason, index=index, value=value):
                original, column[index] = column[index], value
                self.compiled.runtime.clear()
                self.assertEqual(ub.resolve_parts(self.compiled, self.unit, self.graph), {})
                self.assertEqual(self.compiled.runtime, {reason: 1})
                column[index] = original

    def test_hierarchical_scale_preserves_shear(self):
        rotate = np.array([[.6, .8, 0, 0], [-.8, .6, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
        live = rotate @ CHILD @ np.diag([3, 1, .5, 1]) @ PIVOT @ ROOT
        self.nodes["world"][2] = live
        moved = ub.resolve_parts(self.compiled, self.unit, self.graph)
        np.testing.assert_allclose(POINTS @ CHILD @ PIVOT @ moved[PART], POINTS @ live, atol=1e-6)

    def set_local_poses(self):
        for i, m in enumerate([ROOT, PIVOT, CHILD]):
            self.nodes["local"][i] = [*m[:3, :3].ravel(), *m[3, :3], 1, 1, 1]

    def test_null_mesh_graph_needs_whole_rigid_hierarchy(self):
        self.set_local_poses()
        self.meshes["flags"] = 0
        self.meshes["node"] = -1
        self.meshes["name_key"] = 0
        checked = set()
        poses = ub.resolve_parts(self.compiled, self.unit, self.graph, checked)
        self.assertEqual(checked, {PART})
        np.testing.assert_array_equal(poses[PART], ROOT)
        self.assertEqual(self.compiled.runtime, dict(verified=1, disk_graph=1))
        self.nodes["local"][1, 9] += .001
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))
        self.set_local_poses()
        self.meshes["flags"][1] = 1
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))
        self.meshes["flags"][1] = 0
        self.compiled.rigid_only = False
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))

    def test_early_parent_encoding_needs_exact_signature_and_all_edges(self):
        self.set_local_poses()
        self.nodes["flags"][0] = 3
        self.nodes["parent"] = [-1, -1, 0]
        checked = set()
        poses = ub.resolve_parts(self.compiled, self.unit, self.graph, checked)
        np.testing.assert_array_equal(poses[PART], ROOT)
        self.assertEqual(checked, {PART})
        self.assertEqual(self.compiled.runtime["recovered_parent"], 1)
        for field, index, value in [("flags", 0, 7), ("flags", 1, 5), ("flags", 1, 3),
                                    ("parent", 1, 0), ("local", (1, 12), 1.001)]:
            with self.subTest(field=field, index=index, value=value):
                before = self.nodes[field][index]
                self.nodes[field][index] = value
                self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))
                self.nodes[field][index] = before

    def test_no_foreign_or_missing_graph(self):
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, None))
        self.assertFalse(ub.resolve_parts(self.compiled, dict(self.unit, hash="other"), self.graph))
        self.graph.unit_nodes.return_value = self.nodes[:2]
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))
        self.graph.unit_nodes.return_value = self.nodes
        self.graph.metadata["build"] = "24826606"
        self.assertFalse(ub.resolve_parts(self.compiled, self.unit, self.graph))
        self.assertEqual(self.compiled.runtime, dict(missing=3, build_mismatch=1))

    def test_no_skinning_by_assumption(self):
        for attribute in ("JOINTS_0", "WEIGHTS_0"):
            self.model.primitives[1]["attributes"][attribute] = 0
            self.assertEqual(ub.compile_parts(self.model, self.resource).reasons, dict(nonrigid=1))
            del self.model.primitives[1]["attributes"][attribute]
        self.resource.meshes[1].skin = 0
        self.assertEqual(ub.compile_parts(self.model, self.resource).reasons, dict(nonrigid=1))

    def test_conflicting_glb_or_disk(self):
        self.assertEqual(ub.compile_parts(self.model, None).reasons, dict(missing=1))
        for container, key, value, reason in [
            (self.model.doc["nodes"][0]["extras"], "hash", "other.unit", "resource_mismatch"),
            (self.model.primitives[0]["extras"], "slot", "0x00000000", "geometry_mismatch"),
            (self.model.buffers[0], (2, 0), 999., "geometry_mismatch"),
            (self.model.buffers[1], 0, 77, "geometry_mismatch"),
            (self.resource.names, 0, KEY, "ambiguous"),
        ]:
            with self.subTest(reason=reason, key=key):
                original, container[key] = container[key], value
                self.assertEqual(ub.compile_parts(self.model, self.resource).reasons, {reason: 1})
                container[key] = original
        self.resource.meshes[1].aabb_node = 0
        self.assertEqual(ub.compile_parts(self.model, self.resource).reasons, dict(node_mismatch=1))

    def shared_mesh(self):
        # Three disk materials use the same four vertices. Only the omitted
        # middle group uses vertex 3, which sets the upper bound in Z.
        data = unit_bytes() + bytes(8 + 3*24)
        start = TABLE + 152
        struct.pack_into("<II", data, start+104, 3, 128)
        struct.pack_into("<II", data, start+120, 3, 140)
        struct.pack_into("<3I", data, start+128, 0x1234abcd, 0x22222222, 0x1234abef)
        for i in range(3):
            struct.pack_into("<6I", data, start+140+i*24, i, 20, 4, 9+3*i, 3, 0)
        self.model.buffers = [(POINTS @ CHILD @ PIVOT)[:, :3], np.array([0, 1, 2], "<u2"),
                              np.array([2, 1, 0], "<u2")]
        self.model.buffers.append(self.model.buffers[0].copy())
        self.model.primitives[1]["attributes"]["POSITION"] = 3
        self.model.primitives[1]["extras"]["slot"] = "0x1234abef"
        return data

    def test_single_omitted_group_with_shared_positions(self):
        resource = ub._parse_unit(HASH, self.shared_mesh())
        compiled = ub.compile_parts(self.model, resource)
        self.assertEqual(compiled.parts[PART][:3], (KEY, 2, 1))
        np.testing.assert_allclose(ub.resolve_parts(compiled, self.unit, self.graph)[PART], ROOT)
        # Runtime evidence remains mandatory for the recovered part.
        self.meshes["node"][0] = 1
        self.assertFalse(ub.resolve_parts(compiled, self.unit, self.graph))

    def test_omitted_group_rejects_inconsistent_disk_ranges(self):
        data = self.shared_mesh()
        start = TABLE + 152
        for offset, value in [(120, 2), (124, 128), (124, 99999), (132, 0x1234abef),
                              (140, 1), (144, 21), (148, 3), (152, 7), (156, 4), (160, 1),
                              (164+4, 12), (164+8, 5), (164+12, 13), (164+16, 0)]:
            with self.subTest(offset=offset):
                bad = bytearray(data)
                struct.pack_into("<I", bad, start+offset, value)
                comp = ub.compile_parts(self.model, ub._parse_unit(HASH, bad))
                self.assertEqual(comp.reasons, dict(geometry_mismatch=1))

    def test_omitted_group_rejects_wrong_slot_indices_or_buffer(self):
        resource = ub._parse_unit(HASH, self.shared_mesh())
        for target, key, value in [
            (self.model.primitives[1]["extras"], "slot", "0x1234abcd"),
            (self.model.primitives[1]["extras"], "slot", "0x12340000"),
            (self.model.buffers, 1, np.array([0, 1, 4], "<u2")),
            (self.model.buffers, 1, np.array([0, 1, 2, 1, 2, 0], "<u2")),
            (self.model.buffers, 1, np.array([0, 1, 2], "<i4")),
            (self.model.buffers, 0, self.model.buffers[0][:3]),
            (self.model.buffers[3], (3, 0), .125),
            (resource.meshes[1].bounds, (1, 2), 3.01),
        ]:
            with self.subTest(key=key, value=value):
                old, target[key] = target[key], value
                comp = ub.compile_parts(self.model, resource)
                self.assertEqual(comp.reasons, dict(geometry_mismatch=1))
                target[key] = old
        self.model.primitives.reverse()
        self.assertEqual(ub.compile_parts(self.model, resource).reasons, dict(geometry_mismatch=1))

    def test_malformed_disk_tables(self):
        with self.assertRaises(ValueError):
            ub._parse_unit(HASH, unit_bytes()[:-1])
        for offset in (0x2c, 0x34, 0x64, 144, TABLE + 4, TABLE + 12, TABLE + 20 + 48, TABLE + 20 + 108):
            with self.subTest(offset=offset):
                data = unit_bytes()
                struct.pack_into("<I", data, offset, 0xffffffff)
                with self.assertRaises(ValueError):
                    ub._parse_unit(HASH, data)

    @patch("unit_bindings._run")
    def test_extract_only_requested_main(self, run):
        def extract(game, fd, out, *args):
            self.assertEqual(args, ("unit", HASH, "--model-format", "raw", "--raw-format", "main"))
            (out / (HASH+".unit.main")).write_bytes(unit_bytes())
            (out / "unrequested.unit.main").write_bytes(unit_bytes())
        run.side_effect = extract
        result = ub.prepare_bindings(dict(game="game", filediver="fd"), [HASH, "*", HASH])
        self.assertEqual(list(result), [HASH])
        self.assertEqual(result[HASH].meshes[1].node, 2)
        run.assert_called_once()
