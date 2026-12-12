import json
import math
from pathlib import Path
import tempfile
import unittest

from environment_settings import _BINDINGS, _DYNAMIC_EXTRA, resolve_environment
from lighting import resolve_sun
from terrain_materials import _resource


def prop(key, value):
    kind = {str: 3, list: 4, bool: 1, float: 2, int: 2}[type(value)]
    return dict(key="0x" + key, type=kind, value=value)


def component(name, template, entity, *props):
    return dict(entity=entity, template=template, component_hash=_resource(name)[:10],
                properties=[prop("8e63db56", template), *props])


class EnvironmentSettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "environment.json"
        self.axis = [0., -.8, -.6]
        self.radius = math.asin(30 / 1000) * 1000
        self.tod = component("Time Of Day Settings", "rendering/components/time_of_day_utility", 533,
                             prop("c708aa58", self.axis), prop("c731ae19", self.axis),
                             prop("ed74c69c", [61., 46., 34.]), prop("9c419f17", .7),
                             prop("6e06bf4d", [61., 46., 34.]), prop("1f33e6c6", 1.),
                             prop("e2b25742", self.radius))
        self.scene = dict(build=25480438, units=[
            dict(id=12, hash="0x6c86c7947576caf8", level=0,
                 pose=[1, 0, 0, 0, *self.axis, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
            dict(id=16, hash="0xe6beed40eb8deb78", level=0,
                 pose=[30, 0, 0, 0, 0, 30, 0, 0, 0, 0, 30, 0, 0, 800, 600, 1])])
        self.sun = resolve_sun(self.scene)

    def decode(self, *parts):
        snapshot = dict(version=1, status="ok", source="main_world_shading_environment",
                        component_count=len(parts), components=parts)
        self.path.write_text(json.dumps(snapshot))
        (self.root / "scene.json").write_text(json.dumps(self.scene))
        result = resolve_environment(self.root, self.sun)
        json.dumps(result, allow_nan=False)
        return result

    def test_hdr_sun_and_radius_in_milliradians(self):
        result = self.decode(self.tod)
        self.assertEqual(result["sun_color_linear"], [61., 46., 34.])
        self.assertTrue(result["sun_evidence"]["matches_atmosphere_rgb"])
        self.assertFalse(result["absolute_photometry_verified"])
        self.assertAlmostEqual(result["sun_angular_diameter_degrees"], 2*math.degrees(math.asin(.03)))
        self.assertEqual(result["mappings"]["time_of_day_utility"]["mapping_resource"], "0x05fe92dab719956c")
        values = result["components"]["time_of_day_utility"][0]["values"]
        self.assertEqual(values["sun_light_color"], [61., 46., 34., .7])
        self.assertEqual(values["sun_light_direction"], self.axis)

    def test_crosscheck_failures_preserve_original_fields(self):
        self.sun["sun_direction"] = [0., -.8, -.6]
        result = self.decode(self.tod)
        self.assertNotIn("sun_color_linear", result)
        self.assertNotIn("sun_angular_diameter_degrees", result)
        self.assertFalse(result["sun_evidence"]["direction_verified"])
        self.assertIn("time_of_day_utility", result["components"])
        self.sun = resolve_sun(self.scene)
        self.assertNotIn("sun_color_linear", self.decode(self.tod, self.tod))
        self.sun["direction_source"] = "preview"
        self.assertNotIn("sun_color_linear", self.decode(self.tod))

    def test_wrong_or_anisotropic_disc_does_not_supply_an_angle(self):
        pose = self.scene["units"][1]["pose"]
        pose[0] *= 2
        self.assertNotIn("sun_angular_diameter_degrees", self.decode(self.tod))
        pose[5] = pose[10] = 60
        result = self.decode(self.tod)
        self.assertNotIn("sun_angular_diameter_degrees", result)
        self.assertIn("sun_color_linear", result)

    def test_fog_uses_mapping_order_and_separates_entities(self):
        prefix = "core/stingray_renderer/shading_environment_components/"
        fog = component("Fog", prefix + "fog", 537,
                        prop("88ba5089", 1), prop("42411d3e", 104), prop("17dc6f01", 150),
                        prop("81836beb", True))
        other = component("Fog", prefix + "fog", 36, prop("81836beb", False))
        atmosphere = component("Atmosphere", prefix + "atmosphere", 537,
                               prop("42951e83", [5.5, 15.5, 25]), prop("44c65427", 2000),
                               prop("8c9866b1", .6), prop("af664c1e", 10),
                               prop("81836beb", False))
        result = self.decode(other, fog, atmosphere)
        self.assertFalse(result["blend_weights_verified"])
        self.assertFalse(result["final_render_verified"])
        first, second = result["components"]["fog"]
        self.assertEqual(first, dict(entity=36, values={"fog_enabled": False}))
        self.assertEqual(second["values"]["fog_parameters"], [150, 104, 1])
        sky = result["components"]["atmosphere"][0]["values"]
        self.assertEqual(sky["rayleigh_beta"], [5.5, 15.5, 25])
        self.assertEqual(sky["mie_height"], 2000)
        self.assertNotIn("fog_enabled", sky)
        self.assertEqual(result["fog_blend"], "unknown")
        scattering = result["components"]["atmosphere"][0]["scattering"]
        self.assertEqual(scattering["rayleigh_per_km"], [.0055, .0155, .025])
        self.assertEqual(scattering["mie_per_km"], .01)
        self.assertEqual(scattering["mie_height_km"], 2)

    def test_height_fog_integral_matches_ue_centimetre_units(self):
        fog = component("Fog", "core/stingray_renderer/shading_environment_components/fog", 537,
                        prop("17dc6f01", 150), prop("42411d3e", 103.972054), prop("88ba5089", 1))
        result = self.decode(fog)
        self.assertEqual(result["shader_evidence"]["fog"], "0xfc3d39a0736fe206")
        self.assertEqual(result["shader_evidence"]["atmosphere"], "0xf8dae03a38458015")
        converted = result["components"]["fog"][0]["height_fog_ue"]
        falloff = converted["height_falloff"] / 1000
        for height, distance, slope in ((0, 250, .6), (12, 160, -.21), (80, 400, 0.)):
            source = math.exp(-(height + 103.972054) / 150)
            source *= (1 - math.exp(-distance * slope / 150)) / slope if slope else distance/150
            start = converted["density"] / 1000 * 2**(-falloff*height*100)
            x = falloff * distance * 100 * slope
            ue = start * distance * 100 * ((1-2**(-x))/x if x else math.log(2))
            self.assertAlmostEqual(math.exp(-source), 2**(-ue), places=12)

    def test_weather_reference_requires_coowned_templates_and_matching_color(self):
        color = [.3, .4, .5]
        weather = component("Weather Settings", "rendering/components/weather_settings", 6,
                            prop("651089bc", color), prop("1425d037", 1))
        overrides = {0x81836beb: True, 0x706f4bce: color, 0x9cdae29d: color, 0x17dc6f01: 150}
        rows = []
        for short, extra in _DYNAMIC_EXTRA.items():
            name, path, slots = _BINDINGS[short]
            keys = extra | {k for ids in slots.values() for k in ids}
            properties = [prop(f"{k:08x}", overrides.get(k, 1)) for k in sorted(keys)]
            rows.append(component(name, path, 51, prop("31545b46", name), *properties))
        result = self.decode(weather, *rows)
        self.assertEqual(result["fog_reference_entity"], 51)
        self.assertEqual(result["fog_evidence"]["asset_id"], "0x37f791fa25e6a0a6")
        self.assertEqual(result["fog_evidence"]["matched_property_ids"], 110)
        self.assertFalse(result["fog_evidence"]["final_weight_known"])
        rows[0]["entity"] = 52
        self.assertNotIn("fog_reference_entity", self.decode(weather, *rows))
        rows[0]["entity"] = 51
        weather["properties"][1]["value"] = [0., 0., 0.]
        self.assertNotIn("fog_reference_entity", self.decode(weather, *rows))
        weather["properties"][1]["value"] = color
        rows[-1]["properties"].pop()
        self.assertNotIn("fog_reference_entity", self.decode(weather, *rows))

    def test_missing_malformed_and_duplicate_properties(self):
        self.assertEqual(resolve_environment(self.root, self.sun), {})
        self.path.write_text("[]")
        self.assertEqual(resolve_environment(self.root, self.sun), {})
        self.tod["properties"].append(prop("ed74c69c", [0, 0, 1]))
        self.assertEqual(self.decode(self.tod)["rejected"], 1)
        self.tod["properties"].pop()
        self.tod["properties"][3] = prop("ed74c69c", [float("nan"), 0., 0.])
        self.assertNotIn("sun_color_linear", self.decode(self.tod))
        self.tod["properties"].pop(3)
        self.assertNotIn("sun_color_linear", self.decode(self.tod))
        self.tod["component_hash"] = "0x00000000"
        self.assertEqual(self.decode(self.tod)["rejected"], 1)

    def test_confirmed_fog_property_names(self):
        def property_id(name):
            h = (int(_resource(name)[:10], 16) * 0x5bd1e995) & 0xffffffff
            return ((h ^ (h >> 24)) * 0x5bd1e995) & 0xffffffff

        self.assertEqual(property_id("fog_height_offset"), 0x42411d3e)
        self.assertEqual(property_id("fog_density"), 0x88ba5089)
