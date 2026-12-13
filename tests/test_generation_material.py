from pathlib import Path
import struct
import unittest

import numpy as np

from generation_height import (Patch, Terrain, TerrainFilter, _descriptor, apply_density,
                               patch_uv, terrain_descriptor, terrain_units)
from generation_material import pack_zone, zone_lookup, zone_palette
from generation_voronoi import Diagram, Edge


def square():
    xy = [(0, 0), (4, 0), (4, 4), (0, 4)]
    edges = [Edge((i, j), (0, -1), (xy[i], xy[j])) for i, j in ((0, 1), (1, 2), (2, 3), (3, 0))]
    return Diagram([(2, 2)], xy, edges, [[0, 1, 2, 3]], [])


class ZoneTests(unittest.TestCase):
    def test_pack(self):
        def pack(ids):
            return int(pack_zone(ids, np.float32(.25), np.float32(.5)))
        self.assertEqual(pack((0, 0, 0)), 0x1f07f)
        self.assertEqual(pack((2, 2, 2)), 2 << 17 | 127)
        self.assertEqual(pack((2, 1, 0)), 1 << 22 | 2 << 17 | 15 << 12 | 7 << 7 | 127)
        self.assertEqual(pack((1, 2, 1)), 1 << 22 | 2 << 17 | 23 << 7 | 127)

    def test_triangle_coverage(self):
        pixels = zone_lookup(square(), [53]*4, palette=(51, 53, 54), size=4, world=4)
        np.testing.assert_array_equal(pixels, np.full((4, 4), 1 << 17 | 127, dtype="<u4"))
        with self.assertRaises(ValueError):
            zone_lookup(square(), [53], size=4, world=4)

    def test_active_palette(self):
        self.assertEqual(zone_palette([54, 51, 50, 51]), (50, 51, 54))
        self.assertEqual(zone_palette([71, 67, 65, 68]), (65, 67, 68, 71))
        a = zone_lookup(square(), [54, 51, 50, 51], size=4, world=4)
        b = zone_lookup(square(), [68, 67, 65, 67], size=4, world=4)
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(zone_lookup(square(), [68]*4, size=4, world=4), 0x1f07f)
        with self.assertRaisesRegex(ValueError, "missing"):
            zone_lookup(square(), [50]*4, palette=(51, 53, 54), size=4, world=4)
        for invalid in ([], [0, 1], [-1], range(1, 34)):
            with self.assertRaises(ValueError):
                zone_palette(invalid)

    @unittest.skipUnless(Path("build/generation_material_gpu.exe").exists(), "Optional D3D11 helper")
    def test_hardware_interpolation(self):
        args = square(), [51, 53, 54, 53]
        gpu = zone_lookup(*args, size=4, world=4, gpu="build/generation_material_gpu.exe")
        np.testing.assert_array_equal(gpu, zone_lookup(*args, size=4, world=4))

    def test_density_projection(self):
        material = np.zeros((4, 4), dtype="<u4")
        material[1, 2] = 1 << 31
        patch = Patch(Terrain(1, np.zeros_like(material, dtype="<u2"), material), np.eye(4))
        zone = np.full((4, 4), 0x2007f, dtype="<u4")
        result = apply_density(zone, [patch], world=2)
        self.assertEqual(result[0, 2], 0x20000)
        self.assertEqual(np.count_nonzero(result != zone), 1)

    def test_terrain_density_channel(self):
        base = 0x1d8
        data = bytearray(base + 0x5fc)
        struct.pack_into("<I", data, 0x68, base-8)
        struct.pack_into("<II6f", data, base-8, 1, 8, -1.75, -1.75, 0, 1.75, 1.75, 1000)
        struct.pack_into("<I", data, base+0x2c, 0x5fc)
        struct.pack_into("<I", data, base+0x40, 3)
        struct.pack_into("<QII", data, base+0x44, 13, 8, 1)
        struct.pack_into("<QII", data, base+0x22c, 14, 8, 3)
        struct.pack_into("<QII", data, base+0x414, 15, 8, 4)
        self.assertEqual(terrain_descriptor(data), (8, 13, 14))
        self.assertEqual(_descriptor(data), (8, 13, 14, 1., 15))
        with self.assertRaisesRegex(ValueError, "density texture descriptor"):
            _descriptor(data[:-1])
        for record in ((0, 8, 4), (15, 4, 4), (15, 8, 3)):
            struct.pack_into("<QII", data, base+0x414, *record)
            with self.assertRaisesRegex(ValueError, "density texture channel"):
                _descriptor(data)

    def test_density_quantization(self):
        material = np.zeros((4, 4), "<u4")
        density = np.tile(np.array([0, 19, 128, 255], np.uint8), (4, 1))
        terrain = Terrain(1, np.zeros((4, 4), "<u2"), material, density=density)
        zone = np.full((4, 4), 0x2007f, "<u4")
        result = apply_density(zone, [Patch(terrain, np.eye(4))], world=2)
        # 19 maps to 9 on the first encoding and to 8 on unpack + repack.
        np.testing.assert_array_equal(result, 0x20000 + np.tile([0, 8, 63, 127], (4, 1)))
        material[1, 1] = 1 << 31
        result = apply_density(zone, [Patch(terrain, np.eye(4))], world=2)
        self.assertEqual(result[0, 1], 0x20000)

    @unittest.skipUnless(Path("build/generation_height_patch_gpu.exe").exists(), "Optional D3D11 helper")
    def test_hardware_density_projection(self):
        terrain = Terrain(1, np.zeros((32, 32), "<u2"), np.zeros((32, 32), "<u4"),
                          density=np.full((32, 32), 19, np.uint8))
        zone = np.full((4096, 4096), 0x2007f, "<u4")
        result = apply_density(zone, [Patch(terrain, np.eye(4))], gpu="build/generation_height_patch_gpu.exe")
        self.assertEqual(result[2048, 2048], 0x20008)
        self.assertEqual(result[2048, 2028], 0x2007f)

    def test_nonstandard_terrain_width(self):
        material = np.full((4, 4), 1 << 31, dtype="<u4")
        pose = np.eye(4, dtype=np.float32)
        pose[3, :3] = 1, 0, 3
        patch = Patch(Terrain(1, np.zeros((4, 4), "<u2"), material, scale=2.), pose)
        expected = pose.copy()
        expected[:2, :2] *= 2
        np.testing.assert_array_equal(patch.projection(), expected)
        self.assertEqual(pose[0, 0], 1.)
        window, inside, u, v = patch_uv(patch, 16, 8)
        self.assertEqual(np.count_nonzero(inside), 64)
        self.assertAlmostEqual(u[inside].min(), .25)
        self.assertAlmostEqual(v[inside].max(), 3.75)
        result = apply_density(np.full((16, 16), 127, "<u4"), [patch], world=8)
        self.assertEqual(np.count_nonzero(result == 0), 64)
        np.testing.assert_array_equal(result[4:12, 6:14], 0)

    def test_unit_layer_and_descriptor(self):
        level = bytearray(0x220)
        struct.pack_into("<II", level, 0, 0x014a1a7f, 1)
        struct.pack_into("<I", level, 0x84, 0x160)
        struct.pack_into("<Q8x10f", level, 0x110, 42, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1)
        struct.pack_into("<4I", level, 0x160, 1, 0x5e6a420c, 0, 1)
        struct.pack_into("<I", level, 0xb8, 0x170)
        struct.pack_into("<I", level, 0xcc, 0x204)
        struct.pack_into("<7I", level, 0x170, 1, 0x5e6a420c, 1, 0, 0, 0xa0d00a12, 0x128f31a6)
        tags = frozenset([0x128f31a6, 0x850b200c])
        sandy = TerrainFilter(tags, 0x850b200c, 2)
        self.assertEqual(list(terrain_units(level, sandy)), [])
        self.assertTrue(sandy.accepts([0xa0d00a12, 0xcd1da942]))
        self.assertFalse(sandy.accepts([0xa0d00a12, 0xa8f0a697]))
        (uid, pose), = terrain_units(level, TerrainFilter(tags, 0x128f31a6, 2))
        self.assertEqual(uid, 42)
        np.testing.assert_array_equal(pose, np.eye(4))
        data = bytearray(0x420)
        struct.pack_into("<I", data, 0x68, 0x1d0)
        struct.pack_into("<II6f", data, 0x1d0, 1, 8, -1.75, -1.75, 0, 1.75, 1.75, 1000)
        struct.pack_into("<QII", data, 0x21c, 13, 8, 1)
        struct.pack_into("<QII", data, 0x404, 14, 8, 3)
        self.assertEqual(terrain_descriptor(data), (8, 13, 14))
        with self.assertRaises(ValueError):
            terrain_descriptor(data[:0x400])
        # Nonstandard geometry width needs independent confirmation by
        # the unit's embedded height grid and both texture resolutions.
        struct.pack_into("<6f", data, 0x1d8, -3.75, -3.75, 0, 3.75, 3.75, 1000)
        with self.assertRaisesRegex(ValueError, "embedded grid"):
            terrain_descriptor(data)
        struct.pack_into("<4I", data, 0x204, 0x414, 1, 0x42c, 128)
        data.extend(bytes(0x1d8+0x42c+128-len(data)))
        self.assertEqual(terrain_descriptor(data), (8, 13, 14))
        self.assertAlmostEqual(_descriptor(data)[3], 15/7)
        with self.assertRaisesRegex(ValueError, "embedded grid"):
            terrain_descriptor(data[:-1])
