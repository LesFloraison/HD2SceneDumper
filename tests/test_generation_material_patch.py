"""Synthetic opacity, top-three, layer order and packing checks for op 65."""
from pathlib import Path
import unittest

import numpy as np

from generation_height import Patch, Terrain
from generation_material_patch import merge_materials


GPU = Path(__file__).resolve().parents[1] / "build/generation_height_patch_gpu.exe"


def tile(uid, x, value):
    m = np.eye(4, dtype="f4")
    m[3, 0] = x
    m[3, 2] = 7.25
    return Patch(Terrain(uid, np.zeros((32, 32), "u2"), np.full((32, 32), value, "u4")), m)


class MaterialPatchTest(unittest.TestCase):
    def test_reject_incompatible_layers(self):
        with self.assertRaisesRegex(ValueError, "eight square RGBA8"):
            merge_materials(np.zeros((8, 32, 32, 4), "u1"), [], GPU)

    def test_reject_tilt(self):
        patch = tile(1, 0, 1 << 26)
        patch.world[2, 0] = 0.5
        with self.assertRaisesRegex(ValueError, "flat relative terrain"):
            merge_materials(np.zeros((8, 2048, 2048, 4), "u1"), [patch], GPU)

    @unittest.skipUnless(GPU.is_file(), "Build generation_material_build.ps1 to run D3D11 tests")
    def test_tiled_material_seams(self):
        weights = np.zeros((8, 4096, 4096, 4), "u1")
        weights[1, :, :, 0] = 255
        material = np.full((128, 128), (1 << 26) | (31 << 21) | (128 << 8), "u4")
        terrain = Terrain(1, np.zeros((128, 128), "u2"), material)
        # One rotated plate straddles both tile axes. On the second one a
        # clamped LOD seam would be painted twice without backface culling.
        c, s = np.cos(15.98), np.sin(15.98)
        m = np.eye(4, dtype="f4")
        m[0, :2], m[1, :2] = (c, s), (-s, c)
        m[3, :2] = -228, 924
        patches = [Patch(terrain, np.eye(4, dtype="f4")), Patch(terrain, m)]
        out = merge_materials(weights, patches, GPU)
        covered = (1 << 26) | (4 << 21) | (128 << 8)
        np.testing.assert_array_equal(out[2047:2049, 2047:2049], covered)
        self.assertEqual(out[158, 1514], covered)
        np.testing.assert_array_equal(np.unique(out), [covered, 4 << 26])

    @unittest.skipUnless(GPU.is_file(), "Build generation_material_build.ps1 to run D3D11 tests")
    def test_merge(self):
        # Constant strips exercise the merge independently of filtering.
        weights = np.zeros((8, 2048, 2048, 4), "u1")
        rows = [{}, {0: 255}, {0: 254, 30: 9}, {3: 61, 9: 30},
                {4: 7, 5: 1, 6: 21, 13: 4}, {1: 7, 2: 7, 3: 7, 4: 7},
                {2: 3, 6: 3, 20: 190, 22: 55, 24: 3},
                {2: 3, 6: 190, 20: 55, 22: 3, 24: 3}]
        for i, values in enumerate(rows):
            for k, weight in values.items():
                weights[k//4, i*8:i*8+8, :, k%4] = weight
        weights[2, 96:, :, 0] = 255
        patches = [tile(1, -32, 4 << 26), tile(2, -32, 6 << 26),
                   tile(3, 0, (3 << 26) | (31 << 21) | (128 << 8)),
                   tile(4, 32, (1 << 31) | (14 << 26)), tile(5, 64, 31 << 26)]
        out = merge_materials(weights, patches, GPU)
        self.assertEqual(out.shape, (4096, 4096))
        self.assertEqual(out.dtype, np.uint32)
        self.assertEqual(out[8, 100], 1 << 26)
        self.assertEqual(out[24, 100], (1 << 31) | (1 << 26))
        self.assertEqual(out[40, 100], 30 << 26)
        self.assertEqual(out[56, 100], (3 << 26) | (9 << 21) | (84 << 8))
        self.assertEqual(out[72, 100], (4 << 26) | (6 << 21) | (13 << 16) | (167 << 8) | 31)
        self.assertEqual(out[88, 100] >> 16, (1 << 10) | (2 << 5) | 3)
        # The third slot comes from two different inner compare pairs.
        for y in (104, 120):
            self.assertEqual(out[y, 100] >> 16, (6 << 10) | (20 << 5) | 22)
        # At overlap the first submitted stamp wins. ID 31 preserves the
        # previous layer in proportion to its weight, even at full coverage.
        self.assertEqual(out[2048, 1984], 4 << 26)
        self.assertEqual(out[2048, 2048], (3 << 26) | (8 << 21) | (128 << 8))
        self.assertEqual(out[2048, 2112], (1 << 31) | (14 << 26))
        self.assertEqual(out[2048, 2176], 8 << 26)
