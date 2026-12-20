"""Small numeric fixtures from two build 25480438 missions. No capture files required."""
from copy import deepcopy
import json
import unittest

import numpy as np

from atmosphere_lookup import _direction, _fog, _mean_phase, _scatter, estimate_atmosphere


def mission(day=False):
    # 20261212_193633_479 (solar) and 20261215_011453_965 (non-solar).
    if day:
        location = [250.420013, -155.968994, 12.4617958]
        sun, space = [.870258391, -.353974938, -.342566967], [69.1764526, 63.6862793, 56.]
        key, light = [.870197952, -.353950351, -.34274593], [60.9958191, 46.2940407, 33.8840828]
        air = dict(rayleigh_beta=[5.5, 15.5, 25.], rayleigh_tint_hax=[1.10896969, 1.39699209, 1.64624023],
                   mie_beta=10., atmosphere_minimum_light=.5, atmosphere_saturation=.8)
        fog = dict(fog_parameters=[150., 103.972054, 1.], fog_color=[.31764701, .337255001, .372548997, 1.],
                   fog_sun_intensity=.75, fog_shadow_intensity=0., fog_forwardscatter_phase=.65,
                   fog_light_pollution=[.9, .8, .8, .1])
    else:
        location = [142.074783, -105.525276, 33.8379593]
        sun, space = [.910271943, -.221407399, .349833816], [4.39621353, 3.99537039, 1.85890889]
        key, light = [-.863618195, -.401993841, -.30424428], [1.07420564, .881962121, .410229921]
        air = dict(rayleigh_beta=[13., 13., 11.], rayleigh_tint_hax=[1.74, 3.8, 3.8],
                   mie_beta=11., atmosphere_minimum_light=.1, atmosphere_saturation=.95)
        fog = dict(fog_parameters=[200., 138.629395, .5], fog_color=[.529440999, .862741828, .851009786, 1.],
                   fog_sun_intensity=2., fog_shadow_intensity=.5, fog_forwardscatter_phase=.7,
                   fog_light_pollution=[.9, .8, .8, .01])
    air.update(atmosphere_enabled=True, mie_height=2000., atmosphere_intensity=3.)
    fog.update(fog_enabled=True, fog_dustiness=0., fog_backscatter_lerp=.5, fog_backscatter_phase=.1)
    global_light = dict(fog_light_ambient_intensity=.025, fog_ambient_tint=[1., 1., 1., 2. if day else 1.1625],
                        fog_ambient_ground_bounce_tint=[1.]*4)
    tod = dict(sun_light_direction=sun, space_sun_light_color=space + [1.], atmosphere_light_direction=key,
               atmosphere_light_color=light + [1.], sun_eclipsed_amount=0., time_of_day_overrides_enabled=1.,
               fog_ambient_during_transition_color_boost=[0., 0., 0., 1.])
    main = dict(direction=[key[0], -key[1], key[2]], color_linear=light, solar=day)
    groups = dict(atmosphere=[dict(entity=2, values=air)], global_lighting=[dict(entity=2, values=global_light)],
                  fog=[dict(entity=1, values={}), dict(entity=2, values=fog)],
                  time_of_day_utility=[dict(entity=3, values=tod)])
    ue = list(np.array(location)*[100., -100., 100.]) + [0.]*3
    return dict(components=groups, fog_reference_entity=2, main_light=main), ue


