import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image

import export_scene as ex


class PipelineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_reflection_and_units(self):
        src = np.array([[0, 2, 0, 0], [-3, 0, 0, 0], [0, 0, 4, 0], [1, 2, -3, 1]])
        out = ex.positions(src)
        expected = np.array([[0, -2, 0, 0], [3, 0, 0, 0], [0, 0, 4, 0], [100, -200, -300, 1]])
        np.testing.assert_array_equal(out[0], expected)
        self.assertEqual(out.nbytes, 64)
        src[3, 3] = 0
        with self.assertRaises(ValueError):
            ex.positions(src)

    def test_tree_frame(self):
        rec = np.array([(3, [4, 5, 6, .5, 0, 0, 1, 0, 0, 1, 0, 0])], dtype=ex.SCATTER)
        self.assertEqual(rec.nbytes, 56)
        np.testing.assert_allclose(ex.foliage(rec)[0], [
            [0, -.5, 0, 0], [.5, 0, 0, 0], [0, 0, .5, 0], [400, -500, 600, 1]])
        rec["instance"][0, 8:11] = (0, 0, 1)
        with self.assertRaises(ValueError):
            ex.foliage(rec)

    def test_decal_orientation_and_signed_depth(self):
        pose = np.array([[0, 2, 0, 0], [-3, 0, 0, 0], [0, 0, 4, 0], [7, 8, 9, 1.]])
        frame = np.array(ex.decal_frame(pose)).reshape(4, 4)
        np.testing.assert_array_equal(frame, [[-3, 0, 0, 0], [0, 0, -4, 0],
                                              [0, -2, 0, 0], [700, -800, 900, 1]])
        local = np.array([.25, -.2, .4, 1.])
        world = (local @ pose) * [100, -100, 100, 1]
        coords = world @ np.linalg.inv(frame)
        np.testing.assert_allclose(.5 + coords[[2, 1]]/100, [.75, .1])
        pose[0, 0] = .25
        self.assertIsNone(ex.decal_frame(pose))

    def test_small_decal_shear_requires_submillimetre_corner_error(self):
        pose = np.diag([3., 3., 3., 1.])
        pose[3, :3] = [17., -9., 8.]
        pose[0, 1] = .001
        original = pose.copy()
        diagnostics = {}
        result = np.array(ex.decal_frame(pose, diagnostics)).reshape(4, 4)
        self.assertLess(diagnostics["max_corner_error_mm"], 1.)
        self.assertGreater(diagnostics["max_corner_error_mm"], 0.)
        axes = ex.normalize(result[:3, :3])
        np.testing.assert_allclose(axes @ axes.T, np.eye(3), atol=1e-10)
        np.testing.assert_array_equal(result[3], [1700, 900, 800, 1])
        np.testing.assert_array_equal(pose, original)
        # Same angular shear over a box ten times larger is visible.
        pose[:3] *= 10
        self.assertIsNone(ex.decal_frame(pose))
        pose = np.diag([-1., 1., 1., 1.])
        self.assertIsNone(ex.decal_frame(pose))

    def test_rgba_preserves_weights_and_repeated_ids(self):
        grid = np.array([[(3 << 26) | (6 << 21) | (3 << 16) | (50 << 8) | 20,
                          (5 << 26) | (7 << 21) | (31 << 16) | (25 << 8) | 90]], dtype="<u4")
        layers = ex.weight_maps(grid, self.folder)
        result = {}
        for layer in layers:
            with Image.open(layer["weight"]) as im:
                result[layer["slot"]] = np.asarray(im)[0, :, layer["channel"]].tolist()
        self.assertEqual(result, {3: [205, 0], 6: [50, 0], 5: [0, 140], 7: [0, 25], 31: [0, 90]})

    def test_diagnostic_guard(self):
        (self.folder/"scene.json").write_text(json.dumps(dict(test_only=True)))
        with self.assertRaisesRegex(ValueError, "allow-test"):
            ex.run(self.folder)
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            ex.prepare(dict(version=1,build="24826606",source="run37"),self.folder,self.folder,{},{},"x")

    def test_grids_reject_truncation(self):
        path = self.folder/"height.u16"
        path.write_bytes(bytes(31))
        with self.assertRaisesRegex(ValueError,"grid size"):
            ex.validate_grid(path,4,4,2)
