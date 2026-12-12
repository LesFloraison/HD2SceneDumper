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

    def test_tundra_atlases_follow_shader_family_and_subsurface_channel(self):
        forest = "content/env_shared_forest/assets/speedtrees/"
        bugs = "content/env_bugs/assets/speedtrees/"
        moor = "content/planet_forest_moor/assets/speedtrees/materials/"
        # Resource, decoded tangent normal X, source alpha byte. Values <= 3
        # carry no subsurface intensity even when the material is double-sided.
        samples = (
            (forest + "grasslands/materials/m_scatter_grassland_regular_bush_atlas_02", 0, 172),
            (forest + "grasslands/materials/m_scatter_grassland_regular_bush_bark_01", 0, 1),
            (forest + "grasslands/materials/m_grassland_red_grass_atlas_scatter", 0, 89),
            (forest + "forest/materials/m_branches_dry_01", 0, 1),
            (forest + "forest/materials/m_ground_clovers_01", 0, 129),
            ("0x45efda5a903e6e8e", 0, 1),
            (bugs + "bug_foliage/materials/m_bug_cluster_scatter", 0, 255),
            (bugs + "bug_foliage/materials/m_bug_goo_atlas", 255, 61),
            (bugs + "materials/m_scatter_spore_cluster", 255, 255),
            (moor + "m_moor_pinetree_set_atlas", 255, 103),
            (moor + "m_moor_pinetree_set_bark", 255, 1),
            ("0xe5f466a93294a7af", 0, 17),
            ("0x64ff7b1551df0566", 0, 17),
            ("0x046e7e3888621796", 0, 1),
            ("0xc102e8e1a4e4e0e2", 0, 1),
            ("0x9b46d04b61985737", 0, 17),
            ("0x179805dda1288663", 255, 17),
            ("0x3551065a732c93f5", 255, 17),
            ("0x03de26d406621a87", 255, 1),
            ("0x550d6bd70fd1c9f8", 255, 1),
        )
        with TemporaryDirectory() as tmp:
            for name, x, alpha in samples:
                with self.subTest(name=name):
                    model = Mock()
                    model._read_image.side_effect = [
                        np.array([[[255, 0, 0]]], dtype="u1"),
                        np.array([[[150, 120, alpha]]], dtype="u1"),
                    ]
                    rec = dict(ao=True, orm="before", normal="before", two_sided=True)
                    extra = dict(filediver_material_name=name, tex1=0, tex2=1)
                    self.assertTrue(apply_speedtree(model, rec, extra, Path(tmp)))
                    self.assertEqual(rec["source"], "speedtree_srasm")
                    self.assertEqual(rec.get("foliage_ss", False), alpha > 3)
                    with Image.open(rec["normal"]) as data:
                        self.assertEqual(data.getpixel((0, 0)), (x, 128, 128))
                    with Image.open(rec["orm"]) as data:
                        self.assertEqual(data.getpixel((0, 0)), (150, 120, 0, round(255 * (alpha >> 2) / 63)))
