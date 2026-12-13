from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from numpy import float32 as F
from PIL import Image

from city_road_import import _corner, bake_road_mesh
from check_capture import compare_units
from generation_city_models import (_Obstacles, _Placement, _TINY_POLE, _crossing, _curb_points, _curbs,
                                    _furniture, _longitudinal, _prefab, _walks, city_models, road_placements)
from generation_config import DLRecord
from generation_routes import _Stream
from generation_voronoi import Diagram, Edge


class RoadAuditTests(unittest.TestCase):
    def test_prepared_roads_check_inventory_files_pose_and_source_digest(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = "SM_unit_0000000000000001"
            pose = np.eye(4, dtype="<f4")
            entries = [dict(id=i, city_model="lane_mark", hash="0x"+key[8:],
                            pose=pose.ravel().tolist(), meshes=1) for i in (3, 7)]
            data = json.dumps(dict(source="independent_generation", units=entries)).encode()
            (folder/"scene.json").write_bytes(data)
            (folder/"independent.json").write_text(json.dumps(
                dict(sha256={"scene.json": hashlib.sha256(data).hexdigest()})))
            asset = dict(key=key, instances=key+".transforms", road_source_units=[3, 7], road_sha256={})
            for field, suffix in (("geometry", ".mesh"), ("attributes", ".attributes")):
                asset[field] = key+suffix
                (folder/asset[field]).write_bytes(field.encode())
                asset["road_sha256"][field] = hashlib.sha256(field.encode()).hexdigest()
            pose.tofile(folder/asset["instances"])

            def check():
                issues = []
                result = compare_units(folder, folder, dict(assets=[asset]), issues)
                return result["baked_road_sources"], result["placements"], bool(issues)

            self.assertEqual(check(), (2, 1, False))
            asset["road_source_units"].reverse()
            self.assertTrue(check()[-1])
            asset["road_source_units"].reverse()
            (folder/"scene.json").write_bytes(data+b" ")
            self.assertTrue(check()[-1])
            (folder/"scene.json").write_bytes(data)
            (pose*2).tofile(folder/asset["instances"])
            self.assertTrue(check()[-1])
            pose.tofile(folder/asset["instances"])
            (folder/asset["geometry"]).write_bytes(b"other")
            self.assertTrue(check()[-1])


def zone():
    data = bytearray(0x2a8)
    data[0x170] = 2
    for off in (0x218, 0x220, 0x238, 0x240, 0x248, 0x250, 0x270, 0x288):
        struct.pack_into("<Q", data, off, off)
    for off, value in ((0x228, 2), (0x22c, .25), (0x258, 30), (0x260, 20), (0x264, 3), (0x268, 3.5),
                       (0x278, 30), (0x27c, 5), (0x280, 30), (0x290, 4), (0x294, .3), (0x298, .2),
                       (0x29c, 40), (0x2a0, 5)):
        struct.pack_into("<f", data, off, value)
    return DLRecord(data, 0, 0, len(data))


def square(border):
    xy = [(0, 0), (100, 0), (100, 100), (0, 100)]
    edges = [Edge((i, j), (0, -1 if border else 1), (xy[i], xy[j]))
             for i, j in ((0, 1), (1, 2), (2, 3), (3, 0))]
    return Diagram([], xy, edges, [], [])


class CityRoadTests(unittest.TestCase):
    def test_curb_walks(self):
        routes = square(False)
        widths, z = [F(12)]*4, np.zeros(4, F)
        outer, inner = _walks(routes, widths)
        points = lambda path: [p.tolist() for p, _, _ in _curb_points(path, np.array(routes.vertices, F), z)]
        self.assertEqual(points(outer), [[106, -6], [106, 106], [-6, 106], [-6, -6]])
        self.assertEqual(points(inner), [[6, 94], [94, 94], [94, 6], [6, 6]])
        curbs = list(_curbs(routes, widths, SimpleNamespace(junctions=z), lambda _: zone(), F(50)))
        self.assertEqual(Counter(p.role for p in curbs), dict(curb=8, curb_corner=8))
        np.testing.assert_array_equal(curbs[0].pose[3], [56, 0, .25, 1])
        np.testing.assert_array_equal(curbs[1].corners, [[54, 57], [54, 55], [57, 54], [55, 54]])
        self.assertEqual(list(_curbs(square(True), widths, SimpleNamespace(junctions=z), lambda _: zone(), 0)), [])

    def test_curb_slope(self):
        p = _longitudinal("curb", 1, np.array((0, 0), F), np.array((10, 0), F),
                          F(2), F(4), F(2), F(2), F(.25))
        np.testing.assert_allclose(p.pose[0], [-5, 0, -1, 0])
        np.testing.assert_allclose(p.pose[1], [0, -1, 0, 0])
        np.testing.assert_allclose(p.pose[3], [3, -2, 3.25, 1])
        self.assertGreater(np.linalg.det(p.pose), 0)
        self.assertAlmostEqual(float(p.pose[2]@p.pose[0]), 0, places=6)

    def furniture(self, length, hit=lambda p, r: False, radius=100):
        rng = _Stream(42, "flatten_city_roads")
        ps = list(_furniture(np.zeros(2, F), np.array([length, 0], F), F(1), F(11),
                             np.array([0, -1], F), F(12), zone(), F(0), F(radius),
                             SimpleNamespace(hit=hit), rng))
        return ps, rng

    def test_furniture(self):
        ps, rng = self.furniture(100)
        self.assertEqual((rng.draws, rng.state), (1, 3497568773117508147))
        self.assertEqual(Counter(p.role for p in ps),
                         dict(street_light=3, crossing=1, lane_mark=2, traffic_light=2, stop_line=2, center_line=1))
        np.testing.assert_allclose([p.pose[3, :3] for p in ps[:3]], [[20, 5.5, 3], [50, -5.5, 6], [80, 5.5, 9]])
        np.testing.assert_allclose([p.pose[3, :3] for p in ps if p.role == "traffic_light"],
                                   [[3, 6, 1.3], [97, -6, 10.709]], atol=1e-6)
        np.testing.assert_allclose(ps[-1].pose[0, :3], [-47, 0, -4.7045], atol=1e-6)
        np.testing.assert_allclose(ps[-1].pose[3, :3], [50, 0, 6.0345], atol=1e-6)

    def test_obstructed_and_short_roads(self):
        ps, rng = self.furniture(100, lambda xy, r: True)
        self.assertEqual([p.role for p in ps], ["crossing", "lane_mark", "lane_mark", "center_line"])
        self.assertEqual(rng.draws, 1)
        ps, rng = self.furniture(10)
        self.assertEqual([p.role for p in ps], ["center_line"])
        self.assertEqual(rng.draws, 0)
        ps, _ = self.furniture(100, radius=1)
        self.assertEqual([p.role for p in ps].count("street_light"), 1)

    def test_overlap(self):
        pose = dict(stamp_id="01", x=10, y=11, yaw=0)
        row = dict(location_stamps=[], city_lots=[pose])
        with patch("generation_city_models._Shape") as shape:
            shape.return_value.body.return_value = SimpleNamespace(
                box=(8, 9, 12, 13), circles=[(F(10), F(11), F(2))], boxes=[])
            bodies = _Obstacles(SimpleNamespace(stamps={1: None}), row)
        self.assertTrue(bodies.hit(np.array([12.4, 11], F), F(1)))
        # At 2.6 m two full circles overlap, but the half-radius broad phase rejects it.
        self.assertFalse(bodies.hit(np.array([12.6, 11], F), F(1)))
        self.assertFalse(bodies.hit(np.array([12.4, 13.4], F), F(1)))

    def test_crossing_moves_away_from_pole(self):
        def cross(t):
            rng = SimpleNamespace(fraction=lambda: F(t))
            return float(_crossing(rng, F(100), F(0), F(4), 3, F(30), F(20)))*100
        self.assertAlmostEqual(cross(.19), 18, places=5)
        self.assertAlmostEqual(cross(.21), 22, places=5)
        self.assertAlmostEqual(cross(.40), 40, places=5)

    def test_prefabs(self):
        self.assertTrue(_prefab(_Placement("street_light", _TINY_POLE, None)))
        self.assertFalse(_prefab(_Placement("street_light", 1, None)))
        self.assertTrue(_prefab(_Placement("traffic_light", 1, None)))
        self.assertFalse(_prefab(_Placement("curb", 1, None)))

    def test_factory_without_road_models(self):
        data = bytearray(0x680)
        struct.pack_into("<Q", data, 0, 0x035dca4e7ccd7b95)
        struct.pack_into("<I", data, 0x678, 2)
        config = SimpleNamespace(region=lambda _: DLRecord(data, 0, 0, len(data)))
        self.assertEqual(road_placements(config, {}, {}, None, None), ([], dict(enabled=False, counts={})))

    def test_model_conversion_and_resource_override(self):
        poses = [_Placement("curb_corner", 1, np.eye(4, dtype=F), np.eye(4, 2, dtype=F)),
                 _Placement("center_line", 2, np.eye(4, dtype=F))]
        config = SimpleNamespace(resource_overrides=lambda _: dict(unit={1: 3}, prefab={}))
        with patch("generation_city_models.road_placements", return_value=(poses, {})), \
                patch("generation_city_models._models", return_value={3: (4, 6)}):
            units, report = city_models(config, {}, dict(seed=4), None, None, None, None, first_id=92)
        self.assertEqual([u["id"] for u in units], [92, 93])
        self.assertEqual((units[0]["hash"], units[0]["nodes"], units[0]["meshes"]), ("0x0000000000000003", 4, 6))
        self.assertEqual(units[0]["curb_corners"], poses[0].corners.tolist())
        self.assertTrue(units[1]["missing_model"])
        self.assertEqual(report["missing_models"], ["0x0000000000000002"])


class RoadImportTests(unittest.TestCase):
    def test_hermite_edges(self):
        local = np.array([[-1, -1], [-1, 1], [1, -1], [1, 1], [0, 0]])
        controls = np.array([[1.5, 2], [2.5, 2], [0, .5], [0, -.5]])
        xy, axis, u = _corner(local, controls)
        np.testing.assert_allclose(xy[:4], controls)
        np.testing.assert_allclose(axis[:4], [[0, -1], [0, -1], [-1, 0], [-1, 0]])
        length = 1.25*np.sqrt(8)
        np.testing.assert_allclose(xy[-1], [1+length/8, 1-length/8])
        np.testing.assert_allclose(u, [1, 1, 1-length, 1-length, 1-length/2])

    def test_marking_mesh_and_mask(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            mesh = folder/"test.mesh"
            attrs = folder/"test.attributes"
            vertices = np.array([[-100, -100, 0, 0, 0, 1, 0, .1], [100, -100, 0, 0, 0, 1, 1, .1],
                                 [-100, 100, 0, 0, 0, 1, 0, .2]], "<f4")
            mesh.write_bytes(struct.pack("<II", 3, 1)+vertices.tobytes()+struct.pack("<4I", 0, 2, 1, 0))
            np.ones((3, 8), "<f4").tofile(attrs)
            item = dict(geometry=str(mesh), attributes=str(attrs), materials=[dict(name="stripe", key="M_old")],
                        uv_channels=1, key="SM_test")
            extra = dict(filediver_material_name="content/env_super_earth/cities/materials/cities_center_line",
                         tex_coord_tile_distance=[14], base_color_metal_map=1, normal_xy_ao_rough_map=2)
            images = {1: np.array([[[0, 0, 0, 0], [220, 220, 220, 255]]], "u1"),
                      2: np.array([[[123, 124, 80, 90], [110, 120, 200, 210]]], "u1")}
            model = SimpleNamespace(doc=dict(materials=[dict(name="collision"), dict(name="stripe", extras=extra)]),
                                    _read_image=images.__getitem__, texture=lambda i, path: f"map-{i}")
            units = [dict(id=i, city_model="lane_mark") for i in (10, 11)]
            transforms = np.tile(np.eye(4, dtype=F), (2, 1, 1))
            transforms[1, 3, 0] = 1400
            report = {}
            result = bake_road_mesh(item, units, transforms, model, folder, report)
            np.testing.assert_array_equal(result, np.eye(4)[None])
            self.assertEqual(item["road_source_units"], [10, 11])
            data = mesh.read_bytes()
            self.assertEqual(item["road_sha256"], dict(geometry=hashlib.sha256(data).hexdigest(),
                                                       attributes=hashlib.sha256(attrs.read_bytes()).hexdigest()))
            self.assertEqual(struct.unpack_from("<II", data), (6, 2))
            self.assertEqual(struct.unpack_from("<4I", data, len(data)-16), (3, 5, 4, 0))
            v = np.frombuffer(data, "<f4", 6*8, 8).reshape(-1, 8)
            np.testing.assert_allclose(v[3:, 0], vertices[:, 0]+1400)
            np.testing.assert_allclose(v[:3, 6], [1/14, -1/14, 1/14])
            np.testing.assert_allclose(v[3:, 6], v[:3, 6]-1)
            np.testing.assert_allclose(v[:, 7], np.tile(vertices[:, 7], 2))
            self.assertEqual(attrs.stat().st_size, 6*8*4)
            mat, = item["materials"]
            self.assertEqual((mat["masked"], mat["albedo"], mat["cutoff"]), (True, "map-1", .5))
            self.assertNotEqual(mat["key"], "M_old")
            with Image.open(mat["orm"]) as image:
                np.testing.assert_array_equal(image, [[[80, 90, 0], [200, 210, 0]]])

    def test_unrelated_and_shared_assets(self):
        transforms = np.eye(4)[None]
        log = {}
        item = dict(key="unchanged")
        for entries in ([{}], [dict(city_model="street_light")]):
            self.assertIs(bake_road_mesh(item, entries, transforms, None, None, log), transforms)
        self.assertFalse(log)
        entries = [{}, dict(city_model="curb_corner")]
        self.assertIs(bake_road_mesh(item, entries, transforms, None, None, log), transforms)
        self.assertIn("unchanged", log["city_road_meshes"]["skipped"])


if __name__ == "__main__":
    unittest.main()
