import json
import math
from pathlib import Path
import tempfile
import unittest

from environment_settings import _BINDINGS, _DYNAMIC_EXTRA, resolve_environment, resolve_lighting
from lighting import resolve_sun
from scene_lighting import configure_lighting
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

    def write_capture(self, *parts):
        snapshot = dict(version=1, status="ok", source="main_world_shading_environment",
                        component_count=len(parts), components=parts)
        self.path.write_text(json.dumps(snapshot))
        (self.root / "scene.json").write_text(json.dumps(self.scene))

    def decode(self, *parts):
        self.write_capture(*parts)
        result = resolve_environment(self.root, self.sun)
        json.dumps(result, allow_nan=False)
        return result

    def test_generated_uses_own_sky_and_checks_its_light_and_disc(self):
        self.write_capture(self.tod)
        self.scene["source"] = "independent_generation"
        path = self.root / "sky.json"
        sky = dict(version=1, source="planet_settings", time_of_day_resolved=False,
                   atmosphere=dict(mie_beta=21., rayleigh_beta=[6., 12., 25.], mie_height=1100., sky_phase_g=.75))
        path.write_text(json.dumps(sky))
        light, env = resolve_lighting(self.root, self.scene)
        self.assertEqual(light["direction_source"], "preview")
        self.assertNotIn("sun_color_linear", env)
        self.assertEqual(env["components"]["atmosphere"][0]["scattering"]["mie_height_km"], 1.1)
        color = [30., 20., 10., 1.]
        sky.update(time_of_day_resolved=True, sun_light_direction=self.axis, atmosphere_light_direction=self.axis,
                   flare_light_direction=self.axis, sun_angular_size=self.radius, sun_light_color=color,
                   atmosphere_light_color=color)
        fog = dict(fog_enabled=True, fog_parameters=[120., 21., .19], fog_color=[.78, .75, .72, 1.])
        sky["weather"] = dict(time_resolved=True, fog=fog, weather_settings={})
        path.write_text(json.dumps(sky))
        light, env = resolve_lighting(self.root, self.scene)
        self.assertEqual(env["fog_reference_entity"], "computed_weather")
        row, = env["components"]["fog"]
        self.assertEqual(row["values"], fog)
        self.assertAlmostEqual(row["height_fog_ue"]["height_falloff"], 10/(120*math.log(2)))
        self.assertEqual(light["direction_source"], "computed_planetary_orbits")
        self.assertFalse(light["photometry_captured"])
        self.assertEqual(light["sun_unit"], 16)
        self.assertEqual(light["sun_direction"], [0, .8, -.6])
        self.assertEqual(env["sun_color_linear"], color[:3])
        self.assertEqual(env["main_light"]["color_linear"], color[:3])
        self.assertTrue(env["main_light"]["solar"])
        self.assertTrue(env["sun_evidence"]["direction_verified"])
        self.assertTrue(env["missing_environment_assets"])
        self.assertAlmostEqual(env["sun_angular_diameter_degrees"], 2*math.degrees(math.asin(.03)))
        for bad in (dict(sun_angular_size=-1), dict(flare_light_direction=[0, 1, 0]),
                    dict(source="main_world_shading_environment"), dict(sun_light_color=[0]*4),
                    dict(sun_light_direction=[]), dict(atmosphere={}),
                    dict(weather=dict(time_resolved=True, fog=dict(fog, fog_color=[-1]*4)))):
            path.write_text(json.dumps(dict(sky, **bad)))
            with self.assertRaises(ValueError):
                resolve_lighting(self.root, self.scene)

    def test_independent_night_selects_the_reflected_light_and_checks_its_slot(self):
        self.scene["source"] = "independent_generation"
        self.scene["units"][1]["pose"][12:15] = [-1000, 0, 0]
        sky = dict(version=1, source="planet_settings", time_of_day_resolved=True,
                   atmosphere=dict(atmosphere_enabled=True, mie_beta=11., rayleigh_beta=[13., 13., 11.],
                                   mie_height=2000., sky_phase_g=.75),
                   sun_light_direction=[1, 0, 0], flare_light_direction=[1, 0, 0],
                   sun_angular_size=self.radius, sun_light_color=[0., 0., 0., 1.],
                   atmosphere_light_direction=self.axis, atmosphere_light_color=[.5, 1., .75, 1.],
                   light_source_slot=1, lightsource_angular_size=250., night_amount=1.)
        path = self.root / "sky.json"
        path.write_text(json.dumps(sky))
        light, env = resolve_lighting(self.root, self.scene)
        self.assertFalse(env["main_light"]["solar"])
        self.assertNotIn("sun_color_linear", env)
        job = {}
        configure_lighting(job, dict(lighting=light, environment=env))
        self.assertTrue(job["suppress_sun_disc"])
        self.assertEqual(job["sky_colors"]["night_amount"], 1.)
        self.assertEqual(job["sun_rgb"], [.5, 1., .75])
        self.assertAlmostEqual(job["sun_angle"], math.degrees(.5))
        for bad in (dict(light_source_slot=9), dict(light_source_slot=False),
                    dict(atmosphere_light_color=[0, 0, 0, 1]), dict(atmosphere_light_direction=[1, 0, 0])):
            path.write_text(json.dumps(dict(sky, **bad)))
            with self.assertRaises(ValueError):
                resolve_lighting(self.root, self.scene)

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

    def sunset(self):
        def direction(degrees):
            angle = math.asin(.6) - math.radians(degrees)
            return [0, -math.cos(angle), -math.sin(angle)]

        self.tod["properties"][1]["value"] = direction(8)
        self.tod["properties"].append(prop("38d1e6ad", direction(4)))
        self.scene["units"][1]["pose"][12:15] = [-1000*v for v in direction(4)]

    def test_sunset_uses_actual_light_for_shadows_and_flare_for_disc(self):
        self.sunset()
        self.write_capture(self.tod)
        light, env = resolve_lighting(self.root, self.scene)
        self.assertEqual(light["direction_source"], "light_source_and_time_of_day")
        self.assertEqual(light["sun_direction"], [0, .8, -.6])
        self.assertAlmostEqual(light["separation_degrees"], 4)
        self.assertEqual(light["sun_unit"], 16)
        self.assertTrue(env["sun_evidence"]["direction_verified"])
        self.assertEqual(env["sun_color_linear"], [61., 46., 34.])
        self.assertAlmostEqual(env["sun_angular_diameter_degrees"], 2*math.degrees(math.asin(.03)))
        self.assertTrue(env["main_light"]["solar"])
        self.assertEqual(env["main_light"]["color_linear"], env["sun_color_linear"])
        self.assertEqual(env["main_light"]["angular_diameter_degrees"], env["sun_angular_diameter_degrees"])
        self.tod["properties"][5]["value"] = [60., 45., 32.]
        self.write_capture(self.tod)
        self.assertNotIn("sun_color_linear", resolve_lighting(self.root, self.scene)[1])

    def test_night_uses_selected_radiance_and_effective_size_separately_from_sun(self):
        self.tod["properties"][1]["value"] = [1, 0, 0]
        self.tod["properties"][3]["value"] = [0, 0, 0]
        self.tod["properties"][5]["value"] = [.75, 1.25, 2.5]
        self.tod["properties"].extend([prop("38d1e6ad", [1, 0, 0]), prop("1f0129a7", 1),
                                        prop("a4aabbae", .5)])
        self.scene["units"][1]["pose"][12:15] = [-1000, 0, 0]
        self.write_capture(self.tod)
        light, env = resolve_lighting(self.root, self.scene)
        self.assertEqual(light["sun_unit"], 16)
        self.assertEqual(light["disc_direction"], [1, 0, 0])
        self.assertNotIn("sun_color_linear", env)
        self.assertAlmostEqual(env["sun_angular_diameter_degrees"], 2*math.degrees(math.asin(.03)))
        main = env["main_light"]
        self.assertFalse(main["solar"])
        self.assertEqual(main["color_linear"], [.75, 1.25, 2.5])
        self.assertEqual(main["direction"], [0, .8, -.6])
        self.assertAlmostEqual(main["angular_diameter_degrees"], math.degrees(.001))
        self.assertEqual(env["sun_evidence"]["main_angle_source"], "lightsource_angular_size")
        self.tod["properties"][-1]["value"] = -1
        self.scene["units"].pop()
        self.write_capture(self.tod)
        light, env = resolve_lighting(self.root, self.scene)
        self.assertNotIn("sun_unit", light)
        self.assertNotIn("angular_diameter_degrees", env["main_light"])
        self.assertNotIn("sun_angular_diameter_degrees", env)

    def test_daytime_without_a_sphere_needs_color_and_axis_agreement(self):
        self.sunset()
        self.scene["units"].pop()
        self.write_capture(self.tod)
        light, env = resolve_lighting(self.root, self.scene)
        self.assertEqual(light["direction_source"], "light_source_and_atmosphere")
        self.assertTrue(env["main_light"]["solar"])
        self.assertNotIn("sun_unit", light)
        self.assertNotIn("sun_angular_diameter_degrees", env)
        self.tod["properties"][5]["value"] = [1, 2, 3]
        self.write_capture(self.tod)
        self.assertNotIn("main_light", resolve_lighting(self.root, self.scene)[1])

    def test_sunset_requires_corroborated_atmosphere_flare_and_midpoint(self):
        self.sunset()

        def rejected(*parts):
            self.write_capture(*parts)
            light, env = resolve_lighting(self.root, self.scene)
            self.assertEqual(light["direction_source"], "preview")
            self.assertNotIn("sun_color_linear", env)
            self.assertNotIn("sun_angular_diameter_degrees", env)

        rejected(self.tod, self.tod)
        for idx in (1, 2, -1):
            prior = self.tod["properties"][idx]["value"]
            self.tod["properties"][idx]["value"] = [0, 1, 0]
            rejected(self.tod)
            self.tod["properties"][idx]["value"] = prior
        self.scene["units"].append(dict(self.scene["units"][1], id=17))
        rejected(self.tod)
        self.path.unlink()
        self.assertEqual(resolve_lighting(self.root, self.scene)[1], {})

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

    def dynamic_fog(self):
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
        return weather, rows

    def test_planet_grading_orders_verified_entities_and_interpolates_once(self):
        name, path, bindings = _BINDINGS["parametric_color_grading"]
        self.assertEqual(len(bindings), 27)
        self.assertEqual(bindings["pcg_saturation"], (0x54cd1721,))
        self.assertEqual(bindings["pcg_midtones"], (0x87b55d82, 0xf6800409))
        self.tod["properties"].extend([prop("5a6159d3", .5), prop("1f0129a7", .25)])
        _, rows = self.dynamic_fog()

        def grade(entity, exposure):
            fields = [prop("31545b46", name), prop("81ed7006", 1), prop("c4edabd7", 1), prop("c6fe5600", 1)]
            for key, ids in bindings.items():
                value = 0 if key.endswith("_start") else 1
                if key.endswith("_enabled"):
                    value = True
                if key == "pcg_exposure":
                    value = exposure
                if len(ids) == 2:
                    value = [exposure, 1, .5]
                    fields.append(prop(f"{ids[1]:08x}", 1))
                fields.append(prop(f"{ids[0]:08x}", value))
            return component(name, path, entity, *fields)

        day, sunset, night = grade(52, 1), grade(53, 2), grade(54, .5)
        base = [*rows, self.tod, grade(45, 5), grade(46, 6), night, day]
        result = self.decode(*base, sunset)
        self.assertEqual(len(result["components"]["parametric_color_grading"]), 5)
        grading = result["grading"]
        self.assertTrue(grading["approximate"])
        self.assertEqual(grading["entities"], [52, 53, 54])
        self.assertEqual(grading["weights"], [.375, .375, .25])
        self.assertEqual(grading["values"]["pcg_exposure"], 1.25)
        self.assertEqual(grading["values"]["pcg_midtones"], [1.25, 1, .5, 1])
        self.assertIs(grading["values"]["color_grading_enabled"], True)
        for additions in ([], [grade(55, 2)], [grade(53, -1)], [sunset, sunset],
                          [dict(sunset, properties=sunset["properties"][:-1])], [sunset, self.tod]):
            self.assertNotIn("grading", self.decode(*base, *additions))
        for key, value in (("14047f68", False), ("ca89d8d5", False), ("f9311dba", 1.e30),
                           ("87b55d82", [-1, 1, 1]), ("a82e1e29", "invalid")):
            invalid = grade(53, 2)
            next(p for p in invalid["properties"] if p["key"] == "0x"+key).update(prop(key, value))
            self.assertNotIn("grading", self.decode(*base, invalid))
        self.tod["properties"][-1]["value"] = 1.01
        self.assertNotIn("grading", self.decode(*base, sunset))

    def test_weather_reference_requires_coowned_templates_and_matching_color(self):
        weather, rows = self.dynamic_fog()
        color = weather["properties"][1]["value"]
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

    def test_unmatched_weather_requires_exact_static_alternative_and_full_dynamic_schema(self):
        weather, rows = self.dynamic_fog()
        weather["properties"][1]["value"] = [.4, .4, .4]
        fog = next(r for r in rows if r["template"].endswith("/fog"))
        next(p for p in fog["properties"] if p["key"] == "0x9cdae29d")["value"] = [.2, .2, .3]
        # The static reference has the same property IDs as the dynamic fog.
        values = {
            "88ba5089": 10, "42411d3e": 150, "7225db59": .5, "81836beb": True, "012c7b43": 1,
            "e131ebcc": .1, "7c1c4a86": 0, "706f4bce": [.0123903276]*3, "015a1245": 1,
            "3337bd9b": 1, "cc34966d": True, "17dc6f01": 1000, "71ba337f": [1]*3,
            "008f6af4": .1, "32e2c52a": .05, "83efe3f4": 1, "8226f15e": .5, "d5b261bf": .8,
            "9cdae29d": [1]*3, "edefbb16": 1, "df8214c8": 1, "68fbadb5": 2, "ef043213": 2,
            "5ec872dd": 0, "b7ddeedf": .8, "1c4a50b0": [1]*3, "6d7f093b": 1, "5f12a6e5": 1,
            "31545b46": "Fog",
        }
        static = component("Fog", fog["template"], 8, *(prop(k, v) for k, v in values.items()))
        result = self.decode(weather, static, *rows)
        self.assertEqual(result["fog_reference_entity"], 51)
        self.assertFalse(result["fog_evidence"]["weather_color_match"])
        self.assertFalse(result["fog_evidence"]["final_weight_known"])
        self.assertEqual(result["fog_evidence"]["excluded_static_entity"], 8)
        self.assertNotIn("fog_reference_entity", self.decode(weather, static, static, *rows))
        self.assertNotIn("fog_reference_entity", self.decode(weather, static, *rows[:-1]))
        static["properties"][1]["value"] += .01
        self.assertNotIn("fog_reference_entity", self.decode(weather, static, *rows))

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
