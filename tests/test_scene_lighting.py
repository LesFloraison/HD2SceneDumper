import unittest
from copy import deepcopy

from scene_lighting import bind_ground_mist, configure_lighting, local_light_preview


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

    def test_ground_mist_requires_real_heights_and_replaces_only_secondary_fog(self):
        for height_file in ("height.u16", None):
            r = report()
            fog = r["environment"]["components"]["fog"][0]["values"]
            fog.update(near_ground_fog_color=[.8,.9,1.,1.], near_ground_fog_noise_amount=.8,
                       near_ground_fog_curve=2.)
            job = make(r)
            job["terrain"] = dict(height_file=height_file)
            bind_ground_mist(job, r)
            self.assertEqual(job["fog"]["density"], .01)
            self.assertNotIn("ground_profile", job["fog"]["mist"])
            if not height_file:
                self.assertNotIn("ground_mist", job["fog"])
                self.assertGreater(job["fog"]["mist"]["second_density"], 0.)
                continue
            profile = job["fog"]["ground_mist"]
            self.assertEqual(job["fog"]["mist"]["second_density"], 0.)
            self.assertEqual((profile["height_m"], profile["curve"], profile["density_per_m"]), (4.,2.,.25))
            self.assertAlmostEqual(profile["noise_weight"], .7598181818)
            self.assertEqual(r["lighting"]["ground_mist"]["radiance"], profile["radiance"])
            self.assertTrue(all(0 < v <= 8 for v in profile["radiance"]))

    def test_zero_or_bad_near_fog_never_masks_terrain(self):
        for key, bad in (("near_ground_fog_density", 0.), ("near_ground_fog_height", float("nan")),
                         ("near_ground_fog_color", [0., -1., 0.])):
            r = report()
            fog = r["environment"]["components"]["fog"][0]["values"]
            fog["near_ground_fog_color"] = [1.]*3
            fog[key] = bad
            job = make(r)
            job["terrain"] = dict(height_file="height.u16")
            bind_ground_mist(job, r)
            self.assertNotIn("ground_mist", job["fog"])

    def test_identical_verified_inputs_produce_identical_lighting(self):
        from tests.test_atmosphere_lookup import mission
        for day in (False, True):
            env, camera = mission(day)
            env["components"]["atmosphere"][0]["scattering"] = {"mie_g":.5}
            env["components"]["fog"][1]["height_fog_ue"] = {"density":.01}
            jobs = []
            for name in ("planet_settings", "main_world_shading_environment"):
                r = dict(lighting={"sun_direction":env["main_light"]["direction"]},
                         environment=dict(env, source=name, sun_evidence={"direction_verified":True}))
                job = dict(camera=camera)
                configure_lighting(job, r)
                lookup = r["lighting"]["atmosphere_lookup"]
                self.assertAlmostEqual(lookup["camera_game_m"][2], camera[2]/100.)
                self.assertEqual(lookup["model"], "static_atmosphere_25480438")
                self.assertTrue(all(0 <= x <= 8 for x in job["fog"]["color"]))
                jobs.append(job)
            self.assertEqual(*jobs)

    def test_weather_volumes_work_without_a_second_height_layer(self):
        from tests.test_atmosphere_lookup import mission
        env, camera = mission(False)
        env.update(source="main_world_shading_environment")
        env["components"]["atmosphere"][0]["scattering"] = {"mie_g":.5}
        env["components"]["fog"][1]["height_fog_ue"] = {"density":.01}
        report = dict(lighting={}, environment=env)
        volume = dict(color_file="color.rgba", parameters_file="params.rgba", width=512, height=512)
        job = dict(camera=camera, terrain={"height_file":"height.u16"})
        configure_lighting(job, report)
        bind_ground_mist(job, report, volume)
        profile = job["fog"]["ground_mist"]
        self.assertEqual(profile["density_per_m"], 0.)
        self.assertEqual(profile["volume"]["color_file"], "color.rgba")
        self.assertNotIn("light_rgb", volume)
        self.assertTrue(all(0. < c <= 8. for c in profile["volume"]["light_rgb"]))
        self.assertTrue(0 <= job["sky_colors"]["sky_weight"] <= 1)
