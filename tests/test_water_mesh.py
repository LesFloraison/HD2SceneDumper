"""Check the water preview through the on-disk UE mesh format."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from water_mesh import build_water_mesh, boundary_mask, build_boundary_mesh


class WaterMeshTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.raw = self.folder / "water_height.u16"

    def surface(self, cells):
        grid = np.array(cells, dtype="<u2")
        grid.tofile(self.raw)
        return dict(width=grid.shape[1], height=grid.shape[0], height_file=str(self.raw),
                    extent_m=2048, scale_m=1000, offset_m=-500, row_zero="+Y",
                    sampling="floor_clamp_n_minus_1")

    def read(self, mesh):
        json.dumps(mesh, allow_nan=False)
        self.assertEqual(mesh["key"], "SM_WaterSurface")
        self.assertEqual(mesh["materials"], [dict(key="M_WaterPreview")])
        self.assertFalse(mesh["gpu_sampling_verified"])
        path = Path(mesh["geometry"])
        self.assertTrue(path.is_absolute())
        nv, nt = map(int, np.fromfile(path, "<u4", count=2))
        count = mesh["rectangles"] + mesh["vista_rectangles"]
        self.assertEqual((nv, nt), (4*count, 2*count))
        self.assertEqual((nv, nt), (mesh["vertices"], mesh["triangles"]))
        self.assertEqual(path.stat().st_size, 8+32*nv+16*nt)
        vertices = np.fromfile(path, "<f4", count=8*nv, offset=8).reshape(-1, 8)
        triangles = np.fromfile(path, "<u4", offset=8+32*nv).reshape(-1, 4)
        self.assertTrue(np.isfinite(vertices).all())
        self.assertTrue((vertices[:, 3:6] == [0, 0, 1]).all())
        self.assertTrue((triangles[:, 3] == 0).all())
        np.testing.assert_array_equal(np.unique(triangles[:, :3]), np.arange(nv))
        a, b, c = vertices[triangles[:, :3].T, :3]
        self.assertTrue((np.cross(b-a, c-a)[:, 2] < 0).all())
        return vertices.reshape(-1, 4, 8)

    def test_full_resolution_surface_merges_to_one_quad(self):
        raw = np.full((1024, 1024), 33000)
        mesh = build_water_mesh(self.surface(raw), self.folder)
        self.assertEqual(mesh["rectangles"], 1)
        self.assertEqual(mesh["wet_cells"], 1023**2)
        self.assertEqual(mesh["boundary_only_samples"], 2047)
        quad, = self.read(mesh)
        np.testing.assert_array_equal(quad[:, :2], [[-102400, -102400], [-102400, 102400],
                                                  [102400, 102400], [102400, -102400]])
        np.testing.assert_array_equal(quad[:, 6:], [[0, 0], [0, 1], [1, 1], [1, 0]])
        np.testing.assert_allclose(quad[:, 2], (33000/65535.-.5)*100000.)

    def test_outer_water_excludes_isolated_pools_and_keeps_exact_level(self):
        wet = np.ones((9, 9), dtype=bool)
        wet[1:-1, 1:-1] = False
        wet[1:4, 2] = True
        wet[4, 3] = True  # Only diagonally adjacent to the exterior.
        wet[5, 5] = True
        exterior = boundary_mask(wet)
        self.assertEqual(int(exterior.sum()), 35)
        self.assertFalse(exterior[4, 3])
        self.assertFalse(exterior[5, 5])
        mesh = build_boundary_mesh(exterior, self.folder, -1, 20000)
        self.assertTrue(mesh["inferred_boundary"])
        vertices = self.read(mesh)
        self.assertTrue(np.all(vertices[:, :, 2] == -100))
        self.assertEqual(mesh["vista_rectangles"], 4)
        occupied = np.zeros((8, 8), dtype=int)
        for quad in vertices[:-4]:
            xy = (quad[:, :2]/204800.+.5)*8
            x0, y0 = xy.min(0).astype(int)
            x1, y1 = xy.max(0).astype(int)
            occupied[y0:y1, x0:x1] += 1
        expected = np.ones_like(occupied)
        expected[1:-1, 1:-1] = 0
        expected[1:4, 1:3] = 1
        np.testing.assert_array_equal(occupied, expected)
        wet[0, 3] = False
        with self.assertRaises(ValueError):
            boundary_mask(wet)

    def test_local_heights_holes_and_boundary_only_samples(self):
        # The last row/column have no interior area. Distinct levels differing
        # by a single R16 code and disconnected pools must stay distinguishable.
        raw = np.array([[32000, 32000, 0, 1, 99],
                        [32000, 32000, 0, 1, 99],
                        [0, 32001, 32001, 65535, 99],
                        [99, 99, 99, 99, 99]], "<u2")
        mesh = build_water_mesh(self.surface(raw), self.folder)
        self.assertEqual((mesh["wet_cells"], mesh["dry_cells"], mesh["rectangles"]), (9, 3, 4))
        result = np.zeros((3, 4), "<u2")
        for quad in self.read(mesh):
            edges = (quad[:, :2]/204800.+.5)*[4, 3]
            np.testing.assert_allclose(edges, edges.round(), atol=1e-6)
            x0, y0 = edges.min(0).round().astype(int)
            x1, y1 = edges.max(0).round().astype(int)
            self.assertTrue((quad[:, 2] == quad[0, 2]).all())
            self.assertFalse(result[y0:y1, x0:x1].any())
            result[y0:y1, x0:x1] = round((float(quad[0, 2])/100000.+.5)*65535.)
        np.testing.assert_array_equal(result, raw[:-1, :-1])

    def test_dry_returns_no_mesh_even_with_a_vista(self):
        for cells in ([[0, 0], [0, 0]], [[0, 500], [700, 123]]):
            self.assertIsNone(build_water_mesh(self.surface(cells), self.folder, -3, 8192))
        self.assertFalse(list(self.folder.glob("*.mesh")))

    def test_vista_ring_is_disjoint_and_preserves_inner_hole(self):
        mesh = build_water_mesh(self.surface([[0, 30000, 0], [0, 0, 0]]), self.folder, -1.5, 8192)
        self.assertEqual((mesh["rectangles"], mesh["vista_rectangles"]), (1, 4))
        local, *ring = self.read(mesh)
        self.assertEqual(local[:, 0].min(), 0)
        occupied = np.zeros((3, 3), int)
        centres = np.array([-204800, 0, 204800])
        for quad in ring:
            self.assertTrue((quad[:, 2] == -150).all())
            lo, hi = quad[:, :2].min(0), quad[:, :2].max(0)
            self.assertTrue(np.isin([lo, hi], [-409600, -102400, 102400, 409600]).all())
            inside = (centres[:, None] > lo) & (centres[:, None] < hi)
            occupied += inside[:, 1, None] & inside[None, :, 0]
        np.testing.assert_array_equal(occupied, [[1, 1, 1], [1, 0, 1], [1, 1, 1]])

    def test_missing_or_invalid_vista_keeps_local_water(self):
        surface = self.surface([[33000, 1], [1, 1]])
        for level, extent in [(None, 8192), (-3, None), (-3, 2048), (-500, 8192),
                              (float("nan"), 8192), (2, float("inf")), (True, 8192)]:
            with self.subTest(level=level, extent=extent):
                mesh = build_water_mesh(surface, self.folder, level, extent)
                self.assertEqual((mesh["rectangles"], mesh["vista_rectangles"]), (1, 0))

    def test_index_offsets_survive_chunk_boundaries(self):
        rows, cols = np.indices((132, 132))
        raw = 30000 + (rows+cols) % 2
        mesh = build_water_mesh(self.surface(raw), self.folder)
        self.assertEqual(mesh["rectangles"], 131**2)
        self.read(mesh)

    def test_rejects_incompatible_or_truncated_grid(self):
        surface = self.surface([[32000, 32001], [32002, 32003]])
        for field, value in [("width", 1), ("height", 2.0), ("scale_m", 10), ("offset_m", 0),
                             ("row_zero", "-Y"), ("extent_m", 4096), ("sampling", "linear")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                build_water_mesh(dict(surface, **{field: value}), self.folder)
        for n in [7, 9]:
            self.raw.write_bytes(bytes(n))
            with self.assertRaises(ValueError):
                build_water_mesh(surface, self.folder)
