import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from generation_collision import (_cast, _convex_shapes, _rock_shapes, _tops, _world, rock_contacts,
                                  rock_heights)
from stingray_hash import id_string64


def chunk(name, data, leaf=False):
    return struct.pack(">I4s", len(data)+8 | (0x40000000 if leaf else 0), name)+data


def hull_tag(*, child=4, radius=.125, version=b"20190100", sphere=None):
    # Stand-in LOD -> compound -> two translated instances of the same cube.
    items = [(0, 0), (0, 1), (0x80, 1), (0x100, 2), (0x1e0, 1), (0x260, 6)]
    body = bytearray(0x2c0)
    body[0x1a] = 19
    struct.pack_into("<I", body, 0x48, 2)
    body[0x9a] = 11
    struct.pack_into("<I", body, 0xc0, 3)
    for i in range(2):
        m = np.eye(4, dtype="<f4")
        m[3] = (6*i, 0, 1, .5)
        struct.pack_into("<16f4fI", body, 0x100+0x70*i, *m.flat, 1, 1, 2, 1, child)
    struct.pack_into("<f", body, 0x200, radius)
    struct.pack_into("<I", body, 0x224, 5)
    planes = np.column_stack((np.vstack((np.eye(3), -np.eye(3))), -np.ones(6)))
    body[0x260:] = planes.astype("<f4").tobytes()
    if sphere is not None:
        body[0x1e0+0x1a] = 1
        struct.pack_into("<I", body, 0x1e0+0x30, 5)
        items[5] = (0x260, 1)
        struct.pack_into("<3f", body, 0x260, *sphere)
    index = b"".join(struct.pack("<III", i, p, n) for i, (p, n) in enumerate(items))
    return chunk(b"TAG0", chunk(b"SDKV", version, True)+chunk(b"DATA", body, True)
                 + chunk(b"INDX", chunk(b"ITEM", index, True)))


def physics(tag, actor="static", material="stone", layer="default"):
    def key(name):
        return id_string64(name) >> 32

    data = bytearray(0x160)+tag
    struct.pack_into("<I", data, 0x10, len(data))
    struct.pack_into("<4sI", data, 0x48, b"PR  ", 0x60)
    struct.pack_into("<4sII", data, 0x60, b"AR  ", 1, 0x10)
    struct.pack_into("<II", data, 0x74, key(actor), key("collision"))
    struct.pack_into("<II", data, 0xa8, 1, 0x40)
    struct.pack_into("<III", data, 0xb0, 7, key(material), key(layer))
    data[0xc0:0x100] = np.eye(4, dtype="<f4").tobytes()
    struct.pack_into("<II4sIII", data, 0x138, 0x20+len(tag), 0x90, b"SH  ", 0, 0x20, len(tag))
    return data


