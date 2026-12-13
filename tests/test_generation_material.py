from pathlib import Path
import struct
import unittest

import numpy as np

from generation_height import Patch, Terrain, TerrainFilter, apply_density, terrain_descriptor, terrain_units
from generation_material import pack_zone, zone_lookup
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
        pixels = zone_lookup(square(), [53]*4, size=4, world=4)
        np.testing.assert_array_equal(pixels, np.full((4, 4), 1 << 17 | 127, dtype="<u4"))
        with self.assertRaises(ValueError):
            zone_lookup(square(), [53], size=4, world=4)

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
