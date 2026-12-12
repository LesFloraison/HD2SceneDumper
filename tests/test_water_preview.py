import math
import unittest
from unittest.mock import patch

import numpy as np

import water_preview as wp


class WaterPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tints = dict(water_shallow_tint=[.5, .35, .08, 1.],
                          water_deep_tint=[.1, .02, .003, 1.], water_opacity=.65)

    def test_shallow_tint_is_the_target_at_reference_depth(self):
        optical = wp.optical_preview(self.tints)
        self.assertEqual(optical["reference_depth_cm"], 100.)
        scatter = np.array(optical["scatter"])
        absorb = np.array(optical["absorb"])
        self.assertTrue(np.all(scatter > 0) and np.all(absorb > 0))
        np.testing.assert_allclose(np.exp(-(scatter + absorb)*100.), self.tints["water_shallow_tint"][:3])

    def test_local_water_changes_only_verified_material_binding(self):
        base = "SM_unit_706528f935cde9e3"
        mat = dict(name="water_mat 0xce2befb49cf24c0a", source="constant", key="white")
        item = dict(key=base, parts=["Circle"], materials=[mat], instances="original.transforms")
        evidence = dict(assets=[base], unit_ids=[7, 9])
        job = dict(assets=[item], unit_components={base: evidence})
        report = dict(water={}, approximated_materials=[[base, mat["name"], "constant"]])
        wp.bind_local_water(job, report)
        self.assertEqual(mat["key"], "white")
        job["water"] = dict(level_m=-4.5)
        wp.bind_local_water(job, report)
        self.assertEqual(mat["key"], "white")
        evidence["display_parts"] = ["0xcb22a1ad"]
        wp.bind_local_water(job, report)
        self.assertEqual(mat["key"], "M_WaterPreview")
        self.assertEqual(report["water"]["local_ponds"]["units"], [7, 9])
        self.assertEqual(report["approximated_materials"][0][2], "local_water")
        self.assertEqual(item["instances"], "original.transforms")

    @patch("water_preview.wave_texture", return_value="wave.png")
    @patch("water_preview.resolve_water_material", return_value=None)
    @patch("water_preview.resolve_water")
    def test_pond_can_use_water_material_without_an_ocean(self, resolve, asset, waves):
        key = "SM_unit_706528f935cde9e3"
        mat = dict(name="water_mat 0xce2befb49cf24c0a", source="constant", key="white")
        row = dict(key=key, parts=["Circle"], materials=[mat])
        info = dict(display_parts=["0xcb22a1ad"], assets=[key], unit_ids=[9])
        job = dict(assets=[row], unit_components={key: info})
        report = dict(approximated_materials=[])
        data = dict(level_m=-39., vista_m=-39., preview_recommended=False)
        for enabled in (False, None, True):
            resolve.return_value = dict(data, enabled=enabled)
            wp.prepare_water({}, None, {}, None, job, report)
            wp.bind_local_water(job, report)
            self.assertNotIn("water", job)
            self.assertFalse(report["water"]["imported"])
            if not enabled:
                self.assertNotIn("local_water_material", job)
                self.assertEqual(mat["key"], "white")
        self.assertEqual(job["local_water_material"], dict(waves="wave.png", asset=key))
        self.assertEqual(mat["source"], "local_water")
        self.assertEqual(report["water"]["method"], "pond_only_preview")

    def test_skip_impossible_input_and_bound_hdr(self):
        for invalid in [dict(water_opacity=math.nan), dict(water_shallow_tint=[1.]),
                        dict(water_deep_tint=[.2, -1., .2]), dict(water_deep_tint=[math.inf]*3)]:
            self.assertEqual(wp.optical_preview(self.tints | invalid), {})
        optical = wp.optical_preview(dict(water_deep_tint=[0., 1., 10.],
                                          water_shallow_tint=[1., 10., 0.], water_opacity=0.))
        for v in optical["absorb"] + optical["scatter"]:
            self.assertTrue(math.isfinite(v) and v >= 0.)

    def test_circular_and_rectangular_ponds_share_the_water_material(self):
        job = dict(assets=[], unit_components={}, water=dict(mesh={}))
        report = dict(water={}, approximated_materials=[])
        for i, (base, helper, shape) in enumerate([
                ("SM_unit_706528f935cde9e3", "0xcb22a1ad", "Circle"),
                ("SM_unit_9894214b0a055659", "0xc48cc50a", "Plane")]):
            mat = dict(name="water_mat 0xce2befb49cf24c0a", source="constant", key="white")
            job["assets"].append(dict(key=base, parts=[shape], materials=[mat]))
            job["unit_components"][base] = dict(display_parts=[helper], assets=[base], unit_ids=[19+i])
        wp.bind_local_water(job, report)
        self.assertEqual(report["water"]["local_ponds"]["units"], [19, 20])
        self.assertEqual([row["materials"][0]["key"] for row in job["assets"]], ["M_WaterPreview"]*2)

    @patch("water_preview.wave_texture", return_value=None)
    @patch("water_preview.resolve_water_material")
    @patch("water_preview.resolve_water")
    def test_only_use_single_live_layer_at_the_correct_level(self, resolve, asset, waves):
        asset.return_value = dict(self.tints, entity="planet", water_opacity=1.)
        for level, enabled, copies, expected in [(-4.5, True, 1, 537), (-4.5, True, 2, "planet"),
                                                 (-4.5, False, 1, "planet"), (-3., True, 1, "planet")]:
            with self.subTest(level=level, enabled=enabled, copies=copies):
                resolve.return_value = dict(enabled=True, level_m=-4.5, vista_m=None, preview_recommended=True)
                live = dict(entity=537, values=dict(self.tints, water_z_height=level, water_enabled=enabled))
                report = dict(environment=dict(components=dict(water_surface=[live]*copies)))
                job = {}
                wp.prepare_water({}, None, {}, None, job, report)
                water = report["water"]
                self.assertEqual(water["surface_parameters"]["entity"], expected)
                self.assertFalse(water["optics_verified"])
                self.assertEqual(water["preview_coefficients"], job["water"]["coefficients"])
                if expected == 537:
                    self.assertTrue(water["asset_tints_match"])
