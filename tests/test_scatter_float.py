import tempfile
import unittest
from pathlib import Path

import numpy as np

from check_capture import RECORD, sample_scatter_float32, scatter, scatter_float32


class ScatterFloatTest(unittest.TestCase):
    def test_steep_slope_requires_exact_callback_height_and_normal(self):
        grid = np.tile(np.array([32000, 35000], dtype="<u2"), (4, 512))
        records = np.zeros(2, dtype=RECORD)
        records["id"] = 1
        values = records["v"]
        values[:, 0] = 6.53
        values[:, 3] = values[:, 9] = 1
        values[:, 2], values[:, 4:7] = sample_scatter_float32(values[:, :2], grid, {})
        meta = dict(radius_squared=100, procedural_count=2, static_tree_count=0, scatter_count=2,
                    species=[dict(id="0x0000000000000001", count=2)], scatter_complete=True)
        with tempfile.TemporaryDirectory() as tmp:
            def check(expected):
                issues = []
                records.tofile(Path(tmp) / "scatter.bin")
                report = scatter(Path(tmp), grid, meta, issues)
                info = report["procedural"]["height_bilinear"]
                self.assertEqual(info["over_1mm"], 2)
                self.assertEqual(info["exact_float32_over_1mm"], 2 - expected)
                self.assertEqual(info["unexplained_over_1mm"], expected)
                self.assertEqual(issues, ["procedural bounds or height mismatch"] if expected else [])

            check(0)
            meta["species"][0]["rotation_mode"] = 1
            original = values[:, 4:7].copy()
            values[:, 4:7] = (0, 0, 1)
            check(0)
            values[:, 4:7] = original
            del meta["species"][0]["rotation_mode"]
            values[1, 2] += .1
            check(1)
            values[0, 4] = -values[0, 4]
            check(2)

    def test_scalar_reference_near_edges_and_interior(self):
        grid = np.array([[32000, 32150, 32800, 32211, 31830],
                         [32333, 32111, 32555, 32444, 32222],
                         [32001, 32111, 32221, 32331, 32441]], dtype="<u2")
        xy = np.array([[-15, 15], [15, -15], [0, 0], [-6.871, 2.559],
                       [14.89, 11.90], [-14.8, -13.11]], dtype="<f4")
        meta = dict(extent_m=30, height_scale_m=250, height_offset_m=-125)
        # Independent scalar reference with each operation rounded through
        # struct.pack('<f'). Corners exercise both clamped derivative samples.
        expected = np.array([
            [-2.92782593, -.0380851664, .0422754884, .998379827],
            [-1.24552155, -.0279533155, .0278260987, .999221921],
            [-.810638428, -.0841590017, -.0731653795, .993762553],
            [-2.32571411, -.0980540663, -.011580823, .995113790],
            [-3.24781036, .0896100178, .0645130351, .993885338],
            [-2.75749969, -.0178905651, -.0487911962, .998648822],
        ], dtype="<f4")
        z, up = sample_scatter_float32(xy, grid, meta)
        self.assertEqual(z.dtype, np.dtype("<f4"))
        self.assertEqual(up.dtype, np.dtype("<f4"))
        np.testing.assert_array_equal(np.column_stack((z, up)), expected)

    def test_one_ulp_is_reported_without_failing_existing_checks(self):
        grid = np.full((4, 4), 65535, dtype="<u2")
        records = np.zeros(2, dtype=RECORD)
        records["id"] = [1, 2]
        records["v"][:] = [0, 0, 500, 1, 0, 0, 1, 0, 1, 0, 0, 0]
        records["v"][0, 2] += np.spacing(np.float32(500))
        records["v"][0, 6] += np.spacing(np.float32(1))
        records["v"][1, 2] -= 5  # Intentional offset of a static tree.
        meta = dict(radius_squared=100, procedural_count=1, static_tree_count=1, scatter_count=2,
                    species=[dict(id="0x0000000000000001", count=1)], scatter_complete=True)
        issues = []
        with tempfile.TemporaryDirectory() as tmp:
            records.tofile(Path(tmp) / "scatter.bin")
            report = scatter(Path(tmp), grid, meta, issues)
        self.assertEqual(issues, [])
        self.assertNotIn("float32_reference", report["static"])
        proc = report["procedural"]
        self.assertEqual(proc["height_bilinear"]["over_1mm"], 0)
        self.assertEqual(proc["height_ue56_lod0_estimate"]["over_1mm"], 0)
        self.assertEqual(proc["float32_reference"], dict(
            samples=1, height_mismatches=1, up_mismatches=1,
            max_height_error_m=float(np.spacing(np.float32(500))),
            max_up_component_error=float(np.spacing(np.float32(1)))))

    def test_empty_and_multiple_batches(self):
        grid = np.zeros((2, 2), dtype="<u2")
        values = np.zeros((65537, 12), dtype="<f4")
        values[:, 2] = -500
        values[:, 6] = 1
        empty = scatter_float32(values[:0], grid, {})
        self.assertEqual(empty, dict(samples=0, height_mismatches=0, up_mismatches=0,
                                     max_height_error_m=0., max_up_component_error=0.))
        values[0, 2] += 2
        values[-1, 2] -= 1
        values[-1, 4:6] = [.1, .5]
        result = scatter_float32(values, grid, {})
        self.assertEqual(result, dict(samples=len(values), height_mismatches=2, up_mismatches=1,
                                      max_height_error_m=2., max_up_component_error=.5))
