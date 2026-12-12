import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import snow_zone as snow


def zone_row(value, key=0xe46c595a):
    row = bytearray(112)
    struct.pack_into("<QI", row, 0x20, 56, 1)
    struct.pack_into("<QI", row, 64, 80, 1)
    struct.pack_into("<If", row, 80, key, value)
    return row


class TestSnowZone(unittest.TestCase):
    def test_shader_property(self):
        self.assertAlmostEqual(snow._snow_weight(zone_row(.95)), .95)
        with self.assertRaises(ValueError):
            snow._snow_weight(zone_row(.9, 42))

    def test_packed_weights_and_orientation(self):
        grid = np.full((1024, 1024), 31 << 12, dtype=np.uint32)
        grid[:512, :512] |= 3 << 27
        grid[:512, 512:] = (3 << 22) | (16 << 12) | (15 << 7)
        grid[512:, :512] = 3 << 17
        weights = [.9, .9, .9, .95]
        image = snow._raster(grid, weights, 128)
        self.assertEqual(image.size, (512, 512))
        self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(image.getpixel((128, 128)), (242, 242, 242))
        self.assertEqual(image.getpixel((384, 128)), (236, 236, 236))
        self.assertEqual(image.getpixel((128, 384)), (242, 242, 242))
        self.assertEqual(image.getpixel((384, 384)), (230, 230, 230))
        grid[0, 0] = (31 << 27) | (31 << 12)
        with self.assertRaises(ValueError):
            snow._raster(grid, weights, 128)
        grid[0, 0] = (31 << 12) | (1 << 7)
        with self.assertRaises(ValueError):
            snow._raster(grid, weights, 128)

    def test_requires_matching_stamps_and_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            terrain = dict(zone_palette=[31, 35, 36, 37], zone_width=4096, zone_height=4096,
                extent_m=2048, row_zero="+Y", levels_complete=True,
                projectors=["arctic_planet_generic_projector", "arctic_planet_specific_projector"])
            (root / "terrain.json").write_text(json.dumps(terrain))
            (root / "scene.json").write_text(json.dumps(dict(build=25480438)))
            (root / "stamps.json").write_text(json.dumps(dict(levels=[])))
            grid = np.full((4096, 4096), 0x1f07f, dtype=np.uint32)
            grid[128:-128, 128:-128] = 31 << 12
            region = "region_arctic_mix"
            match = dict(status="ok", regions=[region], vista_hash="0x1", distinguishing_stamps=[1])
            slots = {i: dict(zone_data_id=z) for i, z in enumerate([29, 33, 34, 35])}
            rows = [zone_row(.9)] * 34 + [zone_row(.95)]
            report = {}
            def prepare():
                return snow.prepare_snow_zone(root, root, dict(filediver="test"), report)
            with patch.object(np, "memmap", return_value=grid), patch.multiple(snow.zones,
                    _catalog=lambda _: {(1, region): (0, 0, None, {})}, _match=lambda *_: match,
                    _tables=lambda _: (None, b""), _blocks=lambda *_: (rows, None),
                    _zone_anchors=lambda *_: slots):
                result = prepare()
                self.assertTrue(Path(result).is_absolute())
                with Image.open(result) as im:
                    self.assertEqual(im.size, (512, 512))
                self.assertTrue(report["snow_zone"]["inferred"])
                report.clear()
                slots[1]["zone_data_id"] = 32
                self.assertIsNone(prepare())
                slots[1]["zone_data_id"] = 33
                rows[-1] = zone_row(.8)
                self.assertIsNone(prepare())
                terrain["projectors"] = ["other"]
                (root / "terrain.json").write_text(json.dumps(terrain))
                self.assertIsNone(prepare())
                self.assertEqual(report, {})
