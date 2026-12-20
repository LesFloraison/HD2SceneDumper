from pathlib import Path
import struct
import subprocess
import unittest
from unittest.mock import patch

import numpy as np

from generation_config import DLRecord, GenerationConfig
from generation_sky import (_bodies, _evaluate, _geometry, _select, orbital_positions,
                            sky_context, sky_scene, sky_units)


DATA = Path(__file__).resolve().parents[1] / "build" / "independent-config" / "data"


class SkyTests(unittest.TestCase):
    def test_optional_environment_failure_preserves_weather_and_sky_geometry(self):
        cfg = GenerationConfig(".")
        settings = dict(game="game", filediver="fd")
        fields = dict(planet_settings=1)
        for error in (ValueError("Missing entity"), KeyError("cloud_offset0"),
                      subprocess.TimeoutExpired("private/path/to/filediver", 300)):
            context = dict(time_of_day_resolved=True, weather=dict(time_resolved=True))
            with (self.subTest(error=type(error).__name__),
                  patch("generation_sky._evaluate", return_value=(context, [])),
                  patch.object(cfg, "planet", return_value=object()),
                  patch("generation_sky._environment_assets", side_effect=error),
                  patch("generation_sky._models", side_effect=lambda keys, _: {k: (1, 1) for k in keys}),
                  self.assertLogs(level="WARNING")):
                sky, units = sky_scene(cfg, fields, settings, 123, war_seconds=5.)
                self.assertNotIn("environment_assets", sky)
                self.assertEqual(sky["environment_assets_error"], type(error).__name__)
                self.assertTrue(sky["weather"]["time_resolved"])
                self.assertEqual(len(units), 6)

    def test_required_sky_inputs_still_fail_closed(self):
        with (patch("generation_sky._evaluate", side_effect=ValueError("Invalid clock")),
              self.assertRaisesRegex(ValueError, "Invalid clock")):
            sky_scene(GenerationConfig("."), {}, dict(game="game", filediver="fd"), 123)

    def test_selection_uses_table_order_and_high_word(self):
        planet = bytearray(0x340)
        struct.pack_into("<Q", planet, 0xb8, 2)
        struct.pack_into("<QQI", planet, 0x310, 1, 0x330, 2)
        struct.pack_into("<QQ", planet, 0x330, 8, 9)
        system = bytearray(24+3*0x118+24)
        struct.pack_into("<QQI", system, 0, 1, 24, 3)
        struct.pack_into("<3Q", system, len(system)-24, 9, 8, 0)
        for i, (offset, count) in enumerate(((24, 2), (8, 1), (16, 1))):
            struct.pack_into("<QI", system, 24+i*0x118+0xe0, len(system)-offset, count)
        skies = bytearray(24+2*0x108)
        struct.pack_into("<QQI", skies, 0, 2, 24, 2)
        cfg = GenerationConfig(".")
        cfg._tables["solar_system_settings"] = (DLRecord(system, 0, 0, len(system)),)
        cfg._tables["sky_settings"] = (DLRecord(skies, 0, 0, len(skies)),)
        cfg._tables["planet_data"] = (DLRecord(planet, 0, 0, len(planet), 0),)
        for seed, expected in ((0, (2, 0)), (2, (0, 1)), (0xfffffff0, (2, 1))):
            struct.pack_into("<I", planet, 8, seed)
            result = _select(cfg, dict(planet_settings=0, planet_name_id=seed))
            self.assertEqual((result[1], result[4]), expected)
        with self.assertRaisesRegex(ValueError, "planet name"):
            _select(cfg, dict(planet_settings=0, planet_name_id=1))
        struct.pack_into("<I", planet, 0x320, 0)
        with self.assertRaisesRegex(ValueError, "eligible solar"):
            _select(cfg, dict(planet_settings=0, planet_name_id=seed))

    def test_fixed_geometry(self):
        units = list(_geometry())
        self.assertEqual(len(units), 6)
        self.assertEqual(len({key for key, _ in units}), 3)
        for _, pose in units[:2]:
            np.testing.assert_array_equal(pose, np.diag((2048., 2048., 2048., 1.)))
        for i, (_, pose) in enumerate(units[2:]):
            self.assertAlmostEqual(float(np.linalg.norm(pose[3, :2])), 750+150*i)
            self.assertEqual(pose[3, 2], 1000.)
            np.testing.assert_allclose(pose[:3, :3] @ pose[:3, :3].T, np.eye(3), atol=1e-7)
        self.assertEqual(units[3][1][3, 0], np.float32(-3.93402515e-5))

    def test_orbits_are_relative_to_the_rotating_planet(self):
        planet = dict(index=0, parent=9, orbit_radius=200., inclination_deg=0., node_deg=0.,
                      axial_tilt_deg=0., axial_node_deg=0., period_s=10., phase_rad=0.,
                      spin_period_s=-1., spin_phase_rad=np.pi/2)
        satellite = dict(planet, index=1, parent=0, orbit_radius=3., period_s=-1.)
        other = dict(planet, index=2, parent=9, orbit_radius=15., period_s=-1.)
        context = dict(objects=[satellite, other, planet])
        positions = orbital_positions(context, 10.001/4)
        np.testing.assert_allclose(positions[0], [0, 0, 0])
        np.testing.assert_allclose(positions[1], [3, 0, 0], atol=1e-7)
        np.testing.assert_allclose(positions[2], [-200, -15, 0], atol=1e-5)
        np.testing.assert_allclose(positions[9], [-200, 0, 0], atol=1e-5)
        for invalid in (float("nan"), -1):
            with self.assertRaises(ValueError):
                orbital_positions(context, invalid)
        with self.assertRaisesRegex(ValueError, "hierarchy"):
            orbital_positions(dict(objects=[satellite, satellite, planet]), 0)

    def test_equal_spacing_uses_siblings_in_template_order(self):
        rows = []
        for slot, parent, degrees in ((8, 0, 30.), (0, 9, -1.), (2, 0, -1.), (1, 0, -1.)):
            data = bytearray(0xc8)
            struct.pack_into("<BB", data, 0x78, slot, parent)
            struct.pack_into("<ff", data, 0xbc, degrees, degrees)
            rows.append(DLRecord(data, 0, 0, len(data)))
        bodies = list(_bodies(rows, 123))
        for field in ("phase_rad", "spin_phase_rad"):
            np.testing.assert_allclose([q[field] for q in bodies],
                                       [np.pi/6, 0., 2*np.pi/3, 4*np.pi/3], atol=1e-6)

    def test_nested_orbits_inherit_tilt_and_orbit_but_not_parent_spin(self):
        planet = dict(index=0, parent=1, orbit_radius=10., inclination_deg=0., node_deg=0.,
                      axial_tilt_deg=0., axial_node_deg=0., period_s=-1., phase_rad=0.,
                      spin_period_s=-1., spin_phase_rad=np.pi/2)
        parent = dict(planet, index=1, parent=9, orbit_radius=100., phase_rad=np.pi/2,
                      spin_phase_rad=np.pi)
        other = dict(planet, index=2, orbit_radius=3., phase_rad=np.pi/2)
        moon = dict(planet, index=3, parent=0, orbit_radius=4., axial_tilt_deg=90.,
                    spin_phase_rad=np.pi)
        satellite = dict(planet, index=4, parent=3, orbit_radius=2., phase_rad=np.pi/2)
        positions = orbital_positions(dict(objects=[satellite, planet, other, parent, moon]), 0)
        for slot, expected in {0: [0, 0, 0], 1: [-10, 0, 0], 2: [-10, 3, 0],
                               3: [4, 0, 0], 4: [4, 0, 2], 9: [-110, 0, 0]}.items():
            np.testing.assert_allclose(positions[slot], expected, atol=1e-7)
        for bad in ([], [dict(parent, parent=0)], [dict(parent, parent=10)]):
            with self.assertRaisesRegex(ValueError, "hierarchy"):
                orbital_positions(dict(objects=[planet]+bad), 0)

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_all_planet_sky_templates_and_orbit_trees(self):
        cfg = GenerationConfig(DATA)
        templates = set()
        for key, planet in cfg.planets.items():
            with self.subTest(planet=hex(key)):
                fields = dict(planet_settings=key, planet_name_id=planet.u32(8))
                context = sky_context(cfg, fields)
                self.assertFalse(context["time_of_day_resolved"])
                templates.add(context["template"])
                positions = orbital_positions(context, 84024325.776)
                self.assertEqual(len(positions), len(context["objects"])+1)
                self.assertTrue(np.isfinite(list(positions.values())).all())
                np.testing.assert_array_equal(positions[0], [0., 0., 0.])
        self.assertEqual((len(cfg.planets), len(templates)), (438, 47))

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_primary_scale_uses_first_endpoint(self):
        cfg = GenerationConfig(DATA)
        for key, territory, radius in ((0x919298aa, 5, 8.), (0x6056d38e, 4, 30.)):
            fields = dict(planet_settings=key, planet_name_id=cfg.planet(key).u32(8))
            ctx, geometry = _evaluate(cfg, fields, territory, 84024325.776, 84024281.197)
            self.assertNotEqual(*ctx["primary_radius_range"])
            unit, pose = geometry[-3]
            self.assertEqual(unit, int(ctx["primary"]["unit"], 16))
            np.testing.assert_allclose(np.linalg.norm(pose[:3, :3], axis=1), radius, atol=1e-5)

    @unittest.skipUnless((DATA / "generated_weather_color_set_settings.dl_bin").is_file(),
                         "Local unpacked 25480438 weather colors unavailable")
    def test_crucible_reflected_night_light_and_weather(self):
        cfg = GenerationConfig(DATA)
        fields = dict(planet_settings=0x1878af86, planet_name_id=0x7c348c6c, flag_c5=0)
        with patch("generation_sky._models", side_effect=lambda keys, _: {k: (3, 1) for k in keys}):
            context, units = sky_scene(cfg, fields, {}, 0xa4edc078, territory_index=136,
                                       war_seconds=84024080+156.107, sky_start_seconds=84024080+125.078)
        self.assertEqual(context["night_amount"], 1.)
        self.assertEqual(context["light_source_slot"], 6)
        self.assertEqual(context["sun_light_color"], [0., 0., 0., 1.])
        self.assertEqual(context["atmosphere"]["atmosphere_intensity"], 3.)
        np.testing.assert_allclose(context["space_sun_light_color"],
                                   [103.757767, 95.523056, 83.994408, 1], atol=.00002)
        np.testing.assert_allclose(context["atmosphere_light_direction"],
                                   [.474939, .586743, -.655870], atol=.0005)
        np.testing.assert_allclose(context["atmosphere_light_color"],
                                   [17.289499, 20.987785, 24.100887, 1], atol=.006)
        self.assertAlmostEqual(context["lightsource_angular_size"], 288.615051, delta=.06)
        self.assertEqual(len(units), 18)
        self.assertEqual(context["weather"]["fog"]["fog_sun_intensity"], 4.)
        np.testing.assert_allclose(context["weather"]["fog"]["fog_color"],
                                   [.101998642, .266699165, .188316554, 1], atol=1e-6)

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_template_fallback_and_untimed_scene(self):
        cfg = GenerationConfig(DATA)
        fields = dict(planet_settings=0x357d099e, planet_name_id=cfg.planet(0x357d099e).u32(8))
        ctx = sky_context(cfg, fields, war_seconds=84024325.776, sky_start_seconds=84024281.197)
        self.assertIsNone(ctx["light_source_slot"])
        self.assertEqual(ctx["lightsource_angular_size"], .5)
        self.assertEqual(ctx["atmosphere_light_color"], ctx["fallback_light_color"]+[1.])
        with patch("generation_sky._models", side_effect=lambda keys, _: {k: (3, 1) for k in keys}):
            sky, units = sky_scene(cfg, fields, {}, 123, first_id=10)
        self.assertFalse(sky["time_of_day_resolved"])
        self.assertFalse(sky["weather"]["time_resolved"])
        self.assertEqual([q["id"] for q in units], list(range(10, 16)))

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_durgen(self):
        cfg = GenerationConfig(DATA)
        fields = dict(planet_settings=0x221bb955, planet_name_id=0x15d0f65a)
        a = sky_context(cfg, dict(fields, mission_seed=0xa587eaa0))
        self.assertEqual(a, sky_context(cfg, dict(fields, mission_seed=0x69b0c8b9)))
        self.assertEqual(a["template"], "planet_desert_sandy_base_01")
        self.assertEqual(a["primary_radius_range"], [30., 30.])
        self.assertEqual(len(a["objects"]), 9)
        self.assertEqual(a["objects"][0]["orbit_radius"], 880.)
        self.assertEqual(a["atmosphere"]["mie_height"], 1100.)
        self.assertEqual(a["star_intensity"], 6.)
        self.assertFalse(a["time_of_day_resolved"])

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_sky_from_war_clock_and_territory(self):
        cfg = GenerationConfig(DATA)
        fields = dict(planet_settings=0x221bb955, planet_name_id=0x15d0f65a)
        timing = dict(territory_index=178, war_seconds=84024080+245.776,
                      sky_start_seconds=84024080+201.197)
        a = sky_context(cfg, fields, **timing)
        self.assertTrue(a["time_of_day_resolved"])
        # Independent input times come from the session clock. Tolerances
        # allow simulation drift relative to real log timestamps.
        np.testing.assert_allclose(a["sun_light_direction"], [-.934924, -.117298, -.334901],
                                   atol=2e-5)
        np.testing.assert_allclose(a["sun_light_color"], [33.8453, 28.1565, 21.6463, 1.], atol=.001)
        self.assertAlmostEqual(a["sunset_amount"], .202307, delta=.0001)
        self.assertAlmostEqual(a["sun_angular_size"], 34.1303, delta=.001)
        self.assertAlmostEqual(a["atmosphere"]["atmosphere_saturation"], 1.15954, delta=.0001)
        self.assertEqual(a["night_amount"], 0)
        b = sky_context(cfg, fields, war_seconds=84024080+39.358)
        self.assertEqual(b["sunset_amount"], 1.)
        self.assertAlmostEqual(b["sun_light_direction"][2], -.024397, delta=.0001)
        with self.assertRaisesRegex(ValueError, "follows"):
            sky_context(cfg, fields, war_seconds=2., sky_start_seconds=3.)
        with patch("generation_sky._models", side_effect=lambda keys, _: {k: (3, 1) for k in keys}):
            units = list(sky_units(cfg, fields, {}, first_id=10, **timing))
        self.assertEqual([u["id"] for u in units], list(range(10, 28)))
        self.assertEqual([u["sky_slot"] for u in units if "sky_slot" in u], [0, 1, 2, 3])
        lights = [u for u in units if u["hash"] == "0x6c86c7947576caf8"]
        self.assertEqual(len(lights), 1)
        np.testing.assert_allclose(lights[0]["pose"][4:7], a["atmosphere_light_direction"], atol=1e-7)