class CollisionTests(unittest.TestCase):
    def test_compound_sphere_uses_offset_radius_and_parent_scale(self):
        tag = hull_tag(radius=.5, sphere=(.25, -.5, 1.))
        (path, sphere), other = _rock_shapes(physics(tag))
        pose = np.eye(4)
        xy = np.array([[.25, -.5], [.55, -.5], [.75, -.5], [.76, -.5]])
        z = _tops(sphere, _world(path, pose), xy)
        np.testing.assert_allclose(z, [4., 3.8, 3., -np.inf])
        fraction, height = _cast(sphere, path, pose, [.25, -.5, 8], np.float32(1))
        self.assertAlmostEqual(fraction, .504, delta=1e-6)
        self.assertAlmostEqual(height, 4., delta=1e-4)
        self.assertIsNone(_cast(sphere, path, pose, [.25, -.5, 8], np.float32(.5)))
        self.assertIsNone(_cast(sphere, path, pose, [.76, -.5, 8], np.float32(1)))
        self.assertEqual(_tops(other[1], _world(other[0], pose), xy)[0], -np.inf)
        for bad in (hull_tag(radius=0, sphere=(0., 0., 0.)), hull_tag(sphere=(0., np.nan, 0.))):
            with self.assertRaisesRegex(ValueError, "sphere collision"):
                list(_rock_shapes(physics(bad)))

    def test_cast_against_lod_compound_with_scale_and_margin(self):
        a, b = _rock_shapes(physics(hull_tag()))
        xy = np.array([[0., 0.], [1.1, 1.1], [1.13, 0.], [6., 0.]])
        # The radius is added to local planes before scaling by two in Z.
        left, right = (_tops(planes, _world(path, np.eye(4)), xy) for path, planes in (a, b))
        np.testing.assert_array_equal(left, [3.25, 3.25, -np.inf, -np.inf])
        np.testing.assert_array_equal(right, [-np.inf, -np.inf, -np.inf, 3.25])

    def test_tilted_body_and_disjoint_intervals(self):
        path, planes = next(_rock_shapes(physics(hull_tag(radius=0))))
        c = np.sqrt(.5)
        rotate = np.array([[c, 0, c, 0], [0, 1, 0, 0], [-c, 0, c, 0], [0, 0, 0, 1]])
        xy = np.array([[-c, 0.], [2., 0.]])
        np.testing.assert_allclose(_tops(planes, _world(path, rotate), xy), [3*c, -np.inf])
        _, z = _cast(planes, path, rotate, [-c, 0., 5.], np.float32(1))
        self.assertAlmostEqual(z, 3*c, delta=.0001)

    def test_finite_segment_and_fraction_reuse_in_compound(self):
        first, last = _rock_shapes(physics(hull_tag()))
        # Both instances overlap the same vertical line. Visiting the lower
        # hull first changes rounding in the second hull's distance ratio.
        (_, (local, _)), _ = last
        local[3, :3] = [0, 0, 4]
        units = [dict(hash="stone", meshes=1, pose=np.eye(4).ravel())]
        xyz = [[0, 0, 10], [0, 0, 600], [0, 0, -600]]
        with patch("generation_collision._load", return_value={"stone": [first, last]}):
            z, limits = rock_heights({}, units, xyz, fractions=True)
            np.testing.assert_array_equal(z, [6.25-2.**-15, -np.inf, -np.inf])
            self.assertAlmostEqual(limits[0], .50375, delta=1.e-7)
            np.testing.assert_array_equal(limits[1:], [1., 1.])
            with self.assertRaises(ValueError):
                rock_heights({}, units, [[1, 2]], fractions=True)
            z = rock_contacts({}, units, xyz, [0., 7., 8.])
            np.testing.assert_array_equal(z, [6.25-2.**-15, 7., 8.])
        with patch("generation_collision._load", return_value={"stone": [last]}):
            self.assertEqual(rock_heights({}, units, xyz)[0], 6.25+2.**-15)

    def test_terrain_competition_and_independent_underground_hits(self):
        pose = np.eye(4)
        pose[3, 2] = 4
        other = np.eye(4)
        other[3, 0] = 100
        units = [dict(hash="rock", meshes=1, pose=pose.ravel()),
                 dict(hash="rock", meshes=1, pose=np.eye(4).ravel()),
                 dict(hash="far", meshes=1, pose=other.ravel())]
        shapes = list(_rock_shapes(physics(hull_tag())))
        xy = [[0., 0.], [6., 0.], [-2., 0.]]
        with patch("generation_collision._load", return_value={"rock": shapes}) as load:
            hits = rock_heights({}, units, xy)
            self.assertEqual(set(load.call_args.args[1]), {"rock"})
            self.assertEqual(hits.dtype, np.float32)
            np.testing.assert_array_equal(hits, [7.25, 7.25, -np.inf])
            np.testing.assert_array_equal(rock_contacts({}, units, xy, [4, 8, 2]), [7.25, 8, 2])

    def test_unrelated_materials_and_missing_resources(self):
        for option in ({"actor": "dynamic"}, {"material": "wood"}, {"layer": "auxiliary"}):
            self.assertEqual(list(_rock_shapes(physics(hull_tag(), **option))), [])
        np.testing.assert_array_equal(rock_heights({}, [], [[1, 2]]), [-np.inf])
        with self.assertRaises(ValueError):
            rock_heights({}, [], [[1, np.nan]])
        with self.assertRaises(ValueError):
            rock_contacts({}, [], [[1, 2]], [1, 2])

    def test_bind_to_collision_joint_after_compound_transform(self):
        key = "0x0000000000000123"
        data = physics(hull_tag())
        struct.pack_into("<QQ", data, 0, id_string64("physics"), int(key, 16))

        def extract(game, tool, folder, kind, names, *args):
            self.assertEqual((kind, names), ("physics", key))
            (folder/(key+".physics.main")).write_bytes(data)

        model = SimpleNamespace(names=np.array([0, id_string64("collision") >> 32]),
                                bind=np.stack([np.eye(4), np.eye(4)]))
        model.bind[1, 3, :3] = (5, 1, -2)
        cfg = {"game": "", "filediver": ""}
        units = [dict(hash=key, meshes=1, pose=np.eye(4).ravel())]
        with (patch("generation_collision._run", side_effect=extract),
              patch("generation_collision.prepare_bindings", return_value={key: model})):
            hits = rock_heights(cfg, units, [[5, 1], [11, 1], [0, 0]])
            np.testing.assert_array_equal(hits, [1.25, 1.25, -np.inf])
            model.names[1] = 0
            with self.assertRaisesRegex(ValueError, "collision joint"):
                rock_heights(cfg, units, [[5, 1]])

    def test_reject_malformed_physics_and_havok(self):
        data = physics(hull_tag())
        with self.assertRaises(ValueError):
            list(_rock_shapes(data[:-1]))
        for tag in (hull_tag()[:-1], hull_tag(child=2), hull_tag(child=99),
                    hull_tag(radius=-1), hull_tag(version=b"20200100")):
            with self.assertRaises(ValueError):
                list(_convex_shapes(tag, np.eye(4)))


if __name__ == "__main__":
    unittest.main()
