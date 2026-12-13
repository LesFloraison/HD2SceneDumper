import struct
import unittest

import numpy as np

from generation_scatter import RECORD
from generation_scatter_check import static_coverage
import generation_scatter_static as static


def prefab():
    # Two trees form a single alternative. The other alternative is empty.
    raw = bytearray(420)
    struct.pack_into("<IIQ", raw, 0, 0x401b, 0, 77)
    struct.pack_into("<4I", raw, 0x1c, 56, 0, 176, 232)
    struct.pack_into("<II", raw, 56, 2, 8)
    for j in (0, 1):
        struct.pack_into("<Q11fI", raw, 64+56*j, 101+j, j, 3, 0, 1, 0, 0, 0, 1, 0, 0, 1, 1)
    struct.pack_into("<II", raw, 176, 4, 8)
    for j, entry in enumerate(((1., 1, 4), (3., 2, 4), (1., 0, 2), (1., 1, 2))):
        struct.pack_into("<fII", raw, 184+12*j, *entry)
    struct.pack_into("<II", raw, 232, 3, 8)
    struct.pack_into("<14If", raw, 240, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 0, 0, 2, 4.)
    struct.pack_into("<14If", raw, 300, 0, 0, 0, 0, 0, 0, 0, 0, 3, 0, 3, 0, 2, 0, 0.)
    struct.pack_into("<14If", raw, 360, 0, 0, 0, 0, 0, 0, 0, 2, 3, 0, 3, 0, 2, 2, 2.)
    return raw


class TestStatic(unittest.TestCase):
    def test_direct_multiple_layer_counts(self):
        data = bytearray(0x12c+3*48)
        struct.pack_into("<II", data, 0xbc, 0x100, len(data))
        struct.pack_into("<IQ8I", data, 0x100, 1, 11, 2, 34, 0, 2, static.DEFAULT, 2, 1, 3)
        for i in range(3):
            struct.pack_into("<4f", data, 0x12c+48*i, i, 4, 5, 1)
        self.assertEqual([tree.xyz[0] for tree in static._direct(data)], [2])
        self.assertEqual([tree.xyz[0] for tree in static._direct(data, {34})], [0, 1])
        self.assertEqual([tree.xyz[0] for tree in static._direct(data, {34, static.DEFAULT})], [0, 1, 2])
        for off, value in ((0x10c, 12), (0x120, 1), (0x124, 0), (0x124, 2), (0x128, 4)):
            corrupt = data.copy()
            struct.pack_into("<I", corrupt, off, value)
            with self.assertRaises(ValueError):
                list(static._direct(corrupt))

    def test_direct_run(self):
        data = bytearray(0x150)
        struct.pack_into("<II", data, 0xbc, 0x100, len(data))
        struct.pack_into("<IQ5I", data, 0x100, 1, 11, 1, static.DEFAULT, 0, 1, 1)
        struct.pack_into("<4f", data, 0x120, 3, 4, 5, 2)
        tree, = static._direct(data)
        self.assertEqual((tree.resource, tree.xyz, tree.scale), (11, (3, 4, 5), 2))
        struct.pack_into("<I", data, 0x110, 0)
        self.assertEqual(list(static._direct(data)), [])
        with self.assertRaises(ValueError):
            list(static._direct(data[:-1]))

    def test_group_choice_cannot_mix_records(self):
        key = "0x000000000000004d"
        branches = static._options(None, key, np.eye(4), {key: prefab()})
        self.assertEqual([(b.probability, len(b.trees)) for b in branches], [(.25, 0), (.75, 2)])
        placements = [static.Placement(0, 0, branches)]
        actual = np.zeros(2, RECORD)
        actual["id"] = (101, 102)
        actual["v"][:, :4] = [[0, 3, 50, 1], [1, 3, 30, 1]]
        for records in (actual, actual[:0]):
            self.assertTrue(static_coverage(placements, records)["order_and_xy_covered"])
        for records in (actual[:1], actual[1:], actual[::-1]):
            self.assertFalse(static_coverage(placements, records)["order_and_xy_covered"])
        actual["v"][0, 3] = 2
        self.assertFalse(static_coverage(placements, actual)["order_and_xy_covered"])

    def test_common_pivot(self):
        tree = static.Tree(11, 0, (1, 0, 0), 1, (0, 0), (1, 0, 0))
        placements = [static.Placement(0, 0, (static.Branch(1., (tree,)),))]
        actual = np.zeros(1, RECORD)
        actual["id"] = 11
        actual["v"][0] = [.8, 0, 50, 1, -.6, 0, .8, 0, .8, 0, .6, 0]
        self.assertTrue(static_coverage(placements, actual)["order_and_xy_covered"])
        actual["v"][0, 1] = .01
        self.assertFalse(static_coverage(placements, actual)["order_and_xy_covered"])
