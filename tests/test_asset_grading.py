import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import numpy as np

from asset_grading import bind_grade, matrix, mesh_grades, terrain_grades
from glb import Model
from speedtree_materials import apply_speedtree


class AssetGradingTests(unittest.TestCase):
    def setUp(self):
        self.values = dict(asset_grade_enabled=True, asset_grade_color_terrain1=[.1, .8, .4, 1.],
                           asset_grade_hue_terrain1=.23, asset_grade_saturation_terrain1=1.32,
                           asset_grade_value_terrain1=1.65, asset_grade_contrast_terrain1=1.21,
                           asset_grade_contrast_midpoint_terrain1=.46)
        self.rows = [dict(entity="0001", values=self.values)]
        self.report = dict(build="25480438", environment=dict(source="main_world_shading_environment",
                           components=dict(asset_color_grading=self.rows)))

    def test_lut_matches_original_shader(self):
        # D3D11 WARP dispatch of the build_asset_color_grading_lut compute
        # program from 25480438, 0x27b2a9c61c3d46b7. Check row order too.
        expected = [[.04194010049, 1.736314297, -.924993217],
                    [-.155696437, .939936161, 1.170364738],
                    [.313406318, -1.079050064, .553228557],
                    [-.007969501, -.063756011, -.031878006]]
        grades = mesh_grades(self.report)
        self.assertEqual(list(grades), [1])
        np.testing.assert_allclose(grades[1], expected, atol=5e-6)

    def test_separate_scalar_does_not_replace_hue_or_scale_the_lut(self):
        # WARP dispatch of build 25480438's LUT shader using its reflected
        # c0 layout: RGB, hue, saturation, value, contrast and midpoint.
        self.values.update(asset_grade_color_terrain1=[1, .313237995, .313237995, 1.5],
                           asset_grade_hue_terrain1=-.16, asset_grade_saturation_terrain1=.75,
                           asset_grade_value_terrain1=1.06, asset_grade_contrast_terrain1=1.15,
                           asset_grade_contrast_midpoint_terrain1=.5)
        expected = [[.650531292, -.0892790556, .1899239421],
                    [.767455399, .2542433739, -.03880675882],
                    [-.1989869177, .2168727517, .230719924],
                    [-.03974999115, -.0124512082, -.0124512082]]
        for scalar in (0., .5, 1., 1.5, 2., 10.):
            self.values["asset_grade_color_terrain1"][3] = scalar
            np.testing.assert_allclose(mesh_grades(self.report)[1], expected, atol=5e-6)
            self.assertEqual(self.values["asset_grade_color_terrain1"][3], scalar)

    def test_non_unit_scalar_across_terrain_and_foliage(self):
        sliders = {k.removesuffix("terrain1"): v for k, v in self.values.items()
                   if k.endswith("_terrain1") and "color" not in k}
        for name, color in (("terrain1", [1, .313238, .313238, 1.5]),
                            ("terrain3", [1, 1, 1, 2]),
                            ("moss", [1, .31113943, .31113943, 1.5])):
            self.values.update({prefix + name: v for prefix, v in sliders.items()})
            self.values["asset_grade_color_" + name] = color
        shading = dict(grading_group_id=5, grading_group_id_secondary_color=1, grading_group_id_masked_details=20)
        self.report.update(terrain_materials={"1": dict(verified=True, shading=shading)},
                           terrain_blend={"enabled": True}, terrain_shading={})
        layer = dict(slot=1, blend_mode=1, tiling_verified=True)
        terrain_grades({"layers": [layer]}, self.report)
        grades = mesh_grades(self.report)
        self.assertEqual(layer["color_grade"], [grades[5], grades[1], grades[20]])
        foliage = {}
        bind_grade(foliage, grades, {"grading_group_id": [20]})
        self.assertEqual(foliage["color_grade"], [grades[20]])
        generated = dict(self.report, environment=dict(self.report["environment"],
                         source="planet_settings", asset_grading_entity="0x0000000000000001"))
        self.assertEqual(mesh_grades(generated), grades)

    def test_unsupported_or_ambiguous_inputs(self):
        self.assertFalse(mesh_grades(dict(self.report, build="next")))
        self.assertFalse(mesh_grades(dict(self.report, environment=dict(self.report["environment"],
                                                                       source="planet_settings"))))
        for value in (False, 1, None):
            self.values["asset_grade_enabled"] = value
            self.assertFalse(mesh_grades(self.report))
        self.values["asset_grade_enabled"] = True
        for value in ([1]*3, [1, 1, 1, -1], [1, 1, 1, True], [1, 1, 1, float("inf")],
                      [1, 1.5, 1, 1], [1, float("nan"), 1, 1], None):
            self.assertIsNone(matrix(dict(self.values, asset_grade_color_terrain1=value), 1))
        for value in (None, float("inf"), True, -.01, 2.1):
            self.assertIsNone(matrix(dict(self.values, asset_grade_saturation_terrain1=value), 1))
        self.rows.append(dict(self.rows[0]))
        self.assertFalse(mesh_grades(self.report))

    def test_group_zero_bypasses_and_unresolved_groups_skip_entire_blend(self):
        grades = mesh_grades(self.report)
        rec = {}
        for v in (None, 1, [True], [1.5], [1, 0], [2], [-1], [26]):
            bind_grade(rec, grades, {"grading_group_id": [1], "other": v}, "other")
            self.assertFalse(rec)
        bind_grade(rec, grades, {"grading_group_id": [0]})
        self.assertFalse(rec)
        bind_grade(rec, grades, {"grading_group_id": [1.], "other": [0]}, "other")
        self.assertEqual(rec["color_grade"], [grades[1], []])
        self.assertEqual(rec["asset_grade_groups"], [1, 0])

    def test_terrain_uses_complete_verified_triplets_only(self):
        layers = [dict(slot=i, blend_mode=m, tiling_verified=True) for i, m in enumerate((0, 1, 2, 1), 1)]
        shading = dict(grading_group_id=1, grading_group_id_secondary_color=0, grading_group_id_masked_details=1)
        materials = {str(i): dict(verified=i!=2, shading=shading.copy()) for i in range(1,5)}
        del materials["4"]["shading"]["grading_group_id_masked_details"]
        self.report.update(terrain_materials=materials, terrain_blend={"enabled": True}, terrain_shading={})
        terrain_grades({"layers": layers}, self.report)
        transform = matrix(self.values, 1)
        self.assertEqual(layers[0]["color_grade"], [transform, [], transform])
        self.assertFalse(any("color_grade" in layer for layer in layers[1:]))
        self.assertEqual(self.report["terrain_shading"]["asset_grade_groups"], {"1": [1, 0, 1]})

    def test_rock_uses_mission_override_before_hashing_material(self):
        source = "0x1234567890123456"
        extra = dict(filediver_material_name=source, triplanar_detail_albedo=0, triplanar_detail_data=1,
                     detail_mask_=2, base_normal_ao_dirt=3, grading_group_id=[0], grading_secondary_group_id=[0])
        model = Model.__new__(Model)
        model.path = Path("rock.unit.glb")
        model.doc = dict(materials=[dict(extras=extra)], textures=[dict(source=i) for i in range(4)],
                         images=[dict(name="0x97d390d15d499b0c"), dict(name="0xcdf23c25ccab7a90")])
        model.texture = Mock(return_value="texture.png")
        override = dict(grading_group_id=[1], grading_secondary_group_id=[0])
        rocks = dict(params={}, material_arrays=lambda _: dict(albedo=["a"]*3, normal=["n"]*3))
        grades = mesh_grades(self.report)
        self.assertNotIn("color_grade", model.material(0, None, rocks, grades=grades)["rock"])
        rocks["params"][source] = override
        base = model.material(0, None, rocks)
        graded = model.material(0, None, rocks, grades=grades)
        self.assertEqual(graded["rock"]["color_grade"], [grades[1], []])
        self.assertNotEqual(base["key"], graded["key"])
        self.assertEqual(base["albedo"], graded["albedo"])

    def test_speedtree_bush_trunk_uses_separate_group(self):
        grades = mesh_grades(self.report)
        model = Mock()
        model._read_image.return_value = np.array([[[20, 10, 255]]], dtype="u1")
        with TemporaryDirectory() as tmp:
            for name, ids in (("0x1fa306b6eec6f68f", [1, 0]), ("0xc0805d208adddec5", [1]),
                              ("0xa475eab91492a3eb", [1]), ("unknown", None)):
                rec = dict(ao=True, orm="raw", normal="raw", two_sided=True)
                extra = dict(tex1=0, tex2=1, filediver_material_name=name,
                             grading_group_id=[1], grading_group_id_trunk=[0])
                apply_speedtree(model, rec, extra, Path(tmp), grades=grades)
                self.assertEqual(rec.get("asset_grade_groups"), ids)
