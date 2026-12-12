import struct
import unittest

import numpy as np

from generation_config import DLRecord
from generation_math import HALF_PI, box_corners, stamp_distance, stamp_pose, stamp_radius


def stamp(circles=(), boxes=()):
    data = bytearray(32)
    struct.pack_into("<QI4xQI4x", data, 0, 32, len(circles), 32+20*len(circles), len(boxes))
    for row in circles:
        data.extend(struct.pack("<3f8x", *row))
    for row in boxes:
        data.extend(struct.pack("<5f8x", *row))
    return DLRecord(bytes(data), 0, 0, len(data))


class TestStampGeometry(unittest.TestCase):
    def test_pose(self):
        np.testing.assert_array_equal(np.eye(4).ravel(), stamp_pose(1024, 1024, HALF_PI))
        pose = stamp_pose(1187.39062, 1244.36279, 1.68738401)
        np.testing.assert_array_equal(pose, np.array([
            .993048728, .117704324, 0, 0, -.117704324, .993048728, 0, 0,
            0, 0, 1, 0, 163.390625, 220.362793, 0, 1], np.float32))

    def test_ordered_box_and_combined_radius(self):
        a = stamp(boxes=[(1, 2, 2, 2, 0)])
        self.assertEqual(box_corners(a.array(0x10, 28)[0]), ((-1, 0), (-1, 4), (3, 4), (3, 0)))
        self.assertEqual(stamp_radius(a), 5.)
        self.assertEqual(stamp_radius(stamp([(3, 4, 5)], [(1, 2, 2, 2, 0)])), 10.)

    def test_projected_separation(self):
        circle = stamp([(0, 0, 5)])
        box = stamp(boxes=[(1, 0, 2, 4, 0)])
        self.assertEqual(stamp_distance(circle, 0, 0, HALF_PI, box, 10, 0, HALF_PI), 4.)
        self.assertEqual(stamp_distance(circle, 0, 0, HALF_PI, box, 0, 6, HALF_PI), -3.)
        self.assertEqual(stamp_distance(circle, 0, 0, HALF_PI, box, 0, 0, HALF_PI), 0.)
        self.assertEqual(stamp_distance(stamp([(0, 0, 1200)]), 0, 0, 0, stamp(), 1500, 0, 0), 476.)
