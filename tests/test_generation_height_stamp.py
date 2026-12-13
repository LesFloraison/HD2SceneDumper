import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from generation_config import DLRecord
from generation_height_stamp import (Patch, _geometry, _locations, _samples, _zone_patches, fit, perimeter,
                                     stamp_height)
from generation_math import HALF_PI
from generation_voronoi import Diagram, Edge


def stamp(*circles):
    data = struct.pack("<QIIQQ", 32, len(circles), 0, 0, 0)
    for x, y, radius in circles:
        data += struct.pack("<4fI", x, y, radius, 1, 1)
    return DLRecord(data, 0, 0, 32)


class StampTests(unittest.TestCase):
    pose = dict(x=1024, y=1024, yaw=HALF_PI)

    def test_forced_zones(self):
        xy = [(x, y) for x in (992, 1056) for y in (992, 1056)]
        edges = [Edge((0, 1), (0, 1), tuple(xy[:2])), Edge((2, 3), (1, 2), tuple(xy[2:]))]
        routes = Diagram([(960, 1024), (1024, 1024), (1088, 1024)], xy, edges, [[0], [0, 1], [1]], [])
        row = dict(final_cell_types=[1, 1, 2], final_subregion_ids=[24, 24, 7])
        a = SimpleNamespace(f32={0x208: 128, 0x20c: 1, 0x18c: 64}.__getitem__)
        b = SimpleNamespace(f32=lambda _: np.finfo(np.float32).max)
        rules = {7: SimpleNamespace(u32=lambda _: 2)}
        plane = np.broadcast_to(np.arange(2049, dtype=np.float32), (2, 2049))
        patches = list(_zone_patches(routes, row, plane, [a, b], rules))
        # Centre x=1088, radius=32, minimum 1056. The cap clips the
        # midpoint to the low sample plus one metre for both cells.
        self.assertEqual([p.height for p in patches], [1057, 1057])
        self.assertEqual(patches[0].extent, (64, 64))
        self.assertEqual(patches[1].skirt, (128, 128))
        rules[7].u32 = lambda _: 1
        self.assertEqual([p.height for p in _zone_patches(routes, row, plane, [a, b], rules)], [0, 0])

    @patch("generation_height_stamp._draw", side_effect=["flattened", "final"])
    @patch("generation_height_stamp.quarter_height", return_value="post-zone")
    @patch("generation_height_stamp.recipes", return_value=["stamp"])
    @patch("generation_height_stamp._zone_patches", return_value=["zone"])
    def test_post_zone_reference_only_changes_noise(self, zones, recipes, reduce, draw):
        region = SimpleNamespace(u32=lambda key: 0)
        config = SimpleNamespace(region=lambda fields: region,
                                 records=lambda _: [SimpleNamespace(f32=lambda key: 128.)])
        row = dict(final_cell_types=[1])
        lookup = np.ones((2, 2), np.uint8)
        result = stamp_height(config, row, "base", "original", lookup, "noise", "gpu",
                              fields={"race": 3}, routes=object())
        self.assertEqual(result, "final")
        reduce.assert_called_once_with("flattened", "gpu")
        recipes.assert_called_once_with(config, row, "original", forced={})
        self.assertEqual(draw.call_args_list[0].args[:3], (["zone"], "base", "original"))
        self.assertEqual(draw.call_args_list[1].args[:3], (["stamp"], "flattened", "post-zone"))

    @patch("generation_height_stamp.variant")
    def test_satellite_parent_by_original_index(self, variant):
        parent = bytearray(460)
        struct.pack_into("<QI", parent, 0x100, 456, 1)
        struct.pack_into("<H", parent, 0x160, 0x400)
        struct.pack_into("<I", parent, 456, 3)
        variant.return_value = DLRecord(parent, 0, 0, 456)
        satellite = bytearray(24+0x1e8)
        struct.pack_into("<I4xQI", satellite, 0, 3, 24, 1)
        struct.pack_into("<H", satellite, 24+0x160, 0x400)
        struct.pack_into("<3f", satellite, 24+0x1d8, .5, 0, 40)
        config = SimpleNamespace(records=lambda _: [DLRecord(satellite, 0, 0, 24)],
                                 stamps={1: stamp((0, 0, 2))})
        rows = [dict(group=1, stamp_id="1"), dict(group=2, stamp_id="0"),
                dict(group=1, stamp_id="1"), dict(group=3, stamp_id="1", variant=0, parent_index=2)]
        poses = [dict(self.pose, x=x, stamp_id="1") for x in (1000, 1024, 1032)]
        row = dict(locations=rows, location_stamps=poses)
        quarter = np.zeros((16, 16), np.float32)
        items = _locations(config, row, quarter)
        self.assertEqual((items[-1].parent, items[-1].distance), (1, 8))
        rows[-1]["parent_index"] = 1
        with self.assertRaisesRegex(ValueError, "Invalid satellite parent"):
            _locations(config, row, quarter)
        del rows[-1]["parent_index"]
        with self.assertRaisesRegex(ValueError, "unambiguous parent"):
            _locations(config, row, quarter)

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
