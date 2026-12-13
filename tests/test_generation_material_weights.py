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

    def test_route_mask_rounds_clip_coordinates_before_rasterization(self):
        # The right edge of this diagonal passes within one subpixel of
        # (707.5, 3378.5). Bypassing clip space would cover that pixel.
        segment = [[353.0227355957031, 358.70452880859375],
                   [356.3636474609375, 362.272705078125]]
        mask = route_mask(dict(road_segments={0: segment}, road_flags=[0],
                               road_types=[3], road_widths=[2]))
        self.assertFalse(mask[3378, 707])
        self.assertTrue(mask[3378, 706])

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

    def test_height_band_and_water_defaults(self):
        def brush(key, **params):
            data = bytearray(280+28*len(params))
            struct.pack_into("<QI", data, 0x60, 256, 1)
            struct.pack_into("<QQI", data, 256, key, 280, len(params))
            for i, (name, value) in enumerate(params.items()):
                struct.pack_into("<If", data, 280+28*i, id_string64(name) >> 32, value)
            return next(brushes(DLRecord(data, 0, 0, 256)))

        params = dict(material=7, noise_scale=125, noise_bias=.25, noise_sharpness=1)
        self.assertEqual(brush(0xb01bc7148e58524c, noise_id=7, **params),
                         (7, 7, 125, 7, .25, 1, 8, 0, 0))
        band = dict(params, height_limit_start=-2, height_limit_end=5)
        self.assertEqual(brush(0xa844132fbd92fe17, height_gradient_scale=4, **band),
                         (6, 7, 125, 0, .25, 1, -2, 5, 4))
        with self.assertRaisesRegex(ValueError, "Invalid height gradient"):
            brush(0xa844132fbd92fe17, height_gradient_scale=0, **band)

    @unittest.skipUnless(GPU.is_file(), "Optional D3D11 helper")
    def test_quadrants(self):
        plane = np.zeros((4096, 4096), np.float32)
        distance = plane.copy()
        distance[:, 2048:] = 25
        triangles = [(-.5, -.5, 1), (.5, -.5, 1), (.5, .5, 1),
                     (-.5, -.5, 1), (.5, .5, 1), (-.5, .5, 1)]
        layers = [(0, 13, 1, 0, 0, 0, 0, 1, 0), (3, 16, 1, 0, 1, 0, 3, 0, 0),
                  (6, 17, 1, 7, .5, 1, 5, 15, 2)]
        plane[2048:, :] = 10
        plane[3072:, :] = 20
        # At this transition, adding 500 before normalization would
        # round the band opacity to 120 instead of 119.
        plane[2558:2562, 2558:2562] = np.float32(4.9372406)
        noise = bytes([0, 0, 0, 255]) * (349524 // 4)
        out = render_weights(plane, distance, noise, [(triangles, layers)], GPU)
        self.assertEqual(out.shape, (8, 4096, 4096, 4))
        for rows in (slice(0, 2047), slice(3073, None)):
            np.testing.assert_array_equal(out[4, rows, :2048, 0], 255)
            np.testing.assert_array_equal(out[3, rows, 2048:, 1], 255)
        self.assertEqual(out[4, 2560, 2560, 1], 119)
        self.assertEqual(out[3, 2560, 2560, 1], 136)
        np.testing.assert_array_equal(out[4, 2049:2557, :, 1], 255)
        np.testing.assert_array_equal(out[4, 2563:3071, :, 1], 255)
        self.assertEqual(np.count_nonzero(out), 4096**2 + 4)
