import struct
from types import SimpleNamespace
from unittest.mock import patch
import unittest

import numpy as np

from generation_entities import (Layer, layers, level_units, vista_units, cull_units, _Choices,
                                 _Instance, _attach, _damage_states, _expand, _model_half_extents,
                                 _models, _place)
from stingray_hash import id_string64


KEY = "0x0000000000000055"


def sample():
    raw = bytearray(0x210)
    struct.pack_into("<II", raw, 0, 0x014a1a7f, 1)
    struct.pack_into("<Q", raw, 0xf0, 0x55)
    for pos, value in ((0x84, 0x160), (0xb8, 0x170), (0xcc, 0x204)):
        struct.pack_into("<I", raw, pos, value)
    struct.pack_into("<Q8xQ8x10f", raw, 0x100, 0x5a, 0xff,
                     5., 7., 2., 0., 0., 0., 1., 1., -2., 1.)
    struct.pack_into("<4I", raw, 0x160, 1, 7, 0, 1)
    struct.pack_into("<6I", raw, 0x170, 1, 7, 1, 0, 0, id_string64("cyborg") >> 32)
    return raw


def choices(groups, entries, random=True):
    raw = bytearray(72+12*len(entries)+60*len(groups))
    struct.pack_into("<IIQ", raw, 0, 0x401b, int(random), 0x55)
    pos = 64+12*len(entries)
    struct.pack_into("<II", raw, 0x24, 56, pos)
    struct.pack_into("<II", raw, 56, len(entries), 8)
    struct.pack_into("<II", raw, pos, len(groups), 8)
    for i, row in enumerate(entries):
        struct.pack_into("<fII", raw, 64+12*i, *row)
    for i, row in enumerate(groups):
        struct.pack_into("<14If", raw, pos+8+60*i, *row)
    return raw


