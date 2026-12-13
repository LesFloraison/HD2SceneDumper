from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from generation_config import DLRecord
from generation_height_zone import (fix_water_height, flattening_mask, noise_layers,
                                    render_noise, water_atlas, zone_triangles)
from generation_voronoi import Diagram, Edge
from stingray_hash import id_string64


GPU = Path("build/generation_height_zone_gpu.exe")


def square():
    xy = [(100, 100), (116, 100), (116, 116), (100, 116)]
    edges = [Edge((a, b), (0, -1), (xy[a], xy[b]))
             for a, b in ((0, 1), (1, 2), (2, 3), (3, 0))]
    return Diagram([(108, 108)], xy, edges, [[0, 1, 2, 3]], [])


class ZoneTests(unittest.TestCase):
    def test_brush_parameters(self):
        data = bytearray(512)
        struct.pack_into("<QI", data, 0x80, 256, 1)
        struct.pack_into("<QQI", data, 256, 0x7edbf2fa87be099e, 280, 4)
        fields = [("power", 2), ("amplitude", 3), ("noise_scale", 256), ("low_value", -.5)]
        for i, (key, value) in enumerate(fields):
            struct.pack_into("<If", data, 280+28*i, id_string64(key) >> 32, value)
        config = SimpleNamespace(records=lambda _: [DLRecord(data, 0, 0, 256)])
        self.assertEqual(list(noise_layers(config, 1)), [(256, 2, 3, -.5)])

    def test_region_flags(self):
        data = bytearray(0x678)
        struct.pack_into("<I", data, 0x238, 8)
        region = DLRecord(data, 0, 0, len(data))
        self.assertEqual(flattening_mask(square(), [8], region).sum(), 16)
        data[0x238+33] = 4
        self.assertFalse(flattening_mask(square(), [8], region).any())

    def test_water_lookup(self):
        def zone(h):
            data = bytearray(256)
            struct.pack_into("<f", data, 0x44, -.9)
            struct.pack_into("<ff", data, 0xe4, h, .5)
            return DLRecord(data, 0, 0, 256)
        config = SimpleNamespace(records=lambda _: [zone(-.75), zone(-1.7)],
                                 region=lambda _: zone(0))
        labels = [1, 2, 2, 1]
        groups = zone_triangles(square(), labels)
        self.assertEqual((len(groups[1]), len(groups[2])), (12, 9))
        np.testing.assert_array_equal(groups[1][:9, 2]+groups[2][:, 2], 1)
        atlas = water_atlas(config, {}, square(), labels)
        self.assertEqual(atlas[966, 49], 32709)
        self.assertEqual(atlas[966, 50], 32718)
        self.assertEqual(atlas[966, 57], 32656)
        self.assertEqual(atlas[966, 58], 32709)
        # Both triangles cover the diagonal at weight 0.5. Raising the
        # second zone must not change which one survives the draw order.
        config.records = lambda _: [zone(-1.7), zone(-.75)]
        reversed_heights = water_atlas(config, {}, square(), labels)
        np.testing.assert_array_equal(reversed_heights[966:974, 50:58] == 32656,
                                      atlas[966:974, 50:58] == 32718)
        config.records = lambda _: [zone(-500.), zone(-501.)]
        np.testing.assert_array_equal(water_atlas(config, {}, square(), labels), 32709)

    @unittest.skipUnless(GPU.is_file(), "Optional D3D11 helper")
    def test_height_draw(self):
        tri = [(0, 0, .5), (2, 0, .5), (0, 2, .5)]
        base = np.ones((16, 16), np.float32)
        noise = np.full((2048, 2048), 65535, "<u2")
        result = render_noise(base, noise, [((16, 2, 4, 0), tri)], GPU)
        np.testing.assert_allclose(result, 3, atol=1e-5)

    @unittest.skipUnless(GPU.is_file(), "Optional D3D11 helper")
    def test_straight_shore(self):
        base = np.full((4096, 4096), -.438, "<f4")
        base[:, 2048:] = .4
        atlas = np.full((1024, 1024), 32656, "<u2")
        atlas[:852] = 32718
        result = fix_water_height(base, atlas, GPU)
        np.testing.assert_array_equal(result[:, 2048:], base[:, 2048:])
        alpha = np.array([292, 58347, 62999])/65535
        np.testing.assert_allclose(result[[3374, 3402, 3406], 100],
                                   -.438+alpha*(.438-.25531005859375), atol=1e-6)
