"""Exercise small synthetic rasters only. No game data or UE is required."""
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from scene_maps import terrain_extent, terrain_png


class TerrainPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "source"
        self.folder.mkdir()
        self.cache = Path(tmp.name) / "cache"
        self.meta = dict(width=32, height=32, height_scale_m=1000, height_offset_m=-500,
                         extent_m=32, row_zero="+Y")
        self.write_metadata()
        self.height = self.folder / "height.u16"
        self.zone = self.folder / "zone.u32"
        np.full((32, 32), 32768, dtype="<u2").tofile(self.height)

    def write_metadata(self, **kwargs):
        (self.folder / "terrain.json").write_text(json.dumps(dict(self.meta, **kwargs)))

    def preview(self):
        return terrain_png(self.folder, self.cache)

    def test_png_height_orientation_and_crop(self):
        heights = np.zeros((32, 32), dtype="<u2")
        heights[:16] = 1000
        heights[:7] = 65535
        heights.tofile(self.height)
        self.assertEqual(terrain_extent(self.folder), 32)
        self.write_metadata(radius_squared=64)
        self.assertEqual(terrain_extent(self.folder), 16)
        with Image.open(BytesIO(self.preview())) as preview:
            self.assertEqual((preview.format, preview.mode, preview.size), ("PNG", "RGB", (800, 800)))
            data = np.asarray(preview)
        self.assertGreater(data[50].mean(), data[-50].mean())
        heights[:7] = 0
        heights[::-1].tofile(self.height)
        self.write_metadata(radius_squared=64, row_zero="-Y")
        with Image.open(BytesIO(self.preview())) as preview:
            np.testing.assert_array_equal(data, np.asarray(preview))

    def test_height_only_and_zone_cache_invalidation(self):
        first = self.preview()
        with patch("scene_maps._render", side_effect=AssertionError("cache miss")):
            self.assertEqual(first, self.preview())
        np.full((32, 32), 1 << 17, dtype="<u4").tofile(self.zone)
        second = self.preview()
        self.assertNotEqual(first, second)
        time = self.height.stat().st_mtime_ns + 1_000_000_000
        elevations = np.full((32, 32), 32768, dtype="<u2")
        elevations[14:18, 14:18] += 100
        elevations.tofile(self.height)
        os.utime(self.height, ns=(time, time))
        self.assertNotEqual(second, self.preview())
        self.assertEqual(3, len(list(self.cache.glob("*.png"))))
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"terrain.json", "height.u16", "zone.u32"})

    def test_missing_metadata_malformed_and_partial_rasters(self):
        for changes in (dict(width=2), dict(extent_m=0), dict(radius_squared=-1), dict(radius_squared=None),
                        dict(height_scale_m=-1), dict(row_zero="bad")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.write_metadata(**changes)
                self.preview()
        self.write_metadata()
        self.zone.write_bytes(bytes(5))
        with self.assertRaisesRegex(ValueError, "zone.u32"):
            self.preview()
        self.zone.unlink()
        self.height.write_bytes(bytes(3))
        with self.assertRaisesRegex(ValueError, "height.u16"):
            self.preview()
        self.height.unlink()
        with self.assertRaises(FileNotFoundError):
            self.preview()
        self.assertFalse(self.cache.exists())
