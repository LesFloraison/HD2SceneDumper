import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from snow_resources import _snow_biome
from snow_zone import _zone_material
from stingray_hash import id_string64
import terrain_materials as tm
import terrain_weathering as wx


class TerrainWeatheringTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name)
        self.out = self.source/"out"
        self.out.mkdir()
        self.mask = self.source/"mask.png"
        Image.new("RGBA", (8, 8), (50, 91, 30, 255)).save(self.mask)
        self.field = dict(file="mask.png", row_zero="+Y", world_extent_m=2048, center_xy_m=[0, 0])
        self.params = dict.fromkeys(wx._PARAMS, .5)
        self.params.update(base_material=tm.COVERING_PROGRAMS[0], snow_mask_texture="0x512decba31f1d048",
                           snow_per_zone_disabling=0, snow_amount=1)
        self.item = dict(shading=self.params, verified=True, shader_material_index=24)
        self.layer = dict(slot=19, blend_mode=1)
        self.ground = dict(layers=[self.layer])
        self.report = dict(build=25480438, terrain_materials={"19": self.item}, terrain_blend={"enabled": True})
        self.weather = dict(covering_albedo=str(self.mask), covering_normal=str(self.mask), weathering_tile=.25,
                            coverage_amount=0, material_wetness=.12)

    def bind(self, masks, snow=None):
        (self.source/"terrain.json").write_text(json.dumps(dict(terrain_weather_masks=masks)))
        with patch.object(wx, "_cache_version", return_value="wx"), patch.object(wx, "__file__", str(self.source/"w.py")), \
                patch.object(wx, "_textures", return_value={"0x512decba31f1d048": str(self.mask)}):
            return wx.prepare_terrain_weathering(self.source, self.out, dict(game="game", filediver="fd"),
                                                  self.report, self.ground, self.weather, snow)

    def test_road_material_retains_separate_texture_and_constant(self):
        data = bytearray(136)
        struct.pack_into("<Q", data, 24, int(tm.COVERING_PROGRAMS[1], 16))
        struct.pack_into("<I", data, 64, 1)
        struct.pack_into("<I", data, 104, 1)
        data.extend(struct.pack("<IQ5If", 0x1e706dd3, 128, 0, 0, id_string64("snow_mask") >> 32, 0, 0, .75))
        shading = tm._material(data)["shading"]
        self.assertEqual(shading["snow_mask_texture"], "0x0000000000000080")
        self.assertEqual(shading["snow_mask"], .75)
        struct.pack_into("<Q", data, 24, 1)
        self.assertNotIn("snow_mask_texture", tm._material(data)["shading"])

    def test_direct_zone_and_road_ignore_platform_threshold(self):
        zone = self.bind(dict(zone=self.field))
        self.assertFalse(zone["inferred"])
        self.assertIn("g", zone["channels"])
        self.assertTrue(Path(zone["path"]).is_file())
        self.assertEqual(self.ground["material_wetness"], .12)
        self.assertEqual(self.layer["weather_cover"]["tile"], .25)
        self.assertEqual(self.report["terrain_weathering"]["masks"]["puddles"]["status"], "unknown")

    def test_incomplete_zone_leaves_road_unchanged_but_not_zone_independent_grass(self):
        self.assertIsNone(self.bind(dict(zone=self.field | dict(world_extent_m=128))))
        self.assertNotIn("weather_cover", self.layer)
        self.assertEqual(self.report["terrain_weathering"]["layers"]["19"]["status"], "missing_zone")
        self.params["snow_per_zone_disabling"] = 1
        self.bind({})
        self.assertIn("weather_cover", self.layer)

    def test_snow_and_dynamic_fields_preserve_local_registration(self):
        self.params.update(base_material=tm.SNOW_BLEND_PROGRAM, snow_index=1, glints="0x91a1cd28100d6a82",
                           use_trample=1)
        snow = dict(shader={}, pnrb=["missing", str(self.mask)], glints=str(self.mask))
        trample = dict(self.field, world_extent_m=128, center_xy_m=[4, 5], min_max_by_material={"24": [.1, .5]})
        self.bind(dict(zone=self.field, terrain_trample=trample, wetness=self.field,
                       puddles=self.field, snow_melt=self.field), snow)
        self.assertTrue(Path(self.layer["weather_cover"]["pnrb"]).exists())
        self.assertNotIn("albedo", self.layer["weather_cover"])
        self.assertEqual(self.layer["trample_range"], [.1, .5])
        self.assertEqual(self.ground["weather_masks"]["terrain_trample"]["center_xy_m"], [4, 5])

    def test_reject_unregistered_or_external_masks(self):
        for field in (dict(row_zero="-Y"), dict(file="../mask.png"), dict(center_xy_m=[float("nan"), 0]),
                      dict(world_extent_m=0)):
            with self.assertRaises(ValueError):
                wx._snapshot_map(self.source, self.out, "puddles", self.field | field)

    def test_zone_program_default_and_route_rejection(self):
        row = bytearray(112)
        struct.pack_into("<QI", row, 0x20, 56, 1)
        struct.pack_into("<QQI", row, 56, 0x41c9f0a8db032eac, 80, 1)
        struct.pack_into("<If", row, 80, 0x4c017a53, .9)
        self.assertEqual(_zone_material(row), (0, "shader_default"))
        struct.pack_into("<If", row, 80, 0xe46c595a, .75)
        self.assertEqual(_zone_material(row), (.75, "snow_weight"))
        struct.pack_into("<Q", row, 56, 0xd647c5d2324ffa47)
        self.assertEqual(_zone_material(row), (0, "shader_default"))
        struct.pack_into("<If", row, 80, 0xa6eacaa5, .75)
        with self.assertRaises(ValueError):
            _zone_material(row)

    def test_snow_controller_cannot_enable_a_non_snow_biome(self):
        self.assertFalse(_snow_biome(dict(biome="moor", asset_grading_entity="0x01")))
        self.assertFalse(_snow_biome(dict(projectors=["arctic_planet_generic_projector",
                                                   "moor_planet_specific_projector"])))
        self.assertTrue(_snow_biome(dict(projectors=["arctic_coldrocky_planet_specific_projector"])))
        self.assertTrue(_snow_biome(dict(biome="cyberstan")))
