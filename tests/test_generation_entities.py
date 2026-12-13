import struct
from unittest.mock import patch
import unittest

import numpy as np

from generation_entities import Layer, layers, level_units, _place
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


class TestEntities(unittest.TestCase):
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
        np.testing.assert_allclose(poses[0, 2, :3], np.array([1, 0, 1])/np.sqrt(2))
        np.testing.assert_allclose(poses[1, :3, :3], np.eye(3))
        with self.assertRaises(ValueError):
            _place(poses, None, None, image[:1024])
