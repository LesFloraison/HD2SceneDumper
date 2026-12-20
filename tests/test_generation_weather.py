from pathlib import Path
import struct
import unittest

import numpy as np

from generation_config import DLRecord, GenerationConfig
from generation_weather import _color, _phase, _schedule, weather_context


DATA = Path(__file__).resolve().parents[1] / "build" / "independent-config" / "data"
FIELDS = dict(planet_settings=0x221bb955, planet_name_id=0x15d0f65a, flag_c5=0)


class WeatherTests(unittest.TestCase):
    def test_cycle_order_and_boundaries(self):
        data = bytearray(48 + 48*3)
        struct.pack_into("<QI", data, 0x20, 48, 3)
        for i in range(3):
            struct.pack_into("<I4xQQQfffI", data, 48 + 48*i, i, 5+i, 0, 0, 2., 2., 1., i == 1)
        row = DLRecord(data, 0, 0, len(data))
        steps = _schedule(row)
        self.assertEqual([s["index"] for s in steps], [0, 2])
        self.assertEqual(steps[0]["night"], steps[0]["day"])
        for elapsed, expected in ((0., (0, 0.)), (2., (0, 0.)), (3., (0, .5)),
                                  (4., (0, 1.)), (4.01, (1, 0.)), (7., (1, .5))):
            self.assertEqual(_phase(steps, elapsed), expected)
        struct.pack_into("<Q", data, 48+0x18, 1)
        with self.assertRaisesRegex(ValueError, "Nested"):
            _schedule(row)

    def test_weather_color_precedence(self):
        data = bytearray(0x324)
        row = DLRecord(data, 0, 0, len(data))
        struct.pack_into("<f", data, 0x9c, -1.)
        struct.pack_into("<f", data, 0x248+0x1c, -1.)
        struct.pack_into("<fff", data, 0x1c, .25, .5, .75)
        self.assertIsNone(_color(row, 0x9c, 0x1c, None, (2, row)))
        with self.assertRaisesRegex(ValueError, "color set"):
            _color(row, 0x9c, 0x1c, {}, (2, row))
        self.assertEqual(_color(row, 0x9c, 0x1c, {2: row}, (2, row)), [.25, .5, .75])
        struct.pack_into("<fff", data, 0x248+0x1c, .5, 0., .25)
        self.assertEqual(_color(row, 0x9c, 0x1c, {2: row}, (2, row)), [.5, 0., .25])
        struct.pack_into("<fff", data, 0x9c, 0., 1., 0.)
        self.assertEqual(_color(row, 0x9c, 0x1c, None, (2, row)), [0., 1., 0.])

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_static_cycle_requires_accepted_seed_and_clock(self):
        config = GenerationConfig(DATA)
        static = weather_context(config, FIELDS, 0xa587eaa0, {})
        other = weather_context(config, FIELDS, 0x69b0c8b9, {})
        self.assertEqual(static["scenario_id"], "0xf8abf680d1c4fa17")
        self.assertEqual(static["cycle_seconds"], 600.)
        self.assertAlmostEqual(static["phase_offset_seconds"], 214.73576850258)
        self.assertAlmostEqual(other["phase_offset_seconds"], 352.73371953517)
        self.assertFalse(static["time_resolved"])
        self.assertFalse(static["fog"])
        with self.assertRaisesRegex(ValueError, "flag_c5"):
            weather_context(config, dict(FIELDS, flag_c5=2), 0xa587eaa0, {})
        with self.assertRaisesRegex(ValueError, "clock"):
            weather_context(config, FIELDS, 0xa587eaa0, dict(war_seconds=float("nan")))
        for night in (-.1, 1.1, float("nan")):
            with self.assertRaisesRegex(ValueError, "Night"):
                weather_context(config, FIELDS, 0xa587eaa0, dict(war_seconds=1., night_amount=night))

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_night_cloud_color_and_texture_pair_are_resolved_separately(self):
        config = GenerationConfig(DATA)
        fields = dict(planet_settings=0x19ef048f, planet_name_id=0x062fd02f)
        sky = dict(war_seconds=84024306.813, night_amount=1., sunset_amount=1.)
        weather = weather_context(config, fields, 566782040, sky)
        controls = weather["lighting"]
        self.assertEqual(weather["cloud_map_phase"], "day")
        self.assertEqual(weather["transition_amount"], 0.)
        dynamic = controls["volumetric_clouds_dynamic"]
        self.assertEqual(dynamic["volumetric_high_altitude_clouds0"], "0xde8abaeb426e0ca0")
        self.assertEqual(dynamic["volumetric_high_altitude_weather_map0"], "0xe018f11f8593cc28")
        self.assertEqual(dynamic["high_alt_cloud_coverage"], 1.)
        self.assertEqual(dynamic["cloud_density_multiplier"], 0.)
        np.testing.assert_allclose(controls["volumetric_clouds_lighting"]["cloud_color"],
                                   [.313726, 1., .85098, 1.], atol=1.e-6)
        np.testing.assert_allclose(controls["global_lighting"]["fog_ambient_tint"],
                                   [1., 1., 1., 1.1625], atol=1.e-6)
        self.assertAlmostEqual(controls["global_lighting"]["fog_light_ambient_intensity"], .025)

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_weather_shadow_override_tracks_sunset_and_ambient_factor(self):
        config = GenerationConfig(DATA)
        fields = dict(planet_settings=0x7b7881fa, planet_name_id=0xf3abdacd, flag_c5=1)
        sky = dict(war_seconds=84024228.261, night_amount=0., sunset_amount=.14624)
        controls = weather_context(config, fields, 0x0c4aabd8, sky)["lighting"]
        self.assertEqual(controls["global_lighting"]["ambient_diffuse_tint"], [1., 1., 1., 3.])
        shadows = controls["volumetric_clouds_shadows"]
        self.assertAlmostEqual(shadows["cloud_shadows_density"], 1.85376, places=6)
        self.assertAlmostEqual(shadows["cloud_shadows_opacity"], .835376, places=6)

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_day_night_pass_follows_timeline_and_precedes_shader(self):
        config = GenerationConfig(DATA)
        def resolve(night, seconds=84024119.358):
            return weather_context(config, FIELDS, 0xa587eaa0,
                                   dict(war_seconds=seconds, night_amount=night))
        # Step 2, t=0. Density interpolates linearly, dust uses the cube
        # root of 1/8, and optical colors use the weighted density.
        mixed = resolve(.125)
        self.assertEqual(mixed["night_amount"], .125)
        self.assertAlmostEqual(mixed["fog"]["fog_parameters"][2], .875*.22 + .125*.40)
        self.assertEqual(mixed["weather_settings"]["weather_effect_billboard_size"], 4.)
        q = .125*.40 / (.875*.22 + .125*.40 + .0001)
        self.assertAlmostEqual(mixed["fog"]["fog_light_pollution"][3], (1-q)*.02 + q*.05)
        # Both the night timeline and final pass use the original optical
        # weight (including its .0001 term), even at full night.
        night = resolve(1.)
        self.assertAlmostEqual(night["fog"]["fog_parameters"][2], .40)
        self.assertAlmostEqual(night["fog"]["fog_light_pollution"][3], .02 + .03*.40/.4001)
        self.assertEqual(night["weather_settings"]["weather_effect_billboard_size"], 2.)
        transition = resolve(.125, 84024325.776)
        self.assertAlmostEqual(transition["transition_amount"], .40511781)
        cloud = transition["lighting"]["volumetric_clouds_dynamic"]
        self.assertEqual(cloud["volumetric_high_altitude_clouds0"], "0xf37a4e756300ab32")
        self.assertEqual(cloud["volumetric_high_altitude_clouds1"], "0xde8abaeb426e0ca0")
        self.assertAlmostEqual(cloud["high_alt_cloud_coverage"], .5-.1*transition["transition_amount"])
        self.assertAlmostEqual(transition["fog"]["fog_parameters"][2],
                               .875*(.22-.07*.40511781)+.125*.40)
        self.assertEqual(transition["weather_settings"]["weather_effect_amount"], 236)

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_all_planet_weather_cycles_and_daylight_transitions(self):
        config = GenerationConfig(DATA)
        ids = {q.u64(0) for q in config.records("weather_settings")}
        scenarios = set()
        for key, planet in config.planets.items():
            for branch in (0, 1):
                with self.subTest(planet=hex(key), flag_c5=branch):
                    fields = dict(planet_settings=key, planet_name_id=planet.u32(8), flag_c5=branch)
                    cycle = weather_context(config, fields, 123, {})
                    self.assertFalse(cycle["time_resolved"])
                    self.assertEqual(int(cycle["scenario_id"], 16), planet.u64(0x2b0+8*branch))
                    for step in cycle["steps"]:
                        for phase in ("day", "night"):
                            self.assertIn(int(step[phase], 16), ids)
                    if cycle["scenario_id"] in scenarios:
                        continue
                    scenarios.add(cycle["scenario_id"])
                    start = 0.
                    for step in cycle["steps"]:
                        start += step["hold_seconds"]
                        mid = start + .5 * step["transition_seconds"]
                        clock = (mid-cycle["phase_offset_seconds"]) % cycle["cycle_seconds"]
                        sky = dict(war_seconds=clock, night_amount=0.)
                        weather = weather_context(config, fields, 123, sky)
                        self.assertEqual(weather["step_index"], step["index"])
                        self.assertAlmostEqual(weather["transition_amount"], .5, delta=1e-5)
                        self.assertEqual(len(weather["fog"]), 17)
                        self.assertEqual(len(weather["weather_settings"]), 5)
                        start += step["transition_seconds"]
        self.assertEqual(len(scenarios), 33)

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_durgen_daylight_and_transition(self):
        config = GenerationConfig(DATA)

        def evaluate(clock):
            return weather_context(config, FIELDS, 0xa587eaa0, dict(war_seconds=clock, night_amount=0.))

        steady = evaluate(84024119.358)
        self.assertTrue(steady["time_resolved"])
        self.assertEqual(steady["step_index"], 2)
        self.assertEqual(steady["next_step_index"], 0)
        self.assertEqual(steady["transition_amount"], 0.)
        self.assertEqual(len(steady["fog"]), 17)
        self.assertEqual(steady["fog"], evaluate(84024132.135)["fog"])
        np.testing.assert_allclose(steady["fog"]["fog_parameters"], [100., 19.3146973, .22])
        np.testing.assert_allclose(steady["fog"]["fog_color"], [.784314, .752941, .721569, 1.])
        np.testing.assert_allclose(steady["fog"]["near_ground_fog_color"], [.54902, .286275, .184314, 1.])
        np.testing.assert_allclose(steady["weather_settings"]["weather_effect_color"],
                                   [.54902, .317647, .227451, 1.])
        # Log wall time differs from the simulation clock during the transition.
        transition = evaluate(84024325.776)
        self.assertEqual(transition["phase_seconds"], evaluate(84024925.776)["phase_seconds"])
        self.assertAlmostEqual(transition["transition_amount"], .40511781)
        fog = transition["fog"]
        for actual, expected, margin in zip(fog["fog_parameters"], (120.011406, 21.178700, .191984),
                                            (.25, .023, .00035)):
            self.assertAlmostEqual(actual, expected, delta=margin)
        self.assertAlmostEqual(fog["fog_dustiness"], .668473, delta=.0016)
        self.assertAlmostEqual(fog["fog_light_pollution"][3], .016873, delta=.00005)
        self.assertEqual(transition["weather_settings"]["weather_effect_amount"], 236)
        self.assertAlmostEqual(transition["weather_settings"]["weather_effect_billboard_size"],
                               7.473893, delta=.0061)
