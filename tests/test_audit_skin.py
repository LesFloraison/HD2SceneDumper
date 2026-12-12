"""Check final skinned world coordinates with a hand-posed binary fixture."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import cape_skin
from audit_skin import compare_skins
from mod.read_nodes import MESH, NODE


HASH = "0x123456789abcdef0"
KEY = "SM_unit_" + HASH[2:]
NAME = "0x00000004"
ROOT = np.array([[0, 1, 0, 0], [-1, 0, 0, 0], [0, 0, 1, 0], [22, -3, 7, 1]], "<f4")
POINTS = np.array([[4, 5, 6], [0, 1, 2], [1, 2, 3], [2, 0, 1]], "<f4")
IDS = np.tile(np.array([1, 2, 0, 0], "<u2"), (4, 1))
WEIGHTS = np.array([[.5, .5, 0, 0], [1, 0, 0, 0], [.25, .75, 0, 0], [0, 1, 0, 0]], "<f4")


def glb(path):
    arrays = [POINTS, IDS, WEIGHTS, np.array([1, 2, 3, 0, 0, 0], "<u2")]
    views, accessors, payload = [], [], bytearray()
    for i, a in enumerate(arrays):
        views.append(dict(buffer=0, byteOffset=len(payload), byteLength=a.nbytes))
        accessors.append(dict(bufferView=i, count=len(a), componentType=5126 if a.dtype.kind == "f" else 5123,
                              type=["VEC3", "VEC4", "VEC4", "SCALAR"][i]))
        payload.extend(a.tobytes())
    weighted = dict(attributes=dict(POSITION=0, JOINTS_0=1, WEIGHTS_0=2), indices=3,
                    extras=dict(slot="0xffcdb65b"))
    doc = dict(asset=dict(version="2.0"), scenes=[dict(nodes=[0])],
               nodes=[dict(extras=dict(hash=HASH+".unit"), children=[1, 2]),
                      dict(name="static", mesh=0), dict(name=NAME, mesh=1)],
               meshes=[dict(primitives=[dict(attributes=dict(POSITION=0), indices=3)]),
                       dict(primitives=[weighted, weighted])],
               buffers=[dict(byteLength=len(payload))], bufferViews=views, accessors=accessors)
    body = json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    header = struct.pack("<4sIII4s", b"glTF", 2, 28+len(body)+len(payload), len(body), b"JSON")
    path.write_bytes(header + body + struct.pack("<I4s", len(payload), b"BIN\0") + payload)


class AuditSkinTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = self.root / "version" / (HASH+".unit.glb")
        self.model.parent.mkdir()
        glb(self.model)
        cache = patch("audit_skin.MODEL_CACHE", self.root)
        cache.start()
        self.addCleanup(cache.stop)

        bind = np.tile(np.eye(4), (2, 1, 1))
        bind[0, 3, :3] = [2, -4, 1]
        bind[1, :3, :3] = ROOT[:3, :3]
        delta = np.tile(np.eye(4), (2, 1, 1))
        delta[0, 3, :3], delta[1, 3, :3] = [1, .5, 0], [0, 0, -2]
        self.nodes = np.zeros(4, NODE)
        self.nodes["unit"], self.nodes["index"], self.nodes["flags"] = 42, range(4), 5
        self.nodes["parent"], self.nodes["world"] = [-1, 0, 0, 0], ROOT
        self.nodes["world"][1:3] = bind @ delta @ ROOT
        self.nodes.tofile(self.root/"nodes.bin")
        self.meshes = np.array([(42, 0, 3, 7, 4, 0)], MESH)
        self.meshes.tofile(self.root/"meshes.bin")
        unit = dict(id=42, hash=HASH, meshes=1, nodes=4, pose=ROOT.ravel().tolist())
        scene = dict(build="25480438", units=[unit], nodes_file="nodes.json")
        info = dict(version=1, build=scene["build"], source="scene.json.units", skipped_units=0,
                    nodes=dict(file="nodes.bin", format="<IIiI16f15f", stride=NODE.itemsize,
                               fields=list(NODE.names), flags=dict(world=1, local=2, parent=4),
                               count=4, world_valid=4, local_valid=0, parent_valid=4),
                    meshes=dict(file="meshes.bin", format="<IIiIII", stride=MESH.itemsize,
                                fields=list(MESH.names), flags=dict(node_valid=1, name_read=2, mask_read=4),
                                count=1, node_valid=1, mask_read=1),
                    camera_getter_available=False, validated_camera_count=0, camera_units=[])
        (self.root/"scene.json").write_text(json.dumps(scene))
        (self.root/"nodes.json").write_text(json.dumps(info))

        # The degenerate face references point 0. It is included in both weight
        # digests but absent in the compacted mesh, which starts with a static part.
        digest = hashlib.sha256((IDS.tobytes() + WEIGHTS.astype("<f8").tobytes()) * 2)
        proof = dict(name_key=4, node=3, joints=[1, 2], joint_keys=[81, 82], bind=bind.tolist(),
                     vertices=8, weights_sha256=digest.hexdigest())
        skin = dict(unit_id=42, resource=HASH, method="linear_blend_root_local", parts={NAME: proof})
        parts = ["static", NAME, NAME]
        evidence = dict(unit_ids=[42], assets=[KEY], parts=parts, bindings={}, skin=skin)
        self.job = dict(unit_components={KEY: evidence}, assets=[
            dict(key=KEY, parts=list(parts), geometry="part.mesh", instances="part.transforms")])
        reflection = np.diag([1, -1, 1, 1]).astype("<f4")
        self.pose = reflection @ ROOT @ reflection
        self.pose[3, :3] *= 100
        self.pose.tofile(self.root/"part.transforms")
        moved = POINTS[1:] + [[1, .5, 0], [.25, .125, -1.5], [0, 0, -2]]
        self.vertices = np.zeros((9, 8), "<f4")
        self.vertices[:, :3] = np.concatenate((POINTS[1:], moved, moved)) * [100, -100, 100]
        self.faces = np.array([[0, 2, 1, 0], [3, 4, 5, 1], [6, 8, 7, 2]], "<u4")
        self.write_mesh()

    def write_mesh(self):
        (self.root/"part.mesh").write_bytes(struct.pack("<II", 9, 3) + self.vertices.tobytes() + self.faces.tobytes())

    def audit(self, job=None, valid=False):
        issues = []
        result = compare_skins(self.root, self.root, self.job if job is None else job, issues)
        self.assertEqual(bool(issues), not valid, result)
        self.assertEqual(bool(result["errors"]), not valid, result)
        self.assertEqual(result["checked"], int(valid))
        return result

    def test_multimaterial_compacted_world_positions(self):
        result = self.audit(valid=True)
        self.assertEqual((result["units"], result["parts"], result["vertices"]), (1, 1, 6))
        self.assertEqual(result["max_position_error_mm"], 0.)
        self.assertEqual(result["over_tolerance"], 0)

    def test_moved_vertex_and_instance(self):
        self.vertices[7, 0] += .5
        self.write_mesh()
        result = self.audit()
        self.assertEqual(result["over_tolerance"], 1)
        self.assertEqual(result["max_position_error_mm"], 5.)
        self.assertAlmostEqual(result["rms_position_error_mm"], 5/np.sqrt(6))
        self.assertAlmostEqual(result["mean_position_error_mm"], 5/6)
        self.pose[3, 2] -= 2
        self.pose.tofile(self.root/"part.transforms")
        self.assertEqual(self.audit()["over_tolerance"], 6)

    def test_changed_topology_or_missing_placement(self):
        self.faces[2, 1] = 1
        self.write_mesh()
        self.assertIn("topology", self.audit()["errors"][KEY])
        (self.root/"part.transforms").unlink()
        self.audit()

    def test_invalid_evidence(self):
        for field, value in [("joints", [-1, 2]), ("joints", [2, 1]), ("joints", [1, 7]),
                             ("node", -1), ("name_key", 1), ("vertices", 6), ("weights_sha256", "bad"),
                             ("bind", np.zeros((2, 4, 4)).tolist())]:
            with self.subTest(field=field, value=value):
                job = deepcopy(self.job)
                job["unit_components"][KEY]["skin"]["parts"][NAME][field] = value
                self.audit(job)
        self.job["unit_components"][KEY]["skin"]["method"] = "unknown"
        self.audit()

    def test_part_inventory(self):
        for parts in (["static"], [NAME, NAME], [NAME, "static", NAME]):
            self.job["assets"][0]["parts"] = parts
            self.audit()
        self.job["assets"][0]["parts"] = ["static", NAME, NAME]
        self.job["unit_components"][KEY]["assets"].append(KEY)
        self.audit()

    def test_runtime_geometry_and_name(self):
        self.nodes["world"][1, 3, 2] += .125
        self.nodes.tofile(self.root/"nodes.bin")
        self.assertEqual(self.audit()["over_tolerance"], 4)
        self.meshes["name_key"] = 5
        self.meshes.tofile(self.root/"meshes.bin")
        self.assertIn("Runtime", self.audit()["errors"][KEY])

    def linked_fixture(self):
        owner = "0xabcdef0000000000"
        scene = json.loads((self.root/"scene.json").read_text())
        scene["units"].append(dict(id=43, hash=owner, meshes=0, nodes=4, pose=ROOT.ravel().tolist()))
        (self.root/"scene.json").write_text(json.dumps(scene))
        info = json.loads((self.root/"nodes.json").read_text())
        info["nodes"].update(count=8, world_valid=8, local_valid=2, parent_valid=6)
        (self.root/"nodes.json").write_text(json.dumps(info))
        other = self.nodes.copy()
        other["unit"] = 43
        self.nodes["flags"][1:3] = 3
        self.nodes["parent"][1:3] = -1
        self.nodes["local"][1:3] = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1]
        np.concatenate([self.nodes, other]).tofile(self.root/"nodes.bin")
        proof = self.job["unit_components"][KEY]["skin"]["parts"][NAME]
        proof["linked_skeleton"] = dict(unit_id=43, hash=owner, nodes=[1, 2], attached_nodes=[1, 2])
        return other, proof

    def test_linked_world_pose_requires_matching_owner(self):
        other, proof = self.linked_fixture()
        self.audit(valid=True)
        other["world"][1, 3, 0] += .125
        np.concatenate([self.nodes, other]).tofile(self.root/"nodes.bin")
        self.assertIn("linked skeleton", self.audit()["errors"][KEY])
        proof["linked_skeleton"]["nodes"] = [-1, 2]
        self.assertIn("mapping", self.audit()["errors"][KEY])

    def test_cape_bind_is_authenticated_and_applied_once(self):
        _, proof = self.linked_fixture()
        mesh = np.eye(4)
        mesh[3, 0] = .5
        proof["glb_mesh_bind"] = mesh.tolist()
        self.assertIn("unexpected mesh bind", self.audit()["errors"][KEY])
        digest = hashlib.sha256(np.array([1, 2, 3, 0, 0, 0], "<u2").tobytes())
        for key, array in [("JOINTS_0", IDS), ("POSITION", POINTS), ("WEIGHTS_0", WEIGHTS)]:
            digest.update(key.encode())
            digest.update(array.tobytes())
        binding = hashlib.sha256(np.array(proof["bind"]+[mesh.tolist()], "<f4").tobytes())
        with patch.multiple(cape_skin, RESOURCE=HASH, _PARTS={NAME: (3, digest.hexdigest())},
                            _BIND_SHA256=binding.hexdigest()):
            self.assertEqual(self.audit()["over_tolerance"], 6)
            self.vertices[3:, 0] -= 50
            self.write_mesh()
            self.audit(valid=True)
            proof["glb_mesh_bind"][3][0] = .51
            self.assertIn("Unverified cape bind", self.audit()["errors"][KEY])
            del proof["glb_mesh_bind"]
            self.assertIn("Missing", self.audit()["errors"][KEY])

    def test_cache_versions_and_bad_files(self):
        other = self.root / "other" / self.model.name
        other.parent.mkdir()
        other.write_bytes(self.model.read_bytes())
        self.audit(valid=True)
        other.write_bytes(b"not a GLB")
        self.assertIn("Ambiguous", self.audit()["errors"][KEY])
        self.model.unlink()
        self.audit()
        other.unlink()
        self.assertIn("Missing", self.audit()["errors"][KEY])

    def test_no_skin_needs_no_files(self):
        issues = []
        result = compare_skins(None, None, dict(unit_components={KEY: {}}), issues)
        self.assertEqual(result["units"], 0)
        self.assertFalse(issues)
