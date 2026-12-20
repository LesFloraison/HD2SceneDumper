import copy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from cloud_rendering import bind_cloud_pattern, resolve_clouds


class CloudRenderingTest(unittest.TestCase):
    def setUp(self):
        self.dynamic = dict(cloud_start_height=400, cloud_height_mult=.5,
                            cloud_coverage=.75, cloud_density_multiplier=.5,
                            cloud_offset0=[.9, .25], cloud_offset1=[.1, .5],
                            weather_map_lerp=.25, high_alt_cloud_coverage=.4,
                            high_alt_cloud_sharpness=.2, high_alt_shadow_intensity=.05,
                            high_altitude_cloud_offset=[.3, .65])
        self.shadow = dict(cloud_shadows_enabled=True, cloud_shadows_density=1.5, cloud_shadows_opacity=.5)
        self.groups = dict(
            atmosphere=[dict(entity=10, values=dict(atmosphere_enabled=True),
                             scattering=dict(origin_altitude_m=500, atmosphere_height_km=20))],
            volumetric_clouds=[dict(entity=10, values=dict(clouds_enabled=True))],
            volumetric_clouds_lighting=[dict(entity=10, values=dict(cloud_color=[.3, .6, .8, 2]))],
            volumetric_clouds_dynamic=[dict(entity=32, values=self.dynamic)],
            volumetric_clouds_shadows=[dict(entity=32, values=self.shadow)])
        self.environment = dict(source="main_world_shading_environment", components=self.groups)

    def test_offset_wrap_and_cloud_shell_follow_recorded_values(self):
        original = copy.deepcopy(self.environment)
        job = resolve_clouds(self.environment)
        self.assertTrue(job["approximate"])
        self.assertTrue(job["low_layer"])
        self.assertEqual(job["bottom_km"], .9)
        self.assertEqual(job["depth_km"], 1.5)
        self.assertEqual(job["albedo"], [.3, .6, .8])
        self.assertAlmostEqual(job["layout_offset"][0], -.95)
        self.assertAlmostEqual(job["layout_offset"][1], .3125)
        self.assertAlmostEqual(job["shadow_strength"], .5 * (1 - math.exp(-1.5)))
        self.assertEqual(self.environment, original)
        self.dynamic.update(cloud_density_multiplier=.8, cloud_coverage=.85)
        overcast = resolve_clouds(self.environment)
        self.assertGreater(overcast["coverage_bias"], job["coverage_bias"])
        self.assertGreater(overcast["extinction_scale"], job["extinction_scale"])

    def test_zero_density_retains_only_an_active_upper_layer(self):
        self.dynamic.update(cloud_density_multiplier=0.)
        job = resolve_clouds(self.environment)
        self.assertFalse(job["low_layer"])
        self.assertGreater(job["bottom_km"], .9)
        self.assertEqual(job["layout_offset"], [-.3, .65])
        self.assertAlmostEqual(job["shadow_strength"], .02)
        self.dynamic.update(high_alt_cloud_coverage=0.)
        self.assertIsNone(resolve_clouds(self.environment))

    def test_disabled_or_unrelated_shadow_not_applied(self):
        self.shadow["cloud_shadows_enabled"] = False
        self.assertEqual(resolve_clouds(self.environment)["shadow_strength"], 0.)
        self.shadow["cloud_shadows_enabled"] = True
        self.groups["volumetric_clouds_shadows"][0]["entity"] += 1
        self.assertEqual(resolve_clouds(self.environment)["shadow_strength"], 0.)

    def test_computed_clouds_share_mapping_and_bound_oversaturated_coverage(self):
        self.dynamic.update(cloud_coverage=5., high_alt_cloud_coverage=1.25)
        captured = resolve_clouds(self.environment)
        self.assertAlmostEqual(captured["coverage_bias"], .1)
        self.assertEqual(captured["high_coverage"], 1.)
        self.environment["source"] = "planet_settings"
        for rows in self.groups.values():
            row, = rows
            row["entity"] = "computed_clouds" if row["entity"] == 32 else "computed_weather"
        computed = resolve_clouds(self.environment)
        self.assertEqual(computed, dict(captured, dynamic_entity="computed_clouds", lighting_entity="computed_weather"))
        self.assertEqual(self.dynamic["cloud_coverage"], 5.)
        self.dynamic["high_alt_cloud_coverage"] = 100.
        self.assertIsNone(resolve_clouds(self.environment))

    def test_reject_unavailable_ambiguous_and_invalid_data(self):
        self.assertIsNone(resolve_clouds({}))
        self.assertIsNone(resolve_clouds(dict(self.environment, source="planet_settings")))
        for field, value in (("cloud_coverage", float("nan")), ("cloud_start_height", -1),
                             ("cloud_height_mult", True), ("cloud_density_multiplier", float("inf"))):
            saved = self.dynamic[field]
            self.dynamic[field] = value
            self.assertIsNone(resolve_clouds(self.environment))
            self.dynamic[field] = saved
        for key in ("volumetric_clouds", "volumetric_clouds_dynamic", "volumetric_clouds_lighting", "atmosphere"):
            rows = self.groups.pop(key)
            self.assertIsNone(resolve_clouds(self.environment))
            self.groups[key] = rows + rows
            self.assertIsNone(resolve_clouds(self.environment))
            self.groups[key] = rows
        self.groups["volumetric_clouds"][0]["values"]["clouds_enabled"] = False
        self.assertIsNone(resolve_clouds(self.environment))

    def _bind(self, folder, job):
        cfg = dict(game=folder, filediver=Path(folder) / "filediver.exe")
        with patch("cloud_rendering._cache_version", return_value="tests"):
            bind_cloud_pattern(job, self.environment, cfg, folder, folder)

    def test_texture_transition_and_data_channels(self):
        a, b = "0x1234567890abcdef", "0xfedcba0987654321"
        self.dynamic.update(volumetric_cloud_weather_map0=a, volumetric_cloud_weather_map1=b,
                            high_alt_cloud_coverage=0.)
        job = resolve_clouds(self.environment)
        with TemporaryDirectory() as folder:
            images = Path(folder) / "tests" / "clouds"
            images.mkdir(parents=True)
            Image.new("RGBA", (4, 4), (200, 64, 0, 255)).save(images / (a + ".png"))
            Image.new("RGBA", (4, 4), (0, 64, 0, 255)).save(images / (b + ".png"))
            self._bind(folder, job)
            self.assertEqual(job["pattern_ids"], [a, b])
            with Image.open(job["pattern"]) as image:
                self.assertEqual(image.size, (512, 512))
                self.assertEqual(image.getpixel((4, 9)), (150, 38, 0, 0))

    def test_only_active_high_maps_needed_and_y_flipped(self):
        a, b = "0x1234567890abcdef", "0xfedcba0987654321"
        self.dynamic.update(cloud_density_multiplier=0., weather_map_lerp=1.,
                            volumetric_high_altitude_clouds1=a, volumetric_high_altitude_weather_map1=b,
                            high_altitude_cloud_coverage_offset=self.dynamic["high_altitude_cloud_offset"])
        job = resolve_clouds(self.environment)
        with TemporaryDirectory() as folder:
            images = Path(folder) / "tests" / "clouds"
            images.mkdir(parents=True)
            Image.new("L", (2, 2), 128).save(images / (a + ".png"))
            coverage = Image.new("L", (2, 2), 255)
            coverage.putpixel((0, 1), 0)
            coverage.save(images / (b + ".png"))
            self._bind(folder, job)
            self.assertAlmostEqual(job["extinction_scale"], .008 * .44 * .4 * 9)
            self.assertLessEqual(job["extinction_scale"], .016)
            with Image.open(job["pattern"]) as image:
                self.assertLess(image.getpixel((128, 128))[2], 2)
                self.assertEqual(image.getpixel((128, 384)), (0, 128, 128, 0))

    def test_mixed_sky_keeps_each_layers_coverage(self):
        a, b = "0x1234567890abcdef", "0xfedcba0987654321"
        self.dynamic.update(weather_map_lerp=0., volumetric_cloud_weather_map0=a,
                            volumetric_high_altitude_clouds0=b, volumetric_high_altitude_weather_map0=b,
                            high_altitude_cloud_coverage_offset=[0., 0.])
        with TemporaryDirectory() as folder:
            images = Path(folder) / "tests" / "clouds"
            images.mkdir(parents=True)
            Image.new("RGBA", (4, 4), (128, 0, 255, 255)).save(images / (a + ".png"))
            Image.new("L", (4, 4), 255).save(images / (b + ".png"))
            job = resolve_clouds(self.environment)
            self._bind(folder, job)
            with Image.open(job["pattern"]) as image:
                self.assertEqual(image.getpixel((0, 0)), (128, 0, 102, 0))

    def test_unsupported_missing_and_black_textures_keep_engine_pattern(self):
        a = "0x1234567890abcdef"
        self.dynamic.update(high_alt_cloud_coverage=0., weather_map_lerp=0.,
                            volumetric_cloud_weather_map0="../invalid")
        with TemporaryDirectory() as folder:
            invalid = resolve_clouds(self.environment)
            with patch("cloud_rendering._textures") as textures:
                self._bind(folder, invalid)
                textures.assert_not_called()
            self.assertEqual(invalid["pattern_fallback"], "missing_weather_inputs")
            self.dynamic.update(volumetric_cloud_weather_map0=a)
            missing = resolve_clouds(self.environment)
            with patch("cloud_rendering._textures", return_value={}):
                self._bind(folder, missing)
            self.assertEqual(missing["pattern_fallback"], "missing_weather_textures")
            failed = resolve_clouds(self.environment)
            with patch("cloud_rendering._textures", side_effect=OSError("not readable")), self.assertLogs(level="WARNING"):
                self._bind(folder, failed)
            self.assertEqual(failed["pattern_fallback"], "weather_texture_error")
            black = resolve_clouds(self.environment)
            Image.new("L", (1, 1), 0).save(Path(folder) / "tests" / "clouds" / (a + ".png"))
            self._bind(folder, black)
            self.assertEqual(black["pattern_fallback"], "empty_weather_textures")
            for job in (invalid, missing, failed, black):
                self.assertEqual(job["layout_source"], "ue_simple_volumetric_cloud")
                self.assertNotIn("pattern", job)
