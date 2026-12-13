from pathlib import Path
import struct
import unittest

import numpy as np

from generation_config import DLRecord
from generation_material_weights import _distance, brushes, render_weights, route_mask
from stingray_hash import id_string64


GPU = Path("build/generation_material_weights_gpu.exe")


class WeightTests(unittest.TestCase):
    def test_distance(self):
        mask = np.zeros((32, 72), bool)
        mask[2, 4] = mask[18, 7] = True
        y, x = np.indices(mask.shape)
        expected = np.minimum(np.hypot(y-2, x-4), np.hypot(y-18, x-7))
        np.testing.assert_allclose(_distance(mask), np.minimum(expected, 50)*.5, atol=1e-6)

    def test_route_mask(self):
        row = dict(road_segments={"0": [[1, 2], [5, 2]], "1": [[1, 8], [5, 8]],
                                  "2": [[1, 10], [5, 10]]},
                   road_flags=[0, 2, 8], road_types=[3, 3, 2], road_widths=[2, 2, 2])
        mask = route_mask(row)
        self.assertEqual(mask.sum(), 16)
        self.assertTrue(mask[4091:4093, 2:10].all())

    def test_brush(self):
        data = bytearray(512)
        struct.pack_into("<QI", data, 0x60, 256, 1)
        struct.pack_into("<QQI", data, 256, 0x8448abc93ddacf85, 280, 7)
        params = dict(path_distance_start=3, path_distance_end=0, noise_id=1,
                      noise_scale=10, material=16, noise_bias=.25, noise_sharpness=1)
        for i, (name, value) in enumerate(params.items()):
            struct.pack_into("<If", data, 280+28*i, id_string64(name) >> 32, value)
        zone = DLRecord(data, 0, 0, 256)
        self.assertEqual(list(brushes(zone)), [(3, 16, 10, 1, .25, 1, 3, 0, 0)])
        struct.pack_into("<Q", data, 256, 1)
        with self.assertRaisesRegex(ValueError, "Unsupported zone brush"):
            list(brushes(zone))

    @unittest.skipUnless(GPU.is_file(), "Optional D3D11 helper")
    def test_quadrants(self):
        plane = np.zeros((4096, 4096), np.float32)
        distance = plane.copy()
        distance[:, 2048:] = 25
        triangles = [(-.5, -.5, 1), (.5, -.5, 1), (.5, .5, 1),
                     (-.5, -.5, 1), (.5, .5, 1), (-.5, .5, 1)]
        layers = [(0, 13, 1, 0, 0, 0, 0, 1, 0), (3, 16, 1, 0, 1, 0, 3, 0, 0)]
        out = render_weights(plane, distance, bytes(349524), [(triangles, layers)], GPU)
        self.assertEqual(out.shape, (8, 4096, 4096, 4))
        np.testing.assert_array_equal(out[4, :, :2048, 0], 255)
        np.testing.assert_array_equal(out[3, :, 2048:, 1], 255)
        self.assertEqual(np.count_nonzero(out), 4096**2)
