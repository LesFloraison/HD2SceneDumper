import json
from pathlib import Path
import unittest

from arctic_weather import bind_cover
from rock_weathering import bind_rock


TABLE = json.loads((Path(__file__).resolve().parents[1] / "rock_params.json").read_bytes())
MAPS = dict(weathering_albedo="cover.png", weathering_nar="nar.png")
SNOW = dict(shader={}, pnrb=list("abcd"), glints="glints.png", zone="zone.png")


class RockWeatheringTests(unittest.TestCase):
    def setUp(self):
        self.params = TABLE["moor_tundra"]["0x6509e3958ec7efe1"]

    def test_rock_and_cover_receive_distinct_final_grades(self):
        grades = {i: [[float(i)] * 3 for _ in range(4)] for i in (1, 4, 9, 10)}
        data = {}
        self.assertEqual(bind_rock(data, self.params, MAPS, grades, None), "bound")
        self.assertEqual(data["color_grade"], [grades[9], grades[10]])
        cover = data["cover"]
        self.assertEqual(cover["color_grade"], [grades[1]])
        self.assertEqual(cover["grading_group_id"], 1)
        self.assertEqual(cover["albedo"], MAPS["weathering_albedo"])
        self.assertEqual(cover["nar"], MAPS["weathering_nar"])
        self.assertEqual(cover["height"], 4.9)
        self.assertEqual(cover["dirt"]["weathering_on_dirt_amount"], .5)
        for group in (0, 4, 7):
            out = {}
            bind_rock(out, dict(self.params, grading_group_id_weathering=[group]), MAPS, grades, None)
            if group == 4:
                self.assertEqual(out["cover"]["color_grade"], [grades[4]])
            else:
                self.assertNotIn("color_grade", out["cover"])

    def test_zone_requires_green_and_does_not_replace_local_coverage(self):
        params = dict(self.params, weathering_coverage=[0], weathering_coverage_multiplier=[1.097])
        zone = dict(path="zone.png", channels=["g"], inferred=True)
        data = {}
        bind_rock(data, params, MAPS, None, zone)
        self.assertEqual(data["cover"]["zone"], "zone.png")
        self.assertTrue(data["cover"]["zone_inferred"])
        self.assertEqual(data["cover"]["coverage"], 0)
        self.assertEqual(data["cover"]["coverage_multiplier"], 1.097)
        for invalid in (None, {}, dict(zone, channels=["r", "a"]), dict(zone, path=None)):
            other = {}
            bind_rock(other, params, MAPS, None, invalid)
            self.assertNotIn("zone", other["cover"])

    def test_fallbacks_preserve_base_and_snow(self):
        for bad in (None, {}, dict(MAPS, weathering_nar=""), dict(MAPS, weathering_albedo=42)):
            data = {}
            self.assertEqual(bind_rock(data, self.params, bad, {}, None), "missing_textures")
            self.assertNotIn("cover", data)
            self.assertIn("dirt", data)
        snow = {"cover": {"pnrb": "snow.png"}}
        self.assertEqual(bind_rock(snow, self.params, MAPS, {}, None), "snow")
        self.assertEqual(snow, {"cover": {"pnrb": "snow.png"}})
        for variant in ([1], [2], [False], [], None):
            data = {}
            bind_rock(data, dict(self.params, weathering_variant=variant), MAPS, {}, None)
            self.assertFalse(data)
        for change in (dict(weathering_ao_amount=[float("nan")]), dict(weathering_height=[]),
                       dict(weathering_tiling=[0]), dict(weathering_normal_mult=[False])):
            data = {}
            self.assertEqual(bind_rock(data, self.params | change, MAPS, {}, None), "invalid_parameters")
            self.assertFalse(data)
        data = {}
        bind_rock(data, dict(self.params, dirt_color=[0, 1]), MAPS, {}, None)
        self.assertNotIn("dirt", data["cover"])

    def test_entire_ordinary_table_including_zero_thickness_and_signed_gradients(self):
        count = zero_thickness = signed = 0
        for biome, materials in TABLE.items():
            for key, params in materials.items():
                data = {}
                result = bind_rock(data, params, MAPS, {}, None)
                if params.get("weathering_variant") == [1]:
                    self.assertEqual(result, "snow")
                    self.assertFalse(data)
                    continue
                with self.subTest(biome=biome, material=key):
                    self.assertEqual(result, "bound")
                    cover = data["cover"]
                    self.assertEqual(cover["coverage"], params["weathering_coverage"][0])
                    self.assertEqual(cover["thickness"], params["weathering_thickness"][0])
                    self.assertEqual(cover["normal_mult"], params["weathering_normal_mult"][0])
                    self.assertEqual(cover["dirt"]["top_dirt_value"], params["top_dirt_value"][0])
                    count += 1
                    zero_thickness += cover["thickness"] == 0
                    signed += cover["dirt"]["gradient_dirt_minheight"] < 0
        self.assertGreaterEqual(count, 913)
        self.assertGreaterEqual(zero_thickness, 212)
        self.assertGreater(signed, 0)

    def test_snow_height_fade_dirt_gradient_and_tint_match_all_overrides(self):
        rows = faded = tinted = nonneutral = 0
        for biome, materials in TABLE.items():
            for key, params in materials.items():
                if params["weathering_variant"] != [1]:
                    continue
                with self.subTest(biome=biome, material=key):
                    data = {}
                    bind_cover(data, params, SNOW)
                    cover = data["cover"]
                    rows += 1
                    self.assertEqual(cover["pnrb"], SNOW["pnrb"][params["snow_index0"][0]])
                    self.assertEqual(cover["height"], params["weathering_height"][0])
                    self.assertEqual(cover["height_curve"], params["weathering_height_curve"][0])
                    faded += cover["height"] <= 99.9
                    dirt = cover["dirt"]
                    for field in ("bottom_dirt_value", "top_dirt_value", "gradient_dirt_minheight",
                                  "gradient_dirt_maxheight", "dirt_metallic"):
                        self.assertEqual(dirt[field], params[field][0])
                    nonneutral += any(dirt[k] for k in ("bottom_dirt_value", "top_dirt_value", "dirt_metallic"))
                    if params["bottom_color_tint"] != [1, 1, 1] or params["top_color_tint"] != [1, 1, 1]:
                        tinted += 1
                        self.assertEqual(cover["height_tint"], dict(
                            bottom=params["bottom_color_tint"], top=params["top_color_tint"],
                            distance=params["up_fade_distance"][0], curve=params["up_fade_curve"][0]))
                    else:
                        self.assertNotIn("height_tint", cover)
        self.assertEqual((rows, faded, tinted, nonneutral), (273, 56, 4, 8))

    def test_snow_optional_terms_do_not_erase_other_layers(self):
        params = TABLE["cyberstan"]["0x3f4e82b7ebb1468a"]
        for invalid, absent, kept in (
                (dict(weathering_height_curve=[]), "height", "height_tint"),
                (dict(bottom_color_tint=[1, float("nan"), 0]), "height_tint", "dirt"),
                (dict(gradient_dirt_minheight=[True]), "dirt", "height_tint")):
            data = {}
            bind_cover(data, params | invalid, SNOW)
            self.assertNotIn(absent, data["cover"])
            self.assertIn(kept, data["cover"])
            self.assertEqual(data["cover"]["pnrb"], "d")
