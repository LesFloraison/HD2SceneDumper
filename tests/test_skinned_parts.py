"""Synthetic two-joint skin with independent static, rig and runtime inputs."""

import hashlib
import json
from types import SimpleNamespace
import struct
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from glb import convert_model
from mod.read_nodes import MESH, NODE
import skinned_parts as skin


HASH = "0x1234567890abcdef"
NAME = "0x00000004"
ROOT = np.array([[0, 2, 0, 0], [-.5, 0, 0, 0], [0, 0, 1, 0], [7, 8, 9, 1.]])
GLTF = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1.]])


def resource():
    bind = np.tile(np.eye(4), (4, 1, 1))
    bind[1:, 3, :3] = [[1, 2, 0], [2, 4, 0], [3, 5, 1]]
    mesh = SimpleNamespace(node=3, aabb_node=3, key=4, skin=0,
                           bounds=np.array([[0, 0, 0], [1, 1, 0]]), slots=(55,))
    main = bytearray(308)
    struct.pack_into("<I", main, 0x58, 128)
    struct.pack_into("<6I", main, 128, 1, 8, 2, 16, 144, 152)
    palette = bind[3] @ np.linalg.inv(bind[[1, 2]])
    main[152:280] = palette.astype("<f4").tobytes()
    struct.pack_into("<7I", main, 280, 1, 2, 1, 12, 2, 0, 1)
    return SimpleNamespace(key=HASH, bind=bind, parents=np.zeros(4, "<u2"),
                           meshes=[mesh], names=np.arange(1, 5, dtype="<u4"), main=main)


class Model:
    def __init__(self, r, rig=False):
        root = dict(extras=dict(hash=HASH+".unit"), children=[0, 5])
        nodes = [dict(name="Bone_00000001", matrix=GLTF.ravel().tolist(), children=[1, 2, 3])]
        nodes.extend(dict(name=f"0x{i+1:08x}", matrix=r.bind[i].ravel().tolist()) for i in range(1, 4))
        nodes.extend([root, dict(mesh=0, skin=0, name=NAME)])
        self.doc = dict(nodes=nodes, scenes=[dict(nodes=[4])], bufferViews=[{}],
                        skins=[dict(name=HASH, joints=list(range(4)), skeleton=4, inverseBindMatrices=0)],
                        accessors=[dict(componentType=5126, type="MAT4", count=4, bufferView=0)])
        self.ibm = np.linalg.inv(r.bind @ GLTF).astype("<f4")
        attrs = dict(POSITION=0, NORMAL=1, TANGENT=2, JOINTS_0=3, WEIGHTS_0=4, TEXCOORD_0=5)
        self.p = dict(attributes=attrs, indices=6, extras=dict(slot="0x00000037"))
        self.buffers = [
            np.array([[3, 5, 1], [4, 5, 1], [3, 6, 1], [999, 999, 999]], "<f4"),
            np.tile([0., 0, 1.], (4, 1)),
            np.tile([1., 0, 0, 1.], (4, 1)),
            np.tile(np.array([1, 2, 0, 0], "u1"), (4, 1)),
            np.array([[1., 0, 0, 0], [.25, .75, 0, 0], [0, 1, 0, 0], [0, 0, 0, 0]], "<f4"),
            np.array([[0., 0.], [1, 0], [0, 1], [0, 0]]),
            np.array([[0], [1], [2]], "<u2"),
        ]
        if rig:
            for arr in self.buffers[:3]:
                arr[:, :3] = arr[:, :3] @ GLTF[:3, :3]

    def parts(self, kind):
        # The unverified part intentionally aliases the original buffer.
        for name in (NAME, "unknown"):
            yield name, self.p, np.diag([1., -1., 1., 1.])

    def view(self, i):
        return self.ibm.tobytes()

    def array(self, i):
        return self.buffers[i]

    def material(self, *args):
        return {"key": "M_Test"}


