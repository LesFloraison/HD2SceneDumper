import struct
import unittest
from unittest.mock import patch

import numpy as np

from generation_props import (_CATEGORY, _FORCED, _MODEL, _Site, _WEIGHT,
                              _metadata, _overrides, _quotas, _root, _select, scene_props)
from stingray_hash import id_string64


def model(node, y):
    raw = bytearray(0x80+16+136)
    struct.pack_into("<I", raw, 0x34, 0x80)
    struct.pack_into("<I", raw, 0x80, 1)
    pose = np.eye(4)
    pose[3, 1] = y
    struct.pack_into("<16f", raw, 0x90+64, *pose.ravel())
    struct.pack_into("<I", raw, 0x90+132, node)
    return {".main": bytes(raw)}


class PropTests(unittest.TestCase):
    def test_metadata_byte_count_and_strings(self):
        raw = bytearray(0x60)
        struct.pack_into("<I", raw, 0x4c, 0x60)
        raw.extend(struct.pack("<3I", 0, 8, 0))
        for key, kind, payload in ((_CATEGORY, 3, b"pickup\0\0"), (_MODEL, 3, b"abc\0"),
                                   (_WEIGHT, 2, struct.pack("<f", .25))):
            raw.extend(struct.pack("<4I", key, 0xffffffff, kind, len(payload))+payload)
        struct.pack_into("<I", raw, 0x60, len(raw)-0x64)
        self.assertEqual(_metadata(raw), {_CATEGORY: id_string64("pickup"),
                                         _MODEL: id_string64("abc"), _WEIGHT: .25})
        with self.assertRaises(ValueError):
            _metadata(raw[:-1])

    def test_level_and_prefab_offsets(self):
        level = bytearray(0x200)
        struct.pack_into("<I", level, 4, 1)
        struct.pack_into("<I", level, 0x10, 0x160)
        struct.pack_into("<Q", level, 0x110, 42)
        struct.pack_into("<I", level, 0x160, 0x164)
        struct.pack_into("<4If3If", level, 0x164, 2, 1, 12, 2, 0., 1, _WEIGHT, 2, .75)
        site = dict(hash="0x000000000000002a", level=1, source_index=0)
        self.assertEqual(_overrides(site, level), {_WEIGHT: .75})

        prefab = bytearray(0x110)
        struct.pack_into("<I", prefab, 0x10, 0x38)
        struct.pack_into("<II", prefab, 0x38, 1, 8)
        struct.pack_into("<Q", prefab, 0x48, 42)
        struct.pack_into("<I", prefab, 0x40+0x54, 1)
        struct.pack_into("<I", prefab, 0x20, 0xb0)
        struct.pack_into("<II", prefab, 0xb0, 21, 8)
        struct.pack_into("<5I", prefab, 0xb9, 1, 1, _FORCED, 1, 1)
        self.assertEqual(_overrides(dict(site, level=0), prefab), {_FORCED: 1})
        with self.assertRaises(ValueError):
            _overrides(dict(site, level=0), prefab[:0xc0])

    @patch("generation_props._entity_table")
    def test_difficulty_columns_and_special_template(self, table):
        data = bytearray(0x7548)
        for i in range(19):
            struct.pack_into("<QQ", data, 16*i, i+1 if i else 0x84b4fd5378d79d27, i)
            for j in range(8):
                struct.pack_into("<I", data, 0x260+0x60c*i+0x28*j+8, j if i else 99)
        table.return_value = bytes(data)
        self.assertEqual(_quotas("table", 3), tuple(range(8)))
        self.assertEqual(_quotas("table", 4), (0,)*8)
        with self.assertRaises(ValueError):
            _quotas("table", 0)

    def test_prop_pose_reconstructs_scale_from_normalized_basis(self):
        pose = np.eye(4, dtype=np.float32)
        c, s = np.float32([np.cos(.9), np.sin(.9)])
        pose[:2, :2] = [[c, s], [-s, c]]
        world = _root(dict(pose=pose.ravel()))
        np.testing.assert_array_equal(world[0, :2], [0.6216098666191101, 0.7833269834518433])

    def test_weighted_swap_and_forced_pool(self):
        sites = [_Site({}, i, np.float32(w), i in (3, 7))
                 for i, w in enumerate((.25, .75, .5, 1., .25, .25, .5, .5))]
        for count, expected in ((0, [0, 6, 7, 3]), (1, [1, 5, 7, 3]),
                                (2, [6, 5, 3, 7]), (5, [6, 5, 3, 7])):
            rows = _select(sites, 10, count, (2, 9, 2, 4, 0, 0, 1, 2))
            self.assertEqual([row.model for row in rows], expected)
        self.assertEqual([s.model for s in sites], list(range(8)))

    @patch("generation_props.Path.is_file", return_value=True)
    @patch("generation_props._extract", return_value={})
    @patch("generation_props._children", return_value={})
    @patch("generation_props._quotas", return_value=(3, 3, 0, 0, 0, 0, 0, 0))
    @patch("generation_props._sites")
    def test_guaranteed_pickup_pool_uses_authored_poses(self, sites, quotas, children, extract, exists):
        pose = np.eye(4, dtype=np.float32)
        pose[3, :3] = (12, 24, 4)
        props = [_Site(dict(id=i, pose=pose.ravel()), 500+i, np.float32(1), False) for i in range(3)]
        sites.return_value = ([], props)
        result = list(scene_props({}, [], [], {"difficulty": 8}, 1, "table"))
        self.assertEqual([r[:2] for r in result], [(500, 0), (501, 1), (502, 2)])
        np.testing.assert_array_equal(result[-1][-1], pose)
        quotas.return_value = (2, 2, 0, 0, 0, 0, 0, 0)
        self.assertEqual(list(scene_props({}, [], [], {"difficulty": 8}, 1, "table")), [])

    @patch("generation_props.Path.is_file", return_value=True)
    @patch("generation_props._extract")
    @patch("generation_props._entity_table")
    @patch("generation_props._quotas", return_value=(0, 0, 1, 1, 0, 0, 0, 0))
    @patch("generation_props._sites")
    def test_child_anchors_and_parent_rotation(self, sites, quotas, table, extract, exists):
        pose = np.array([[0, 1, 0, 0], [-1, 0, 0, 0], [0, 0, 1, 0], [3, 4, 5, 1]])
        sites.return_value = ([_Site(dict(id=7, pose=pose.ravel()), 1, np.float32(1), False)], [])
        data = bytearray(0xe5de0)
        struct.pack_into("<QQ", data, 0, 1, 0)
        struct.pack_into("<Q", data, 0x17e0+0x78, 2)
        table.return_value = data
        extract.return_value = {1: model(0x4d25685a, .75), 2: model(0x90812728, .25)}
        root, child = scene_props({}, [], [], {"difficulty": 1}, 0, "table")
        self.assertEqual(root[:2], (1, 7))
        self.assertEqual(child[:2], (2, 7))
        np.testing.assert_allclose(root[2], pose, atol=1e-6)
        np.testing.assert_allclose(child[2][3], [2.5, 4, 5, 1], atol=1e-6)
        # At this magnitude a +.4 translation rounds separately from the
        # subsequent -.2. Multiplying the two local matrices first differs.
        pose[3, 0] = 2.**22
        extract.return_value = {1: model(0x4d25685a, -.4), 2: model(0x90812728, -.2)}
        _, child = scene_props({}, [], [], {"difficulty": 1}, 0, "table")
        self.assertEqual(child[2][3, 0], 2.**22+.5)


if __name__ == "__main__":
    unittest.main()
