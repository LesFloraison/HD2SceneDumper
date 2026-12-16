import unittest
from copy import deepcopy

from scene_lighting import configure_lighting, local_light_preview


def report(peak=34., solar=True):
    tod = dict(night_amount=0. if solar else 1.)
    air = dict(atmosphere_enabled=True, rayleigh_tint_hax=[1., 1.5, 2.], mie_tint_hax=[2., 1., 1.])
    fog = dict(fog_enabled=True, fog_color=[.5, .7, 1., 4.], near_ground_fog_density=.25,
               near_ground_fog_height=4., fog_forwardscatter_phase=.65, fog_sun_intensity=2.)
    components = dict(time_of_day_utility=[dict(entity=2, values=tod)],
                      atmosphere=[dict(entity=9, values=air, scattering={"mie_g":.5})],
                      fog=[dict(entity=9, values=fog, height_fog_ue=dict(density=.01))],
                      auto_exposure=[dict(entity=3, values=dict(exposure_auto_enabled=True))])
    main = dict(direction=[0.,0.,-1.], color_linear=[peak,.5*peak,.25*peak],
                solar=solar, angular_diameter_degrees=4.)
    return dict(lighting=dict(sun_direction=main["direction"]),
                environment=dict(source="main_world_shading_environment", main_light=main,
                                 sun_angular_diameter_degrees=2., fog_reference_entity=9,
                                 components=components))


def make(data):
    job = {}
    configure_lighting(job, data)
    return job


class LightingProfileTests(unittest.TestCase):
    def test_relative_intensity_survives_chroma_normalization(self):
        a, b = make(report(3.4)), make(report(34.))
        self.assertEqual(a["sun_rgb"], b["sun_rgb"])
        self.assertEqual(a["sun_rgb"], [1., .5, .25])
        self.assertGreater(b["sky_colors"]["sun_intensity"], a["sky_colors"]["sun_intensity"]*3)
        self.assertGreater(b["fog"]["color"][0], a["fog"]["color"][0])
        self.assertNotIn("suppress_sun_disc", b)

    def test_non_solar_suppresses_false_disc_and_keeps_native_angle(self):
        r = report(1.5, False)
        initial = deepcopy(r["environment"])
        job = make(r)
        self.assertTrue(job["suppress_sun_disc"])
        self.assertEqual(job["sun_angle"], 4.)
        self.assertEqual(job["sky_colors"]["night_amount"], 1.)
        self.assertEqual(initial, r["environment"])
        del r["environment"]["main_light"]["angular_diameter_degrees"]
        self.assertNotIn("sun_angle", make(r))

    def test_invalid_optional_values_and_unknown_fog(self):
        r = report()
        env = r["environment"]
        env["components"]["atmosphere"][0]["values"]["mie_tint_hax"] = [float("nan")]*3
        env["components"]["auto_exposure"][0]["values"]["exposure_target"] = "bad"
        env["fog_reference_entity"] = 1000
        job = make(r)
        self.assertNotIn("fog", job)
        self.assertEqual(job["sky_colors"]["sky"], [1.25,1.875,2.5])
        self.assertEqual(job["sky_colors"]["exposure_adaptation"], 1.)
        self.assertNotIn("clouds", job)

    def test_graded_dynamic_fog_and_postprocess(self):
        r = report()
        r["environment"]["grading"] = dict(values=dict(pcg_exposure=2., pcg_temperature=-10.,
                                                        pcg_contrast=1.1, pcg_saturation=.9))
        job = make(r)
        self.assertAlmostEqual(job["sky_colors"]["exposure_bias"], 2.)
        self.assertEqual(job["sky_colors"]["temperature"], 6150.)
        self.assertEqual(job["sky_colors"]["grade_estimate"], "time_of_day")
        self.assertAlmostEqual(job["fog"]["mist"]["second_density"], .00875)
        self.assertEqual(job["fog"]["mist"]["second_offset_cm"], 400.)
        self.assertGreater(job["fog"]["mist"]["scattering"], 0.)

    def test_only_pair_ambient_tint_with_its_atmosphere(self):
        data = report()
        sky = data["environment"]["components"]
        global_light = dict(entity=9, values=dict(ambient_diffuse_tint=[.31, .64, 1., 2.]))
        sky["global_lighting"] = [global_light]
        self.assertEqual(make(data)["sky_colors"]["diffuse"], [.31, .64, 1.])
        global_light["entity"] = 8
        self.assertEqual(make(data)["sky_colors"]["diffuse"], [1.]*3)
        global_light["entity"] = 9
        global_light["values"]["ambient_diffuse_tint"][0] = float("nan")
        self.assertEqual(make(data)["sky_colors"]["diffuse"], [1.]*3)

    def test_night_uses_recorded_light_and_eclipse_keeps_attenuated_rgb(self):
        data = report(1.5, False)
        components = data["environment"]["components"]
        components["global_lighting"] = [dict(entity=9, values=dict(ambient_diffuse_tint=[.31, .64, 1., 1.]))]
        self.assertEqual(make(data)["sky_colors"]["gain"], [1.]*3)
        data = report(3.4)
        data["environment"]["components"]["time_of_day_utility"][0]["values"]["sun_eclipsed_amount"] = .9
        self.assertEqual(make(data)["sky_colors"]["sun_intensity"], make(report(3.4))["sky_colors"]["sun_intensity"])

    def test_generated_and_legacy_preserve_legacy_mapping(self):
        self.assertEqual(make(dict(environment={}, lighting={})), {})
        r = report()
        r["environment"].update(source="planet_settings", sun_color_linear=[.5,2.,1.])
        job = make(r)
        self.assertEqual(job["sun_rgb"], [.25,1.,.5])
        self.assertEqual(job["sun_angle"], 2.)
        self.assertNotIn("sky_colors", job)
        self.assertNotIn("mist", job["fog"])

    def test_lamp_scale_shares_key_exposure(self):
        lights = [dict(intensity=34.), dict(intensity=65536.)]
        lamps = local_light_preview(lights, dict(exposure_adaptation=2.))
        self.assertAlmostEqual(lamps[0]["candela"], 3.1)
        self.assertEqual(lamps[1]["candela"], 500.)
        self.assertNotIn("candela", lights[0])
