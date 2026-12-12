from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

from speedtree_materials import _normal, _orm, apply_speedtree


class SpeedtreeMaterialsTest(unittest.TestCase):
    def test_upper_six_bits_are_subsurface_not_metal(self):
        pixels = np.array([[[21, 42, x] for x in (0, 1, 2, 3, 4, 7, 128, 252, 255)]], dtype="u1")
        result = _orm(pixels, 1)
        np.testing.assert_array_equal(result[:, :, :2], pixels[:, :, :2])
        np.testing.assert_array_equal(result[:, :, 2], 0)
        np.testing.assert_array_equal(result[0, :, 3], [0, 0, 0, 0, 4, 4, 130, 255, 255])
        self.assertEqual(_orm(pixels, 2)[0, 6, 3], 255)
        self.assertEqual(_orm(pixels, .65)[0, 8, 3], 166)

    def test_hemisphere_decode_undoes_filediver_green_inversion(self):
        pixels = np.array([[[255, 0, 0], [0, 255, 0], [255, 255, 0], [0, 0, 0]]], dtype="u1")
        expected = [[255, 128, 128], [0, 128, 128], [128, 255, 128], [128, 0, 128]]
        np.testing.assert_array_equal(_normal(pixels, 1, False)[0], expected)
        np.testing.assert_array_equal(_normal(pixels, 1, True)[0], [expected[i] for i in [1, 0, 2, 3]])
        np.testing.assert_array_equal(_normal(pixels, 0, False)[0, 0], [128, 128, 255])
        sample = np.array([[[204, 51, 99]]], dtype="u1")
        # Native XY=(.6,0) and Z=.4. With half strength, normalization
        # produces (.6,0,.8). Blue is computed, never read from the GLB.
        np.testing.assert_array_equal(_normal(sample, .5, False)[0, 0], [204, 128, 230])

    def test_moss_material_preserves_opacity_and_bakes_subsurface(self):
        extra = dict(filediver_material_name="content/planet_forest_moor/assets/speedtrees/"
                                            "materials/m_scatter_generic_moss_atlas",
                     tex1=0, tex2=1, normal_intensity=[.5], ss_intensity_mult=[.74])
        model = Mock()
        model._read_image.side_effect = [np.array([[[255, 0, 0]]], dtype="u1"),
                                         np.array([[[179, 143, 255]]], dtype="u1")]
        rec = dict(ao=True, orm="before", normal="before", albedo="masked.png", masked=True,
                   cutoff=.33, two_sided=True)
        with TemporaryDirectory() as tmp:
            self.assertTrue(apply_speedtree(model, rec, extra, Path(tmp)))
            self.assertTrue(rec["foliage_ss"])
            self.assertTrue(rec["approximate"])
            self.assertEqual((rec["albedo"], rec["masked"], rec["cutoff"]), ("masked.png", True, .33))
            with Image.open(rec["orm"]) as data:
                self.assertEqual(data.getpixel((0, 0)), (179, 143, 0, 189))
            with Image.open(rec["normal"]) as data:
                self.assertEqual(data.getpixel((0, 0)), (0, 128, 128))

    def test_skip_unknown_shader_and_do_not_enable_leaf_shading_for_rocks(self):
        rec = dict(ao=True, orm="before", normal="before", two_sided=True)
        extra = dict(tex1=0, tex2=1, filediver_material_name="unknown")
        model = Mock()
        model._read_image.return_value = np.array([[[255, 0, 1]]], dtype="u1")
        with TemporaryDirectory() as tmp:
            self.assertFalse(apply_speedtree(model, rec, extra, Path(tmp)))
            model._read_image.assert_not_called()
            self.assertEqual(rec["orm"], "before")
            extra["filediver_material_name"] = "0xa475eab91492a3eb"
            self.assertTrue(apply_speedtree(model, rec, extra, Path(tmp)))
            self.assertNotIn("foliage_ss", rec)
            with Image.open(rec["normal"]) as data:
                self.assertEqual(data.getpixel((0, 0)), (255, 128, 128))
