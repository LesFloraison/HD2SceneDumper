import struct
import unittest

import numpy as np

from generation_config import DLRecord
from generation_height_stamp import Patch, _geometry, _samples, fit, perimeter
from generation_math import HALF_PI


def stamp(*circles):
    data = struct.pack("<QIIQQ", 32, len(circles), 0, 0, 0)
    for x, y, radius in circles:
        data += struct.pack("<4fI", x, y, radius, 1, 1)
    return DLRecord(data, 0, 0, 32)


class StampTests(unittest.TestCase):
    pose = dict(x=1024, y=1024, yaw=HALF_PI)

    def test_sampler(self):
        plane = np.asarray([[1, 2], [3, 4]], np.float32)
        points = [(0, 0), (2048, 2048), (2048, 0), (1024, 1024)]
        np.testing.assert_array_equal(_samples(plane, points), [3, 2, 4, 2.5])
        with self.assertRaises(ValueError):
            _samples(plane, [(0, -1)])

    def test_exposed_perimeter(self):
        outer = stamp((0, 0, 10))
        nested = stamp((0, 0, 10), (1, 1, 2))
        rim = perimeter(outer, self.pose)
        self.assertEqual(rim.shape, (63, 2))
        np.testing.assert_array_equal(rim, perimeter(nested, self.pose))
        self.assertEqual(fit(np.full((8, 8), 7, np.float32), nested, self.pose), 7)
        self.assertEqual(fit(np.full((8, 8), 7, np.float32), stamp(), self.pose), 7)

    def test_overlap_candidates(self):
        def patch(x, h):
            return Patch(False, (x, 0), (1, 1), h, 0, 1, (2, 2),
                         np.zeros((4, 2), np.float32), (x-2, -2, x+2, 2))
        v, shapes, links = _geometry([patch(0, 5), patch(2, 5), patch(4, 3), patch(12, 2)])
        self.assertEqual(v.shape, (4, 6, 7))
        np.testing.assert_array_equal(shapes[:, -2:], [[0, 1], [1, 2], [2, 4], [4, 4]])
        np.testing.assert_array_equal(links, [2, 2, 0, 1])
