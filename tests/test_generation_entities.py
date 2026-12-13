import struct
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import numpy as np

from generation_entities import (Layer, layers, level_units, vista_units, cull_units, scene_layers, _Choices,
                                 _Instance, _attach, _damage_states, _expand, _external,
                                 _cull_candidates, _exploration_layers, _model_half_extents, _models, _place,
                                 _static_trees, _tree)
from generation_exploration import remaining_tags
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
    @patch("generation_entities._levels", return_value={})
    def test_missing_replacement_prefab_identifies_target(self, load):
        with self.assertRaisesRegex(ValueError, "0x0000000000000006"):
            _external([[(0, None, KEY)]], {}, {0x55: 6})

    def test_location_tags_cannot_spill_into_road_stamps(self):
        row = dict(locations=[dict(stamp_id="1"), dict(stamp_id="0"), dict(stamp_id="2")],
                   location_stamps=[dict(stamp_id="1")], road_stamps=[dict(stamp_id="2")])
        with self.assertRaisesRegex(ValueError, "location tags"):
            scene_layers(None, {}, row, [], {}, None)

    @patch("generation_entities._levels")
    def test_nested_prefab_uses_replacement_random_graph(self, load):
        # Two references resolve to the same replacement root. Its selected
        # child resolves to a non-random empty prefab.
        root = choices([[0]*13+[1, 1.]], [(1., 0, 3)])
        pos = len(root)
        struct.pack_into("<I", root, 0x18, pos)
        root.extend(struct.pack("<IIQQ10f16x", 1, 8, 0, 7,
                                0, 0, 0, 0, 0, 0, 1, 1, 1, 1))
        empty = choices([[0]*15], [], random=False)
        struct.pack_into("<Q", empty, 8, 8)
        key = lambda k: f"0x{k:016x}"
        load.side_effect = [{KEY: root}, {key(8): empty}]
        ext = _external([[(0, None, key(5)), (0, None, key(6))]], {}, {5: 0x55, 6: 0x55, 7: 8})
        self.assertIs(ext[key(5)], ext[key(6)])
        self.assertEqual(ext[key(7)][1].key, key(8))
        units, trees, stream = [], [], _Choices(12)
        _expand(stream, *ext[key(5)], ext, np.eye(4), None, units, trees)
        self.assertEqual((stream.draws, units, trees), (1, [], []))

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

    def test_exploration_queue_advances_before_optional_count(self):
        def row(tag, low, high):
            return SimpleNamespace(u32=lambda n: (tag, low, high, 1)[n//4], u8=lambda n: 255)

        table = SimpleNamespace(array=lambda *_: [row(8, 2, 2), row(9, 0, 9)])
        queue = remaining_tags(table, {"difficulty": 1}, 2, [{"exploration_tag": 8},
                                                              {"exploration_tag": 9}])
        # The two mandatory entries consume a shuffle draw. The second
        # optional count is 4, then one location of each type is matched.
        self.assertEqual(list(queue), [8, 9, 9, 9])

    def test_extra_exploration_requires_whole_bounds_and_prefers_most_distant(self):
        def point(x, right=None):
            return dict(x=x, y=50, bounds=(x, 50, x if right is None else right, 50))

        stamps = [dict(hash=KEY)]*6
        group = {KEY: [(77, 1), (88, 2)]}
        row = dict(parameters=dict(world=100, mission_fraction=.2, boundary_fraction=.8),
                   locations=[dict(stamp_id="55", exploration_tag=1)],
                   location_stamps=[point(50)],
                   terrain_stamps=[point(60), point(80), point(20), point(81, 85), point(50)])
        # Radius after the inset is 35. Stamp four touches the excluded rim.
        # Equidistant candidates two and three keep their level order.
        picked = _exploration_layers(row, stamps, group, [1, 2, 2, 2], 5)
        self.assertEqual(list(picked.items()), [(2, 77), (3, 88), (1, 88)])

    def test_extra_exploration_keeps_urban_indices_and_excludes_vista(self):
        def point(x):
            return dict(x=x, y=50, bounds=(x-1, 49, x+1, 51))

        row = dict(parameters=dict(world=100, mission_fraction=.8),
                   locations=[dict(stamp_id="0", exploration_tag=4), dict(stamp_id="1", exploration_tag=2)],
                   location_stamps=[point(50)], road_stamps=[point(55)], city_lots=[point(60)],
                   wall_stamps=[point(40)], terrain_stamps=[point(70)])
        stamps = [dict(hash=f"0x{i:016x}") for i in range(1, 7)]
        options = {stamp["hash"]: [(i*10, i)] for i, stamp in enumerate(stamps, 1)}
        picked = _exploration_layers(row, stamps, options, [1, 2, 3, 4, 5, 6], 0)
        self.assertEqual(picked, {1: 20, 2: 30, 3: 40, 4: 50})

    @patch("generation_entities._models", return_value={0xff: (3, 1)})
    def test_extra_exploration_selects_one_instance_of_a_shared_resource(self, models):
        data = sample()
        struct.pack_into("<2I", data, 0x184, 0x58af4304, 19)
        stamp = dict(hash=KEY, pose=np.eye(4).ravel().tolist())
        unit, = level_units([stamp, stamp], {}, payloads={KEY: data}, extra_layers={1: 7})
        self.assertEqual(unit["level"], 2)

    @patch("generation_entities._models", return_value={0xff: (3, 1)})
    def test_city_height_applies_to_main_layers_only(self, models):
        data = sample()
        struct.pack_into("<2I", data, 0x184, 0x58af4304, 19)
        stamp = dict(hash=KEY, pose=np.eye(4).ravel().tolist(), city_height=0.)
        height = np.broadcast_to(np.float32(11), (4096, 4096))
        locations = [dict(stamp_id="55", exploration_tag=19), dict(stamp_id="55")]
        a, b = level_units([stamp, stamp], {}, height=height, locations=locations,
                           payloads={KEY: data}, extra_layers={1: 7})
        self.assertEqual((a["pose"][14], b["pose"][14]), (2., 13.))

    def test_constant_stamp_height_replaces_the_slope_samples(self):
        height = np.zeros((4096, 4096), np.float32)
        height[2047, 2048] = 5
        height[2048, 2047] = 1
        height[2046, 2048] = .5
        poses = np.repeat(np.eye(4, dtype=np.float32)[None], 4, axis=0)
        poses[:, 3, 2] = 2
        _place(poses, np.array([True, True, True, False]), np.array([[0., 0., 1.]]*4),
               height, targets=[-4., None, np.finfo(np.float32).max, 0.])
        np.testing.assert_array_equal(poses[:, 3, 2], [-2., 7., 7., 2.])
        np.testing.assert_array_equal(poses[0, :3, :3], np.eye(3))
        np.testing.assert_array_equal(poses[1], poses[2])
        self.assertNotEqual(poses[1, 2, 0], 0.)
        with self.assertRaisesRegex(ValueError, "stamp height"):
            _place(poses, None, None, height, targets=[0., 0., np.nan, 0.])

    def test_fixed_city_root_and_tree_use_their_own_level_height(self):
        height = np.broadcast_to(np.float32(11), (4096, 4096))
        parent = np.eye(4, dtype=np.float32)
        parent[3, 2] = -2
        local = np.eye(4, dtype=np.float32)
        local[3, 2] = 6
        grouped = _Instance(1, local, 0, (0., 0., 1.), (parent, None), height_target=3.)
        direct = _Instance(2, local, 1, (0., 0., 1.), None, height_target=0.)
        terrain = _Instance(3, local, 0, (0., 0., 1.), None)
        items = [grouped, direct, terrain]
        np.testing.assert_array_equal(_attach(items, height)[:, 3, 2], [7., 6., 17.])
        np.testing.assert_array_equal(_static_trees(items, height, {})["v"][:, 2], [7., 6., 17.])

    def test_environment_filter_uses_tags_even_on_named_layers(self):
        environment = SimpleNamespace(environments={123, 456}, selected=456)
        fields = dict(race=2, difficulty=5)
        self.assertTrue(Layer(123, 0, 1, 0, (456,)).active(fields, 0, environment))
        self.assertFalse(Layer(456, 0, 1, 0, (123,)).active(fields, 0, environment))
        self.assertFalse(Layer(456, 0, 1, 0, (456, 0x01caa2b5)).active(fields, 0, environment))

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

    @patch("generation_entities.TerrainFilter.from_config", return_value=None)
    @patch("generation_entities._models", return_value={})
    @patch("generation_entities._levels", return_value={KEY: sample()})
    def test_vista_direct_unit_preserves_author_height_and_missing_resource(self, levels, models, env):
        config = Mock()
        config.resource_overrides.return_value = {"unit": {0xff: 0x77}}
        config.selection.return_value = [config]
        config.u64.return_value = int(KEY, 16)
        image = np.full((4096, 4096), 5., np.float32)
        pose = np.eye(4)
        first = dict(hash=KEY, pose=pose.ravel().tolist())
        pose[3, :3] = [0, 6000, -110]
        vista = dict(hash=KEY, pose=pose.ravel().tolist())
        a, b = level_units([first, vista], {}, height=image, config=config)
        self.assertEqual(a["pose"][14], 7.)
        self.assertEqual(b["pose"][12:15], [5., 6007., -108.])
        self.assertEqual((b["hash"], b["nodes"], b["meshes"]), ("0x0000000000000077", 0, 0))
        self.assertTrue(b["missing_model"])
        models.assert_called_once_with({0x77}, {}, allow_missing=True)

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

    def test_zero_scale_trees_preserve_draw_and_visible_order(self):
        prefab = choices([[0]*13+[1, 1.]], [(1., 0, 2)])
        table = len(prefab)
        struct.pack_into("<I", prefab, 0x1c, table)
        prefab.extend(struct.pack("<IIQ11fI", 1, 8, 42, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 1, 1))
        stream, hidden = _Choices(9), []
        _expand(stream, prefab, SimpleNamespace(key=KEY, base=0), {}, np.eye(4), None, [], hidden)
        self.assertEqual((stream.draws, len(hidden), hidden[0].scale), (1, 1, 0.))
        stats = {}
        self.assertEqual(len(_static_trees(hidden, None, {}, stats)), 0)
        self.assertEqual(stats, {"zero_scale_static_trees": 1})
        record = struct.pack("<8fI3f", 0, 0, 1, 2, 0, 0, 0, 1, 1, 0, 0, 1)
        a, b = [_tree(i, record, 0, np.eye(4), direct=True) for i in (17, 18)]
        height = np.zeros((4096, 4096), np.float32)
        height[2047, 2048] = 3
        result = _static_trees([a, *hidden, b], height, {18: 19}, stats)
        np.testing.assert_array_equal(result["id"], [17, 19])
        np.testing.assert_array_equal(result["v"][:, 2:4], [[4., 2.], [4., 2.]])
        np.testing.assert_array_equal(result, _static_trees([a, b], height, {18: 19}))
        for scale in (-1., np.nan):
            b.scale = scale
            with self.assertRaisesRegex(ValueError, "static tree scale"):
                _static_trees([b], height, {})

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

    def test_culling_omits_shadow_only_proxy_but_keeps_dual_purpose_mesh(self):
        raw = bytearray(608)
        for pos, value in ((0x2c, 10800438), (0x34, 128), (0x64, 320), (128, 1)):
            struct.pack_into("<I", raw, pos, value)
        struct.pack_into("<16f", raw, 128+16+64, *np.eye(4).ravel())
        struct.pack_into("<5I", raw, 320, 2, 20, 148, 0, 0)
        for pos, radius, flags in ((340, 4, 10), (468, 1, 9)):
            struct.pack_into("<6f4xI", raw, pos+8, *([-radius]*3+[radius]*3), flags)
        np.testing.assert_array_equal(_model_half_extents(raw), [1., 1., 1.])
        struct.pack_into("<I", raw, 340+36, 11)
        np.testing.assert_array_equal(_model_half_extents(raw), [4., 4., 4.])
        for pos in (340, 468):
            struct.pack_into("<I", raw, pos+36, 2)
        np.testing.assert_array_equal(_model_half_extents(raw), np.zeros(3))

    @patch("generation_entities._extract")
    def test_joint_only_unit_retains_nodes_and_has_empty_bounds(self, extract):
        raw = bytearray(1840)
        for pos, value in ((0, 0xffffffff), (0x2c, 10800438), (0x34, 176), (176, 12)):
            struct.pack_into("<I", raw, pos, value)
        extract.return_value = {1: {".main": raw}}
        self.assertEqual(_models({1}, {}), {1: (12, 0)})
        np.testing.assert_array_equal(_model_half_extents(raw), np.zeros(3))
        for pos, value in ((0x34, 0), (176, 13), (0x64, 4), (0x64, len(raw)-2)):
            corrupt = raw.copy()
            struct.pack_into("<I", corrupt, pos, value)
            with self.assertRaises(ValueError):
                _model_half_extents(corrupt)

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
    def test_cull_visits_external_roots_before_embedded_and_their_children(self, bounds):
        config = SimpleNamespace(stamps={1: None})
        item = dict(level=1, hash="0x1", stamp_index=0, pose=[0.]*12+[550., 0., 0., 1.])
        root = dict(item, cull_path=(True, 0), prefab_offset=12)
        child = dict(item, cull_path=(True, 0, 1), prefab_offset=0)
        grandchild = dict(item, cull_path=(True, 0, 1, 0))
        other = dict(item, cull_path=(True, 0, 2))
        external = dict(item, cull_path=(False, 6))
        nested = [root, grandchild, child, other, root, dict(item, cull_path=(True, 5)), external]
        rows = _cull_candidates(config, [item, {}], 0, [item], nested, 1024., 400.)
        self.assertEqual([(prefab, i) for prefab, i, _, _ in rows],
                         [(False, 0)] + [(True, i) for i in (6, 0, 4, 2, 1, 3, 5)])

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
                   dict(item(0, 1, 900.), stamp_index=1, cull_xy=(100., 0.), cull_path=(True, 1))]
        params = dict(region_name="region_sandy_mountain_islands", world=2048, margin=100,
                      mission_fraction=.38)
        row = dict(seed=15, parameters=params, location_stamps=[{}])
        direct, nested = cull_units(config, {}, row, [rows[0], rows[2], {}], {}, rows, prefabs)
        self.assertEqual(direct, rows[:2])
        self.assertEqual(nested, prefabs[:2]+[dict(item(0, 1, 900.), stamp_index=1)])
        self.assertIn("cull_xy", prefabs[-1])
        self.assertIn("cull_path", prefabs[-1])
        # On extended maps the mission circle exceeds both fade radii.
        # Objects within that circle never enter the random cull pass.
        params["mission_fraction"] = .95
        extended, _ = cull_units(config, {}, row, [rows[0], rows[2], {}], {}, rows, prefabs)
        self.assertEqual(extended, rows)