class SkinTests(unittest.TestCase):
    def setUp(self):
        self.r = resource()
        self.model, self.rig = Model(self.r), Model(self.r, True)
        self.unit = dict(id=42, hash=HASH, pose=ROOT.ravel().tolist())
        self.nodes = np.zeros(4, NODE)
        self.nodes["flags"], self.nodes["parent"] = 5, [-1, 0, 0, 0]
        self.nodes["world"] = self.r.bind @ ROOT
        self.meshes = np.array([(42, 0, 3, 3, 4, 0)], MESH)
        self.data = SimpleNamespace(metadata=dict(build="25480438"), unit_nodes=lambda uid: self.nodes,
                                    unit_meshes=lambda uid: self.meshes)
        self.compiled = skin._compile(self.model, self.r, self.rig)

    def candidate(self):
        return skin.skin_candidate(self.model, self.r, [self.unit], self.data)

    def test_no_work_for_rest_or_repeated_instances(self):
        self.assertFalse(self.candidate())
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data))
        self.nodes["world"][2, 3, 2] += 1.
        self.assertTrue(self.candidate())
        self.assertFalse(skin.skin_candidate(self.model, self.r, [self.unit]*2, self.data))
        self.assertFalse(skin.skin_candidate(self.model, self.r, [self.unit], None))
        del self.model.p["attributes"]["WEIGHTS_0"]
        self.assertFalse(self.candidate())

    def test_weighted_motion_keeps_root_local_pose_and_unmatched_primitive(self):
        original = self.model.array(0).copy()
        self.nodes["world"][1, 3, 0] += 2
        self.nodes["world"][2, 3, 2] -= 3
        posed = skin.bake_skin(self.compiled, self.unit, self.data)
        first, second = posed.parts("unit")
        xyz = posed.array(first[1]["attributes"]["POSITION"])
        world = xyz[:3] @ ROOT[:3, :3] + ROOT[3, :3]
        expected = original[:3] @ ROOT[:3, :3] + ROOT[3, :3]
        expected += [[2, 0, 0], [.5, 0, -2.25], [0, 0, -3]]
        np.testing.assert_allclose(world, expected)
        np.testing.assert_array_equal(xyz[3], original[3])
        np.testing.assert_array_equal(posed.array(second[1]["attributes"]["POSITION"]), original)
        np.testing.assert_array_equal(self.model.array(0), original)
        self.assertEqual(self.compiled.stats["moved_vertices"], 3)
        evidence = json.loads(json.dumps(self.compiled.evidence, allow_nan=False))
        self.assertEqual(evidence["parts"][NAME]["joints"], [1, 2])
        self.assertNotIn("unknown", evidence["parts"])
        with TemporaryDirectory() as d:
            result = convert_model(None, "unit", "SM_Test", Path(d), model=posed)
            verts = np.fromfile(result["geometry"], "<f4", count=48, offset=8).reshape(6, 8)
            np.testing.assert_allclose(verts[:3, :3], xyz[:3] * [100, -100, 100])
            np.testing.assert_allclose(verts[3:, :3], original[:3] * [100, -100, 100])

    def test_weighted_rotation_also_transforms_normal_and_tangent(self):
        rotate = np.array([[0, 0, 1, 0], [0, 1, 0, 0], [-1, 0, 0, 0], [0, 0, 0, 1.]])
        self.nodes["world"][1:3] = self.r.bind[1:3] @ rotate @ ROOT
        posed = skin.bake_skin(self.compiled, self.unit, self.data)
        attrs = next(posed.parts("unit"))[1]["attributes"]
        for i, name in enumerate(["POSITION", "NORMAL", "TANGENT"]):
            np.testing.assert_allclose(posed.array(attrs[name])[:3, :3],
                                       self.model.array(i)[:3, :3] @ rotate[:3, :3])

    def test_mismatched_graph_falls_back(self):
        self.nodes["world"][1, 3, 0] += 2
        for col, idx, bad in [(self.meshes["node"], 0, 1), (self.meshes["name_key"], 0, 99),
                              (self.nodes["parent"], 2, 1), (self.nodes["flags"], 2, 4),
                              (self.nodes["world"], (0, 3, 0), 666), (self.nodes["world"], (2, 2, 2), 0)]:
            with self.subTest(idx=idx, value=bad):
                old, col[idx] = col[idx], bad
                self.assertFalse(self.candidate())
                self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data))
                col[idx] = old

    def local_fixture(self):
        self.nodes["flags"] = 3  # Live WORLD and LOCAL, parent getter unavailable.
        self.nodes["parent"] = -1
        local = self.r.bind.copy()
        local[1, 3, 2] += .25
        self.nodes["world"] = local @ ROOT
        self.nodes["local"] = np.column_stack((local[:, :3, :3].reshape(-1, 9), local[:, 3, :3],
                                               np.ones((len(local), 3))))

    def test_missing_parent_requires_local_times_parent_world(self):
        self.local_fixture()
        self.assertTrue(self.candidate())
        self.assertIsNotNone(skin.bake_skin(self.compiled, self.unit, self.data))
        self.assertEqual(self.compiled.evidence["parts"][NAME]["local_confirmed"], [1, 2, 3])
        self.nodes["local"][2, 9] += .1
        self.assertFalse(self.candidate())
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data))
        self.nodes["local"][2, 9] -= .1
        self.nodes["flags"][2] = 1
        self.assertFalse(self.candidate())

    def linked_fixture(self):
        self.local_fixture()
        self.owner = resource()
        self.owner.key = "0x1234567890abcdff"
        self.owner_unit = dict(self.unit, id=43, hash=self.owner.key)
        self.owner_nodes = self.nodes.copy()
        self.data.unit_nodes = lambda uid: self.nodes if uid == 42 else self.owner_nodes
        self.nodes["local"][1:3] = self.nodes["local"][0]
        return skin.skin_links({self.owner.key: self.owner}, {self.owner.key: [self.owner_unit]}, self.data)

    def test_copied_bones_require_matching_owner(self):
        links = self.linked_fixture()
        self.assertFalse(self.candidate())
        self.assertTrue(skin.skin_candidate(self.model, self.r, [self.unit], self.data, links=links))
        self.assertIsNotNone(skin.bake_skin(self.compiled, self.unit, self.data, links=links))
        linked = self.compiled.evidence["parts"][NAME]["linked_skeleton"]
        self.assertEqual(linked, dict(unit_id=43, hash=self.owner.key, nodes=[1, 2], attached_nodes=[1, 2]))
        self.nodes["world"][2, 3, 1] += .01
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data, links=links))

    def cape_fixture(self):
        # Use a separate collision box and a translated mesh. Its raw palette
        # is in unit space. The GLB already includes the translation.
        links = self.linked_fixture()
        mesh = self.r.meshes[0]
        mesh.aabb_node, mesh.slots = 22, (0xffcdb65b,)
        self.model.p["extras"]["slot"] = "0xffcdb65b"
        self.r.main[152:280] = np.linalg.inv(self.r.bind[[1, 2]]).astype("<f4").tobytes()
        digest = hashlib.sha256(self.model.array(6).tobytes())
        for key, index in sorted(self.model.p["attributes"].items()):
            digest.update(key.encode())
            digest.update(self.model.array(index).tobytes())
        fixture = patch.multiple(skin.cape_skin, RESOURCE=HASH,
                                 MAIN_SHA256=hashlib.sha256(self.r.main).hexdigest(),
                                 _PARTS={NAME: (3, digest.hexdigest())},
                                 _BIND_SHA256=hashlib.sha256(self.r.bind[1:].astype("<f4").tobytes()).hexdigest())
        fixture.start()
        self.addCleanup(fixture.stop)
        return links

    @patch("skinned_parts._run")
    def test_cape_removes_mesh_translation_before_world_skinning(self, run):
        links = self.cape_fixture()
        self.assertTrue(skin.skin_candidate(self.model, self.r, [self.unit], self.data, links))
        compiled = skin.compile_skin({}, self.model, self.r)
        run.assert_not_called()
        self.assertEqual(set(compiled.parts), {NAME})
        self.assertIsNone(skin.bake_skin(compiled, self.unit, self.data))
        posed = skin.bake_skin(compiled, self.unit, self.data, links)
        attrs = next(posed.parts("unit"))[1]["attributes"]
        actual = posed.array(attrs["POSITION"])[:3]
        np.testing.assert_allclose(actual, [[0, 0, .25], [1, 0, .0625], [0, 1, 0]], rtol=0, atol=1e-12)
        evidence = compiled.evidence["parts"][NAME]
        self.assertEqual(evidence["glb_mesh_bind"], self.r.bind[3].tolist())
        self.assertEqual(evidence["linked_skeleton"]["attached_nodes"], [1, 2])
        self.assertFalse(compiled.evidence["cloth_verified"])

    def test_cape_rejects_modified_reference_streams_or_metadata(self):
        self.cape_fixture()
        mesh = self.r.meshes[0]
        for target, key, value in [
            (self.r.main, 0, 1), (mesh.__dict__, "aabb_node", 0), (mesh.__dict__, "slots", (1,)),
            (self.model.p["extras"], "slot", "0xdeadbeef"), (self.model.buffers[0], (0, 2), .125),
            (self.model.buffers[3], (1, 1), 1), (self.model.buffers[4], (0, 0), .99),
            (self.model.buffers[6], (0, 0), 1), (self.r.bind, (3, 3, 1), 10.),
        ]:
            with self.subTest(key=key, value=value):
                old, target[key] = target[key], value
                self.assertFalse(skin.compile_skin({}, self.model, self.r).parts)
                target[key] = old
        self.assertTrue(skin.compile_skin({}, self.model, self.r).parts)

    def test_no_duplicate_or_unverified_owner(self):
        links = self.linked_fixture()
        self.assertTrue(links)
        both = {self.owner.key: [self.owner_unit, dict(self.owner_unit, id=44)]}
        links = skin.skin_links({self.owner.key: self.owner}, both, self.data)
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data, links=links))
        self.owner_nodes["local"][1, 9] += .01
        self.assertFalse(skin.skin_links({self.owner.key: self.owner}, both, self.data))

    def test_link_never_uses_wrong_parent_name_or_nonidentity_local(self):
        links = self.linked_fixture()
        self.owner.names[0] = 999
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data, links=links))
        self.owner.names[0] = 1
        self.nodes["local"][1, 9] = .001
        self.assertIsNone(skin.bake_skin(self.compiled, self.unit, self.data, links=links))

    def test_wrong_rig_rejected(self):
        self.rig.ibm[1, 3, 0] += .5
        with self.assertRaisesRegex(ValueError, "inverse bind"):
            skin._compile(self.model, self.r, self.rig)
        self.rig.doc["nodes"][2]["name"] = "foreign"
        with self.assertRaisesRegex(ValueError, "joint key"):
            skin._compile(self.model, self.r, self.rig)

    def test_geometry_joint_weight_or_raw_remap_mismatch(self):
        for index, at, value in [(0, (1, 1), 7), (3, (0, 0), 3), (4, (1, 0), .01),
                                 (5, (1, 0), .7), (6, (2, 0), 0)]:
            with self.subTest(index=index):
                rig = Model(self.r, True)
                rig.array(index)[at] = value
                self.assertFalse(skin._compile(self.model, self.r, rig).parts)
        self.r.main[304] = 0  # Remove the second bone from the permitted remap list.
        self.assertFalse(skin._compile(self.model, self.r, self.rig).parts)

    def test_bad_weights_in_both_sources_do_not_bake(self):
        for weights in [[.1, .1, 0, 0], [0, 0, 0, 0], [-.1, 1.1, 0, 0], [1, np.nan, 0, 0]]:
            with self.subTest(weights=weights):
                for m in (self.model, self.rig):
                    m.array(4)[0] = weights
                self.assertFalse(skin._compile(self.model, self.r, self.rig).parts)

    @patch("skinned_parts._run")
    def test_extract_exact_unit_or_keep_original(self, run):
        def extract(game, fd, out, *options):
            self.assertEqual(options[:4], ("unit", HASH, "--model-format", "glb"))
            self.assertNotIn("--model-no-bones", options)
            (out/"test.unit.glb").touch()
        run.side_effect = extract
        cfg = dict(game="game", filediver="fd")
        with patch("skinned_parts.Model", return_value=self.rig):
            compiled = skin.compile_skin(cfg, self.model, self.r)
        self.assertEqual(set(compiled.parts), {NAME})
        run.side_effect = OSError("missing")
        self.assertFalse(skin.compile_skin(cfg, self.model, self.r).parts)
