from pathlib import Path
import unittest

import numpy as np

from generation_height import Patch, Terrain, encode_height, material_coverage, merge_height, render_patches
from generation_height_mesh import base_triangles, fine_triangles, render_height
from generation_voronoi import Diagram, Edge
from generation_voronoi_mask import sample_mask, scalar_field


class HeightTests(unittest.TestCase):
    def test_mask(self):
        inside = np.zeros((19, 19), bool)
        inside[9, 9] = True
        tex = scalar_field(inside)
        self.assertEqual(tex[9, 9], 255)
        self.assertEqual(tex[9, 10], 238)
        self.assertEqual(tex[9, 18], 0)
        self.assertEqual(tex[9, 10], tex[8, 9])
        image = np.array([[0, 255], [0, 0]], np.uint8)
        np.testing.assert_array_equal(sample_mask(image, [(2, 2), (2, 0), (1, 1)], world=2), [1, 0, .25])

    def test_flags(self):
        xy = [(0, 0), (4, 0), (4, 4), (0, 4)]
        edges = [Edge((i, j), (0, -1), (xy[i], xy[j])) for i, j in ((0, 1), (1, 2), (2, 3), (3, 0))]
        grid = Diagram([(2, 2)], xy, edges, [[0, 1, 2, 3]], [])
        triangles = list(base_triangles(grid, [3, 4, 5, 6], [2, 0, 0, 0]))
        self.assertEqual(triangles[:3], [(2, 2, 3), (0, 0, 3), (4, 0, 3)])
        self.assertEqual(triangles[4], (4, 0, 4))
        self.assertEqual(len(triangles), 12)

    def test_fine_mesh(self):
        vertices = list(fine_triangles([(1, 1, 4)], [[0]], [[1, 0, .5, 0, 2, 0]], [5, 6]))
        self.assertEqual(vertices, [(1, 1, 4), (.5, 0, 6), (2, 0, 5)])

    @unittest.skipUnless(Path("build/generation_material_gpu.exe").exists(), "Optional D3D11 helper")
    def test_hardware_blend(self):
        mesh = [(0, 0, 4), (8, 0, 4), (0, 8, 4), (8, 8, 4), (0, 8, 4), (8, 0, 4)]
        raster = render_height(mesh*2, "build/generation_material_gpu.exe", size=16, world=8)
        np.testing.assert_array_equal(raster, np.full((16, 16), 8, np.float32))
        smooth = render_height(mesh, "build/generation_material_gpu.exe", size=16, world=8, smooth=True)
        self.assertEqual(smooth.shape, (4, 4))
        np.testing.assert_allclose(smooth, 4, atol=.0001)

    def test_patch_blend(self):
        height = np.full((4, 4), 65535, np.uint16)
        mat = np.full((4, 4), 31 << 26, np.uint32)
        patch = Patch(Terrain(1, height, mat), np.eye(4))
        base = np.full((4, 4), -50, np.float32)
        np.testing.assert_array_equal(merge_height(base, [patch], world=2, absolute=True), base)
        np.testing.assert_array_equal(merge_height(base, [patch], world=2), base+500)
        np.testing.assert_array_equal(encode_height(np.array([-500, 500], np.float32)), [0, 65535])
        mixed = np.array([31 << 26 | 128 << 8, 31 << 21 | 128 << 8], np.uint32)
        np.testing.assert_allclose(material_coverage(mixed), [128/255, 127/255], atol=1e-7)

    @unittest.skipUnless(Path("build/generation_height_patch_gpu.exe").exists(), "Optional D3D11 helper")
    def test_patch_render(self):
        gpu = Path("build/generation_height_patch_gpu.exe")
        height = np.full((64, 64), 65535, "<u2")
        material = np.zeros_like(height, dtype="<u4")
        base = np.full((4096, 4096), -100, "<f4")
        pose = np.eye(4)
        pose[3, :2] = 8, 16
        with self.assertRaisesRegex(ValueError, "mip chain"):
            render_patches(base, [Patch(Terrain(1, height, material), pose)], gpu)
        mips = b"".join(height[:w, :w].tobytes() for w in (64, 32, 16, 8, 4, 2, 1))
        pose[3, 2] = -1.25
        patch = Patch(Terrain(1, height, material, mips), pose)
        merged = render_patches(base, [patch], gpu, vista=(620., 60., 32768))
        np.testing.assert_array_equal(merged[1984:2048, 2032:2096], 398.75)
        self.assertEqual(merged[2048, 2048], -100.)
        self.assertAlmostEqual(merged[0, 0], -5 + 10000/65535, delta=.01)
        encoded = render_patches(base, [patch], gpu, encode=True)
        self.assertEqual(encoded.dtype, np.dtype("<u2"))
        self.assertAlmostEqual(int(encoded[2016, 2064]), .89875*65535, delta=1)
