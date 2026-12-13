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
        with self.assertRaisesRegex(ValueError, "clock"):
            weather_context(config, FIELDS, 0xa587eaa0, dict(war_seconds=float("nan")))
        with self.assertRaisesRegex(ValueError, "Night"):
            weather_context(config, FIELDS, 0xa587eaa0, dict(war_seconds=1., night_amount=.2))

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
