from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

from glb import Model
from planet_materials import PlanetMaterials
from speedtree_materials import _normal, _orm, apply_speedtree


class SpeedtreeMaterialsTest(unittest.TestCase):
    @staticmethod
    def _model(material, group=11, trunk=14, kind="speedtree"):
        model = object.__new__(Model)
        model.path = Path(f"test.{kind}.glb")
        extra = dict(filediver_material_name=material, tex0=0, tex1=1, tex2=2,
                     grading_group_id=[group], grading_group_id_trunk=[trunk])
        pbr = dict(baseColorTexture=dict(index=0), metallicRoughnessTexture=dict(index=2), metallicFactor=1)
        model.doc = dict(materials=[dict(extras=extra, alphaMode="MASK", doubleSided=True,
                                         normalTexture=dict(index=1), occlusionTexture=dict(index=2),
                                         pbrMetallicRoughness=pbr)])
        model.texture = lambda idx, folder: str(folder / f"source{idx}.png")
        model._read_image = Mock(side_effect=lambda idx: np.array([[[255, 0, 3]]], dtype="u1"))
        return model

    def test_tree_and_destructible_unit_use_different_alpha_and_lut_layouts(self):
        grades = {11: np.eye(4, 3).tolist(), 14: (np.eye(4, 3) * .5).tolist()}
        tree = self._model("0x6e37083ecdcbd7d5")
        unit = self._model("0x2c23e26daec05f71", kind="unit")
        cache = {}
        with TemporaryDirectory() as tmp:
            a, b = [m.material(0, Path(tmp), grades=grades, foliage_cache=cache) for m in (tree, unit)]
            self.assertEqual((a["source"], a["color_grade"]), ("speedtree_srasm", [grades[11], grades[14]]))
            self.assertEqual((b["source"], b["color_grade"]), ("unit_srasm", [grades[11]]))
            self.assertNotIn("foliage_ss", a)
            self.assertTrue(b["foliage_ss"])
            for rec, alpha in [(a, 0), (b, 3)]:
                self.assertEqual(rec["metallic"], 0)
                with Image.open(rec["orm"]) as image:
                    self.assertEqual(image.getpixel((0, 0)), (255, 11, 0, alpha))
            pixels = np.array([[[255, 255, x] for x in (2, 3, 128, 252)]], dtype="u1")
            np.testing.assert_array_equal(_orm(pixels, 1, unit=True)[0, :, 3], [0, 3, 128, 252])

    def test_replacement_selects_shader_and_grades_after_planet_redirect(self):
        src, target = "0x625e1ccd54ed0de4", "0x73099fc061a38796"
        original = self._model(src, group=16)
        alternate = self._model(target, group=0, trunk=14, kind="material")
        planet = PlanetMaterials({src: target}, {}, {target: alternate}, {})
        grades = {16: np.eye(4, 3).tolist(), 14: (np.eye(4, 3) * .5).tolist()}
        with TemporaryDirectory() as tmp:
            a = original.material(0, Path(tmp), grades=grades)
            b = planet.material(original, 0, Path(tmp), None, "speedtree", grades=grades)
            self.assertEqual((a["srasm_family"], a["asset_grade_groups"]), ("scatter", [16]))
            self.assertEqual((b["srasm_family"], b["color_grade"]), ("scatter_dual", [[], grades[14]]))
            self.assertTrue(b["main_world_grade_only"])
            self.assertEqual(b["material_override"], dict(source=src, target=target))
            self.assertNotIn("main_world_grade_only", a)

    def test_cache_reuses_pixels_but_never_copies_another_grade_or_strength(self):
        model = self._model("0x9dbc4eaf3359e1e6", trunk=0)
        cache = {}
        with TemporaryDirectory() as tmp:
            def convert(grades):
                return model.material(0, Path(tmp), grades=grades, foliage_cache=cache)
            a, b = [convert({11: (np.eye(4, 3) * gain).tolist()}) for gain in (.5, 1)]
            self.assertEqual(a["orm"], b["orm"])
            self.assertNotEqual(a["key"], b["key"])
            self.assertNotEqual(a["color_grade"], b["color_grade"])
            for grades in ({}, {14: np.eye(4, 3).tolist()}):
                self.assertNotIn("color_grade", convert(grades))
            self.assertEqual(model._read_image.call_count, 2)
            model.doc["materials"][0]["extras"]["ss_intensity_mult"] = [.3]
            convert({})
            self.assertEqual(model._read_image.call_count, 4)

    def test_nonfoliage_and_mismatched_samplers_remain_pbr(self):
        with TemporaryDirectory() as tmp:
            for resource, index in [("0x0000000000000001", 2), ("0x2c23e26daec05f71", 1)]:
                model = self._model(resource, kind="unit")
                model.doc["materials"][0]["extras"]["tex2"] = index
                rec = model.material(0, Path(tmp), grades={11: np.eye(4, 3).tolist()})
                self.assertEqual((rec["source"], rec["metallic"]), ("pbr", 1))
                self.assertNotIn("color_grade", rec)
                model._read_image.assert_not_called()

    def test_height_tint_is_independent_of_the_lut_and_skips_white_or_invalid_parameters(self):
        model = self._model("0x5d9cea2ac2211853", group=0)
        extra = model.doc["materials"][0]["extras"]
        extra.update(bottom_color_tint=[.198, .2243, .3], top_color_tint=[1, 1, 1],
                     up_fade_curve=[1], up_fade_distance=[128])
        with TemporaryDirectory() as tmp:
            rec = model.material(0, Path(tmp), grades={14: np.eye(4, 3).tolist()})
            self.assertNotIn("color_grade", rec)
            self.assertEqual(rec["foliage_height_tint"],
                             dict(bottom=[.198, .2243, .3], top=[1, 1, 1], distance_m=128, curve=1))
            for color in ([1, 1, 1], [1, 1], [1, float("nan"), 1], None):
                extra["bottom_color_tint"] = color
                self.assertNotIn("foliage_height_tint", model.material(0, Path(tmp)))

    def test_upper_six_bits_are_subsurface_not_metal(self):
        pixels = np.array([[[21, 42, x] for x in (0, 1, 2, 3, 4, 7, 128, 252, 255)]], dtype="u1")
        result = _orm(pixels, 1)
        np.testing.assert_array_equal(result[:, :, 0], pixels[:, :, 0])
        np.testing.assert_array_equal(result[:, :, 1], 52)  # round(.955 * 42 + .045 * 255)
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
                self.assertEqual(data.getpixel((0, 0)), (179, 148, 0, 189))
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
                        self.assertEqual(data.getpixel((0, 0)), (150, 126, 0, round(255 * (alpha >> 2) / 63)))