class AtmosphereLookupTests(unittest.TestCase):
    def test_last_slice_against_d3d11_warp(self):
        # Reference RGB / transmittance from 0xf8dae03a38458015 with a
        # cleared space probe and history invalidated. Texels (1,16,15)
        # and (30,23,79) use the warped side and the +Z face respectively.
        cases = (
            (True, [1., -14.5/15., .875*(.5/15./.875 + .0001)**2],
             [11.161245, 19.645227, 22.377228], [.10793251, .01031654, .00110891]),
            (False, [14.5/15., .5, 1.],
             [.01903257, .04138490, .03483517], [.88307160, .88307160, .89851594]))
        for day, ray, rgb, transmission in cases:
            env, view = mission(day)
            air = env["components"]["atmosphere"][0]["values"]
            tod = env["components"]["time_of_day_utility"][0]["values"]
            cam = np.array(view[:3])*[.01, -.01, .01]
            directions = np.array([ray])/np.linalg.norm(ray)
            scatter, trans = _scatter(directions, cam, air, _direction(tod["sun_light_direction"]),
                                      np.array(tod["space_sun_light_color"][:3]), np.zeros(3))
            np.testing.assert_allclose(scatter[0], rgb, rtol=1e-4)
            np.testing.assert_allclose(trans[0], transmission, rtol=1e-4)

    def test_lookup_entries_against_d3d11_warp(self):
        # 0x260a81ff0356653a with constant RGB (.1,.3,.4), disabled
        # history, zero glow/space and nonzero cloud and terrain samples.
        env, view = mission()
        groups = env["components"]
        sky = .95*np.array([.1, .3, .4]) + .05*(.1*.2127 + .3*.7152 + .4*.0721)
        terms = _fog(sky, groups["fog"][-1]["values"], groups["global_lighting"][0]["values"],
                     groups["time_of_day_utility"][0]["values"], env["main_light"], view[2]/100.,
                     np.array([.3, .5, .4, .21]), .6, np.array([.6, .8, .9]), np.zeros(3))
        np.testing.assert_allclose(terms["fog_ambient_rgb"], [.08681251, .18421042, .20826688], atol=1e-7)
        np.testing.assert_allclose(terms["ground_bounce_rgb"], [.02971338, .04879678, .03325869], atol=1e-7)
        self.assertAlmostEqual(terms["fog_light_transmittance"], .6*.7068731, places=6)

    def test_night_axes_and_camera(self):
        env, view = mission()
        before = deepcopy(env)
        estimate = estimate_atmosphere(env, view)
        self.assertEqual(before, env)
        json.dumps(estimate, allow_nan=False)
        self.assertTrue(estimate["approximate"])
        self.assertIn("cloud_average", estimate["missing_inputs"])
        self.assertIn("space_probe", estimate["missing_inputs"])
        self.assertEqual(estimate["fog_w_assumption"], "linear_multiplier")
        np.testing.assert_allclose(estimate["camera_game_m"], [142.074783, -105.525276, 33.8379593])
        np.testing.assert_allclose(estimate["sky_light_direction"], [.910272, .221407, .349834], atol=1e-6)
        np.testing.assert_allclose(estimate["light_direction"], env["main_light"]["direction"], atol=1e-6)
        np.testing.assert_allclose(estimate["sky_rgb"], [.03872, .08018, .07048], atol=1e-5)
        np.testing.assert_allclose(estimate["fog_ambient_rgb"], [.02244, .04380, .03956], atol=1e-5)
        np.testing.assert_allclose(estimate["fog_rgb"], [.15762, .23330, .12701], atol=1e-5)
        self.assertAlmostEqual(estimate["fog_light_transmittance"], .706873, places=5)
        np.testing.assert_allclose(estimate["fog_rgb"], np.add(estimate["fog_indirect_rgb"], estimate["fog_direct_rgb"]))

    def test_solar_hdr_and_eclipse(self):
        env, view = mission(day=True)
        estimate = estimate_atmosphere(env, view)
        np.testing.assert_allclose(estimate["sky_rgb"], [2.92821, 5.90833, 7.94412], atol=1e-5)
        np.testing.assert_allclose(estimate["fog_ambient_rgb"], estimate["sky_rgb"])
        np.testing.assert_allclose(estimate["fog_rgb"], [3.35608, 3.95143, 4.55132], atol=1e-5)
        env["components"]["time_of_day_utility"][0]["values"]["sun_eclipsed_amount"] = 1.
        eclipse = estimate_atmosphere(env, view)
        np.testing.assert_allclose(eclipse["sky_light_rgb"], np.multiply(.03, estimate["sky_light_rgb"]))
        self.assertLess(max(eclipse["sky_rgb"]), min(estimate["sky_rgb"]))
        self.assertEqual(eclipse["light_rgb"], estimate["light_rgb"])

    def test_dynamic_terms_are_explicit(self):
        env, view = mission()
        dark = estimate_atmosphere(env, view)
        lit = estimate_atmosphere(env, view, space_probe=[.01]*3, cloud_average=[.1, .1, .1, .5],
                                  cloud_transmittance=.25, terrain_albedo=[.5]*3)
        self.assertNotIn("space_probe", lit["missing_inputs"])
        self.assertNotIn("cloud_average", lit["missing_inputs"])
        self.assertEqual(dark["ground_bounce_rgb"], [0.]*3)
        self.assertGreater(min(lit["ground_bounce_rgb"]), 0.)
        self.assertGreater(sum(lit["sky_rgb"]), sum(dark["sky_rgb"]))
        self.assertLess(sum(lit["fog_direct_rgb"]), sum(dark["fog_direct_rgb"]))
        self.assertAlmostEqual(lit["fog_light_transmittance"], .25*dark["fog_light_transmittance"])
        self.assertGreater(estimate_atmosphere(env, [0., 0., 1e5, 0., 0., 0.])["fog_light_transmittance"],
                           dark["fog_light_transmittance"])

    def test_generated_missing_dynamic_inputs(self):
        env, _ = mission()
        tod = env["components"]["time_of_day_utility"][0]["values"]
        for key in ("sun_eclipsed_amount", "time_of_day_overrides_enabled", "fog_ambient_during_transition_color_boost"):
            del tod[key]
        env["fog_reference_entity"] = "computed_weather"
        for name in ("atmosphere", "global_lighting", "fog"):
            env["components"][name][-1]["entity"] = "computed_weather"
        result = estimate_atmosphere(env)
        self.assertEqual(result["camera_game_m"], [0.]*3)
        self.assertTrue({"camera", "sun_eclipsed_amount", "fog_transition_boost"} <= set(result["missing_inputs"]))

    def test_invalid_or_ambiguous_data_uses_legacy_fallback(self):
        self.assertIsNone(estimate_atmosphere({}))
        env, view = mission()
        self.assertIsNone(estimate_atmosphere(env, [0.]*16))
        self.assertIsNone(estimate_atmosphere(env, view, space_probe=[float("nan")]*3))
        self.assertIsNone(estimate_atmosphere(env, view, cloud_average=[1e308]*4))
        for field, invalid in (("sun_light_direction", [0.]*3), ("time_of_day_overrides_enabled", 0.)):
            broken = deepcopy(env)
            broken["components"]["time_of_day_utility"][0]["values"][field] = invalid
            self.assertIsNone(estimate_atmosphere(broken, view))
        env["components"]["fog"].append(env["components"]["fog"][-1])
        self.assertIsNone(estimate_atmosphere(env, view))

    def test_analytic_phase_matches_uniform_sphere_quadrature(self):
        mu = (np.arange(100000) + .5) / 50000. - 1.
        for g in (0., -.1, .7, -.9):
            values = (1. - g*g) / ((np.pi + 4.)*(1. + g*g - 2.*g*mu + .0001)**1.5)
            self.assertAlmostEqual(_mean_phase(g), values.mean(), places=6)
