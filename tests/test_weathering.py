"""Interchange tests for the joint F9 / planet material path."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from glb import Model
from planet_materials import PlanetMaterials
from weathering import Weathering, bind_bark, bind_surface, summarize
from weathering_environment import _FIELDS, environment_resources, prepare_environment
from weathering_resources import WeatheringResources
from terrain_materials import _resource


def climate():
    return dict(covering_albedo="coat.png", covering_normal="nar.png", weathering_data_mask="mask.png",
                coverage_amount=.6, coverage_power=3, coverage_thickness=1, weathering_tile=.25,
                weathering_grading_index=1, dirt_color=[.1, .2, .3], dirt_power=4, dirt_globalroughness=.25,
                dirt_roughness=1, dirt_amount=1, dirt_detailing=.25)


def surface():
    return dict(weathering_variant=[1], weathering_coverage=[.5], weathering_dynamic_tiling=[1],
                weathering_masking=[.2], dirt_gradient_min=[-2], dirt_gradient_max=[8],
                dirt_ao_coverage=[1], dirt_detail_masking=[.5], dirt_global_amount=[.5])


class WeatheringTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.grades = {i: [[float(i)]*3]*4 for i in (1, 4, 8, 9, 10, 14)}

    def test_global_dirt_and_cover_are_separate(self):
        rec = {}
        self.assertEqual(bind_surface(rec, surface(), climate(), self.grades), "bound")
        self.assertEqual(rec["weathering"]["cover"]["color_grade"], [self.grades[1]])
        self.assertEqual(rec["weathering"]["dirt"]["low"], -2)
        for key in ("coverage_amount", "coverage_power", "covering_normal"):
            rec = {}
            status = bind_surface(rec, surface(), climate() | {key: 0}, self.grades)
            self.assertEqual(status, "dirt_only")
            self.assertNotIn("cover", rec["weathering"])
        rec = {}
        self.assertEqual(bind_surface(rec, surface(), climate() | {"weathering_data_mask": None}, {}), "bound")
        self.assertNotIn("dirt", rec["weathering"])
        self.assertTrue(rec["weathering"]["cover"]["grade_unavailable"])
        self.assertEqual(bind_surface({}, surface(), {}, self.grades), "no_environment")
        rec = {}
        self.assertEqual(bind_surface(rec, surface(), dict(material_wetness=.4), {}), "wet_only")
        self.assertEqual(rec["weathering"]["wetness"], .4)

    def test_f9_road_redirects_are_visible_before_terrain_resolution(self):
        import export_scene
        projectors = ["moor_planet_generic_projector", "moor_planet_specific_projector"]
        terrain = dict(width=2, height=2, material_width=2, material_height=2, zone_width=2,
                       zone_height=2, projectors=projectors, scatter_count=0,
                       projector_overrides=["bots_enemy_faction_projector"])
        path = self.folder / "terrain.json"
        path.write_text(json.dumps(terrain))
        for name, count in (("height.u16", 8), ("material.u32", 16), ("zone.u32", 16), ("scatter.bin", 0)):
            (self.folder / name).write_bytes(bytes(count))
        original = "0xc6c40f9375c9148a"
        report = dict(build="25480438")
        resources = WeatheringResources(self.folder, report)
        self.assertEqual(resources.biome, "moor")
        with (patch("terrain_materials.resolve_terrain", return_value={}) as resolver,
              patch("export_scene.prepare_blend"), patch("export_scene.plan_arrays")):
            export_scene.ground({}, self.folder, self.folder, dict(game=self.folder, filediver=self.folder),
                                report, resources=resources)
        selected = resolver.call_args.args[1]
        self.assertEqual(selected["resource_overrides"]["material"][original], "0xb06a53b620263dd1")
        self.assertEqual(json.loads(path.read_bytes()), terrain)

    def test_confirmed_arctic_projector_works_with_an_unrelated_scenario_override(self):
        from snow_resources import _snow_biome
        arctic = ["arctic_planet_specific_projector"]
        terrain = dict(projector_overrides=["super_earth_city_scenario_projector"])
        self.assertTrue(_snow_biome(terrain | {"projectors": arctic}))
        self.assertTrue(_snow_biome(terrain, arctic))
        self.assertFalse(_snow_biome(terrain | {"projector_overrides": ["moor_planet_specific_projector"]}, arctic))

    def test_seed_selects_base_array_without_species_on_shared_projector(self):
        from rock_materials import binding
        table = json.loads((Path(__file__).resolve().parents[1] / "rock_overrides.json").read_bytes())
        row = table["planets"]["coniferous"]
        keys = table["source"]["placeholders"]
        resources = SimpleNamespace(origin="f9_seed", biome="coniferous", textures={v: row[k] for k,v in keys.items()})
        (self.folder / "terrain.json").write_text(json.dumps(dict(projectors=[row["specific"]])))
        self.assertEqual(binding({}, table["planets"], self.folder, resources=resources), ("coniferous", row))

    def test_missing_catalogue_keeps_base_material(self):
        report = {}
        with patch("weathering_resources._data", side_effect=FileNotFoundError("weathering_resources.json")):
            resources = WeatheringResources(self.folder, report)
        self.assertEqual(resources.origin, "catalogue_unavailable")
        self.assertIn("weathering_redirect_error", report)
        self.assertIsNone(resources.resolve("0x6509e3958ec7efe1", {}, {})["family"])

    def test_f9_reads_dirt_with_no_zero_coverage_substitution(self):
        name, template, fields = _FIELDS
        props = [dict(key="0x8e63db56", type=3, value=template)]
        params = dict(climate(), coverage_amount=0, dirt_color=[.1, .2, .3, 1])
        for key, value in params.items():
            if key == "dirt_color":
                props.append(dict(key=hex(fields[key][1]), type=2, value=value[3]))
                value = value[:3]
            kind = 4 if isinstance(value, list) else 3 if isinstance(value, str) else 2
            props.append(dict(key=hex(fields[key][0]), type=kind, value=value))
        c = dict(entity=4, template=template, properties=props, component_hash=_resource(name)[:10])
        path = self.folder / "environment.json"
        path.write_text(json.dumps(dict(status="ok", version=1, components=[c])))
        report = dict(environment={})
        prepare_environment(self.folder, {}, report, False)
        redirect = {_resource("nar.png"): "0x123456789abcdef0"}
        with patch("weathering_environment.texture_files", return_value={redirect[_resource("nar.png")]: "bound.png"}):
            weather = environment_resources(report, redirect, {}, self.folder)
        self.assertEqual(weather["coverage_amount"], 0)
        self.assertEqual(weather["covering_normal"], "bound.png")
        self.assertEqual(weather["dirt_color"], [.1, .2, .3])
        path.write_text(json.dumps(dict(status="ok", version=1, components=[c, c])))
        report = dict(environment={})
        prepare_environment(self.folder, {}, report, False)
        self.assertEqual(environment_resources(report, {}, {}, self.folder), {})

    def test_bark_resolves_material_before_reading_source_amount_and_rekeys(self):
        original = "0x406e9360b6432ff0"
        slot = dict(name="tree", extras=dict(filediver_material_name=original, weathering_amount=[0]))
        model = Model.__new__(Model)
        model.doc = dict(materials=[slot])
        model.path = self.folder / "mock.unit.glb"
        resources = WeatheringResources(self.folder, dict(rock_binding=dict(planet="deciduous")))
        resolved = resources.resolve(original, slot["extras"], {})
        target = resolved["material"]
        self.assertNotEqual(original, target)
        images = {v: k+".png" for k, v in resolved["samplers"].items()}
        with patch("weathering.glb_header", return_value=model.doc), patch("weathering.texture_files", return_value=images):
            wx = Weathering(resources, [model.path], {}, self.folder, {}, {}, None, None)
        kwargs = dict(grades=self.grades, weathering=wx)
        direct = model.material(0, self.folder, **kwargs)
        alternate = Model.__new__(Model)
        alternate.doc = dict(materials=[dict(name="other", extras=dict(filediver_material_name=target))])
        planet = PlanetMaterials({original: target}, {}, {target: alternate}, {})
        generated = planet.material(model, 0, self.folder, None, "unit", **kwargs)
        self.assertEqual(direct["weathering"], generated["weathering"])
        self.assertEqual(generated["weathering_info"]["source"], original)
        self.assertEqual(generated["weathering"]["amount"], .9)
        self.assertIn("color_grade", generated["weathering"])
        self.assertEqual(slot["extras"]["weathering_amount"], [0])
        self.assertEqual(direct["key"], model.material(0, self.folder, **kwargs)["key"])
        self.assertNotEqual(direct["key"], model.material(0, self.folder)["key"])
        self.assertEqual(bind_bark({}, slot["extras"], {}, self.grades), "zero_amount")
        self.assertEqual(bind_bark({}, resolved["params"], {}, self.grades), "missing_textures")

    def test_rock_without_rock_override_marker_uses_local_and_logs_missing_grade(self):
        key = "0x6509e3958ec7efe1"
        resources = WeatheringResources(self.folder, dict(rock_binding=dict(planet="moor_tundra")))
        slot = dict(filediver_material_name=key)
        doc = dict(materials=[dict(extras=slot)])
        images = {v: k+".png" for k, v in resources.resolve(key, {}, {})["samplers"].items()}
        with patch("weathering.glb_header", return_value=doc), patch("weathering.texture_files", return_value=images):
            wx = Weathering(resources, ["rock.glb"], {}, self.folder, {}, {"coverage_amount": 0}, None, None)
        rec = dict(rock={})
        wx.bind(rec, slot, {})
        self.assertEqual(rec["rock"]["cover"]["coverage"], .25)
        self.assertEqual(rec["weathering_info"]["material"], "0x93dd476d472ae97f")
        report = {}
        summarize([rec], report)
        self.assertEqual(report["weathered_slots"], 1)
        self.assertEqual(report["weathering"]["unavailable_grading_groups"], [1])
        self.assertEqual(report["weathering"]["families"]["rock"]["positive_local"], 1)

    def test_dummy_environment_cannot_paint_an_entire_ecosystem(self):
        values = dict(climate(), covering_albedo="content/art_shared/textures/dummy_weathering_albedo_graded",
                      covering_normal="content/art_shared/textures/dummy_weathering_nar",
                      weathering_data_mask="content/art_shared/textures/dummy_weathering_dirtdata")
        env = dict(components=dict(weathering_resources=[dict(entity=12, values=values)]))
        weather = environment_resources(dict(environment=env), {}, {}, self.folder)
        self.assertNotIn("covering_albedo", weather)
        rec = {}
        self.assertEqual(bind_surface(rec, surface(), weather, {}), "no_environment_maps")
        self.assertNotIn("weathering", rec)