class TestEntities(unittest.TestCase):
    def test_initial_damage_parallel_arrays(self):
        raw = sample()
        self.assertEqual(_damage_states(raw), {})
        struct.pack_into("<I", raw, 4, 7)
        struct.pack_into("<II", raw, 0xc4, 0x210, 0x224)
        raw.extend(struct.pack("<5I", 2, 6, 0, 1, 3))
        self.assertEqual(_damage_states(raw), {6: 1, 0: 3})
        for off, value in ((0xc4, 0), (0xc8, 0x220), (0xc8, 0x228), (0x210, 1),
                           (0x214, 7), (0x218, 6), (0x21c, 4)):
            corrupt = raw.copy()
            struct.pack_into("<I", corrupt, off, value)
            with self.assertRaises(ValueError):
                _damage_states(corrupt)

    def test_bounds_and_parallel_ranges(self):
        raw = sample()
        item, = layers(KEY, raw)
        self.assertEqual((item.name, item.first, item.last), (7, 0, 1))
        self.assertFalse(item.active({"race": 2}, 0))
        self.assertTrue(item.active({"race": 3}, 0))
        for off, value in ((0xf0, 0), (0xcc, 0x203), (0x16c, 2), (0x178, 0), (0x17c, 1)):
            corrupt = raw.copy()
            struct.pack_into("<I", corrupt, off, value)
            with self.assertRaises(ValueError):
                list(layers(KEY, corrupt))

    def test_exploration_gate_and_difficulty(self):
        gate = Layer(1, 0, 2, 0, (0x58af4304, 123, 0xfd613d41, 0x7dfc81fc))
        self.assertTrue(gate.active({"difficulty": 4}, 123))
        self.assertTrue(gate.active({"difficulty": 6}, 123))
        self.assertFalse(gate.active({"difficulty": 7}, 123))
        self.assertFalse(gate.active({"difficulty": 5}, 12))

    @patch("generation_entities._models", return_value={0xff: (3, 1)})
    @patch("generation_entities._levels", return_value={KEY: sample()})
    def test_level_index_and_mirrored_transform(self, levels, models):
        pose = np.eye(4)
        pose[3, :2] = [100, 30]
        record, = level_units([dict(hash=KEY, pose=pose.ravel().tolist())], {}, first_id=501)
        self.assertEqual((record["id"], record["level"], record["meshes"]), (501, 1, 1))
        self.assertEqual(int(record["unit_id"], 16), 0x0f)
        self.assertEqual(record["pose"][12:], [105., 37., 2., 1.])
        self.assertEqual(record["pose"][5], -2)

    def test_r32_point_sample_and_tilt(self):
        image = np.zeros((4096, 4096), np.float32)
        image[2047, 2048] = 5
        image[2048, 2047] = 1
        image[2046, 2048] = .5
        poses = np.repeat(np.eye(4)[None], 2, axis=0)
        poses[:, 3, :3] = [.3, .2, 2.]
        _place(poses, np.array([True, False]), np.array([[0., 0., 1.]]*2), image)
        np.testing.assert_allclose(poses[:, 3, 2], 7)
        np.testing.assert_allclose(poses[0, 2, :3], np.array([1, 0, 1])/np.sqrt(2), atol=1e-7)
        np.testing.assert_allclose(poses[1, :3, :3], np.eye(3))
        with self.assertRaises(ValueError):
            _place(poses, None, None, image[:1024])

    def test_random_group_and_empty_draw(self):
        stream = _Choices(0)
        empty = choices([[0]*15], [])
        self.assertEqual(list(stream.select(empty)), [])
        weights = [(1., 0, 0), (1., 1, 0), (1., 2, 0)]
        group = choices([[0]*13+[3, 3.]], weights)
        # MMIX(0) starts with 0.0782 then 0.1017, followed by 0.6053.
        self.assertEqual(list(stream.select(group)), [(0, 0)])
        self.assertEqual(list(stream.select(group)), [(0, 1)])
        self.assertEqual(stream.draws, 3)
        with self.assertRaises(ValueError):
            list(stream.select(choices([[0]*13+[1, 1.]], [(1., 0, 4)])))

    def test_fixed_parent_and_random_child(self):
        outer = [5, 2, 0, 0, 2, 1, 4, 1, 0, 0, 1, 1, 0, 0, 0.]
        group = choices([outer, [0]*13+[1, 1.]], [(1., 7, 0)], random=False)
        stream = _Choices(93)
        self.assertEqual(list(stream.select(group)), [(0, 5), (0, 6), (2, 4), (3, 2), (0, 7)])
        self.assertEqual(stream.draws, 1)

    def test_vista_root_transform(self):
        prefab = choices([[0]*13+[1, 1.]], [(1., 0, 0)])
        offset = len(prefab)
        prefab.extend(bytes(120))
        struct.pack_into("<I", prefab, 0x10, offset)
        struct.pack_into("<IIQQ", prefab, offset, 1, 8, 0x19, 0x72)
        struct.pack_into("<10f", prefab, offset+40, 2, 4, 6, 0, 0, 0, 1, 1, 1, 1)
        raw = sample()[:0x154] + prefab
        struct.pack_into("<III", raw, 0x6c, 0, 0x100, 1)
        struct.pack_into("<III", raw, 0x7c, 0x148, 0x14c, len(raw))
        struct.pack_into("<III", raw, 0x148, 0x100, 0x154, len(prefab))
        struct.pack_into("<10f", raw, 0x108, 0, 0, -100, 0, 0, 0, 1, 1, 1, 1)
        unit, = vista_units(raw, 123)
        self.assertEqual(unit["pose"][12:], [2., 4., -94., 1.])
        self.assertEqual(int(unit["hash"], 16), 0x72)
        self.assertEqual((unit["root_index"], unit["source_index"]), (0, 0))

    def test_prefab_culling_position_can_reference_an_inactive_unit(self):
        prefab = choices([[0]*13+[1, 1.]], [(1., 0, 0)])
        table = len(prefab)
        prefab.extend(bytes(12+224))
        struct.pack_into("<I", prefab, 0x10, table)
        struct.pack_into("<III", prefab, table, 2, 12, 124)
        first = table+12
        struct.pack_into("<QQ", prefab, first, 0x19, 0x72)
        struct.pack_into("<10f", prefab, first+32, 100, 0, 0, 0, 0, 0, 1, 1, 1, 1)
        struct.pack_into("<I", prefab, first+88, 1)
        struct.pack_into("<3f", prefab, first+112+32, 690, 0, 0)
        parent = np.eye(4)
        parent[3, :2] = [10, 20]
        root = np.eye(4)
        root[3, :2] = [50, 48]
        units = []
        def expand():
            _expand(_Choices(1), prefab, SimpleNamespace(key=KEY, base=72, namespace=0x45), {}, parent,
                    (root, (0., 0., 1.)), units, [])
        expand()
        item, = units
        self.assertEqual(item.prefab_source, (KEY, 72, 0x45, 1))
        self.assertEqual(item.source, 0x19 ^ 0x45)
        self.assertEqual((item.resource, item.index, item.cull_xy), (0x72, 0, (750., 68.)))
        np.testing.assert_array_equal(_attach(units, None)[0, 3], [160, 68, 0, 1])
        struct.pack_into("<I", prefab, first+88, 2)
        with self.assertRaises(ValueError):
            expand()

    def test_height_only_prefab_does_not_resample_or_tilt_children(self):
        height = np.zeros((4096, 4096), np.float32)
        height[2047, 2048] = 8
        height[2048, 2047] = 6
        root = np.eye(4, dtype=np.float32)
        root[3, 2] = -3
        local = np.eye(4, dtype=np.float32)
        local[3, 0] = 10
        child = _Instance(1, local, 1, (0., 0., 1.), (root, None))
        pose, = _attach([child], height)
        np.testing.assert_array_equal(pose[3], [10, 0, 5, 1])
        np.testing.assert_array_equal(pose[:3], local[:3])

    def test_nested_ref_applies_root_before_child(self):
        # Cancelling offsets illustrate loss of precision in (leaf @ link) @ root.
        root = np.eye(4, dtype=np.float32)
        root[3, 0] = 512
        link = np.eye(4, dtype=np.float32)
        link[3, 0] = -512
        leaf = np.eye(4, dtype=np.float32)
        leaf[3, 0] = 1e-6
        child = _Instance(1, leaf, 0, (0., 0., 1.), (root, None), ancestors=(link,))
        np.testing.assert_array_equal(_attach([child], None)[0], leaf)

    def test_whole_prefab_rotates_around_root(self):
        image = np.zeros((4096, 4096), np.float32)
        # Exactly Y=0 maps to row 2047 after integer conversion and flip.
        image[2047, 2048] = 2
        image[2048, 2047] = 1
        image[2046, 2048] = .5
        pose = np.eye(4)
        pose[3, 0] = 3.
        pivot = (np.eye(4), (0., 0., 1.))
        child = _Instance(1, pose, 0, (0., 0., 1.), pivot)
        result, = _attach([child], image)
        np.testing.assert_allclose(result[3, :3], [3/np.sqrt(2), 0., 2-3/np.sqrt(2)], atol=4e-7)
        np.testing.assert_array_equal(result[:, 3], [0., 0., 0., 1.])

    def test_nonvertical_authored_normal(self):
        image = np.zeros((4096, 4096), np.float32)
        image[2048, 2047] = 1
        image[2046, 2048] = .5
        pose = np.diag([2., 2., 2., 1.]).astype(np.float32)[None]
        old = np.array([[0., .6, .8]], np.float32)
        _place(pose, np.array([True]), old, image)
        expected = np.array([1/np.sqrt(2), .6, .8/np.sqrt(2)])
        np.testing.assert_allclose(old[0] @ (pose[0, :3, :3]/2),
                                   expected / np.linalg.norm(expected), atol=3e-7)

    def test_pivot_translation_before_child_transform(self):
        parent = np.eye(4, dtype=np.float32)
        parent[3, :3] = [51, -42, 2]
        local = np.eye(4, dtype=np.float32)
        local[3, :3] = [2, 3, 4]
        child = _Instance(1, local, 0, (0., 0., 1.), (parent, (0., 0., 1.)))
        result, = _attach([child], None)
        np.testing.assert_array_equal(result[3], [53, -39, 6, 1])

    def test_mesh_extent_uses_bind_transform(self):
        raw = bytearray(560)
        struct.pack_into("<I", raw, 0x2c, 10800438)
        for pos, value in ((0x34, 128), (0x64, 320), (128, 1)):
            struct.pack_into("<I", raw, pos, value)
        struct.pack_into("<16f", raw, 128+16+64, *np.diag([-2., 1., 3., 1.]).ravel())
        struct.pack_into("<III", raw, 320, 1, 12, 0)
        struct.pack_into("<6f", raw, 340, -1, -3, -5, 1, 3, 5)
        np.testing.assert_array_equal(_model_half_extents(raw), [2., 3., 15.])
        struct.pack_into("<I", raw, 320+12+44, 1)
        with self.assertRaises(ValueError):
            _model_half_extents(raw)

    @patch("generation_entities._extract")
    def test_non_renderable_category_keeps_nodes(self, extract):
        raw = bytearray(560)
        struct.pack_into("<I", raw, 0x2c, 10800438)
        for pos, value in ((0x34, 128), (0x64, 320), (128, 1), (320, 1)):
            struct.pack_into("<I", raw, pos, value)
        hidden = raw.copy()
        struct.pack_into("<Q", hidden, 0x10, 0xfce38c71ca9c2166)
        extract.return_value = {1: {".main": hidden}, 2: {".main": raw}}
        self.assertEqual(_models({1, 2}, {}), {1: (1, 0), 2: (1, 1)})

    @patch("generation_entities.bounds", return_value=(-10, -10, 10, 10))
    @patch("generation_entities._model_half_extents", side_effect=lambda data: data)
    @patch("generation_entities._extract", return_value={
        1: {".main": [1., 1., 1.]}, 2: {".main": [30., 30., 30.]}})
    def test_distance_fade_and_size(self, extract, extent, bounds):
        table = SimpleNamespace(f32={8: .60, 12: .75, 84: .5}.__getitem__)
        config = SimpleNamespace(stamps={1: None}, records=lambda _: [table], region=lambda _: table)
        def item(level, key, x):
            return dict(level=level, hash=hex(key), pose=[0.]*12+[x, 0., 0., 1.])
        rows = [item(1, 1, 900.), item(2, 1, 200.), item(2, 1, 950.)]
        prefabs = [dict(item(0, 2, 900.), stamp_index=1), item(0, 1, 1000.),
                   dict(item(0, 1, 200.), stamp_index=1, cull_xy=(950., 0.)),
                   dict(item(0, 1, 900.), stamp_index=1, cull_xy=(100., 0.))]
        params = dict(region_name="region_sandy_mountain_islands", world=2048, margin=100,
                      mission_fraction=.38)
        row = dict(seed=15, parameters=params, location_stamps=[{}])
        direct, nested = cull_units(config, {}, row, [rows[0], rows[2], {}], {}, rows, prefabs)
        self.assertEqual(direct, rows[:2])
        self.assertEqual(nested, prefabs[:2]+[dict(item(0, 1, 900.), stamp_index=1)])
        self.assertIn("cull_xy", prefabs[-1])
