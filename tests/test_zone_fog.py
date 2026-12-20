"""Build 25480438 weather-plane and zone-fog regression fixtures."""
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from generation_config import DLRecord
import zone_fog as fog


def _brush(low, high, slot=2):
    # A single ZoneSettings draw including a color override at property+28.
    values = {0xae157c82: 0., 0x60852f5b: 9., 0x0c1b9a7f: 2.5, 0xd1935ea1: 175.,
              0x65330240: high, 0x88b59066: low, 0x6f2ac11b: .5, 0x3ee30462: .65}
    blob = bytearray(0x68 + len(values)*32)
    struct.pack_into("<QQ", blob, 0x40, 0x50, 1)
    struct.pack_into("<QQQ", blob, 0x50, fog._ZONE_MAT, 0x68, len(values))
    for i, (key, value) in enumerate(values.items()):
        struct.pack_into("<If20xI", blob, 0x68+32*i, key, value, slot if key == 0xae157c82 else 0)
    return DLRecord(bytes(blob), 0, 0, len(blob))


def _palette():
    blob = bytearray(0xd4)
    struct.pack_into("<3f", blob, 0x74, .5, .75, .875)
    return DLRecord(bytes(blob), 0, 0, len(blob))


def _plane():
    return dict(density=.8, height_m=40., curve=1., albedo_lerp=0., dustiness=0.,
                color=[.533333, .737255, .827451])


class ZoneFogTests(unittest.TestCase):
    def test_original_ionic_brush_does_not_emit_even_with_nonzero_dust(self):
        brushes = fog._brushes([_brush(0., 0.)], [1], {}, (0, _palette()))
        self.assertEqual(brushes, [])
        with self.assertRaises(ValueError):
            fog._brushes([_brush(.1, .2, 9)], [1], {}, (0, _palette()))
        with self.assertRaises(ValueError):
            fog._brushes([_brush(.1, .2)], [0], {}, (0, _palette()))

    def test_raw_weather_density_is_scaled_before_unorm_encoding(self):
        # A constant R=.25 on slice 1 gives amplitude .625. The other
        # noise sample (.5) affects both encoding channels independently.
        textures = np.full((2, 2), .25), np.full((2, 2), .5)
        with patch.object(fog, "_SIZE", 8):
            color, params = fog._render(_plane(), [], None, np.ones(3), None, textures)
        alpha = np.sqrt(.8*.625*.2*(.7+.3*.5**1.5))
        height = .625*(.6+.5*.5**1.5)
        np.testing.assert_array_equal(color[4,4], [136, 188, 211, round(alpha*255)])
        np.testing.assert_array_equal(params[4,4], [round(height*255), 42, 128, 0])
        np.testing.assert_array_equal(color[0,0], np.zeros(4))
        self.assertEqual(color.dtype, np.uint8)
        self.assertLess((color[4,4,3]/255.)**2/6., .02)

    def test_zone_row_zero_faces_game_positive_y(self):
        grid = np.full((8, 8), 0x1f07f, dtype="<u4")
        grid[:4, :4] = (1 << 27) | (31 << 12)
        grid[:4, 4:] = (1 << 22) | (12 << 12) | (19 << 7)
        weights = fog._weights(grid, [0, 1], 4)
        np.testing.assert_allclose(weights[1][:2], [[1., 1., 19./31., 19./31.]]*2)
        np.testing.assert_array_equal(weights[1][2:], 0.)
        np.testing.assert_array_equal(weights[0][2:], 0.)
        grid[-1, -1] = (30 << 12) | (5 << 7)
        with self.assertRaises(ValueError):
            fog._weights(grid, [0, 1], 4)

    def test_fog_color_and_parameters_are_density_weighted(self):
        brush, = fog._brushes([_brush(.5, .5)], [1], {}, (0, _palette()))
        self.assertEqual(brush["color"], [.5, .75, .875])
        grid = np.full((8, 8), 31 << 12, dtype="<u4")
        with patch.object(fog, "_SIZE", 8):
            c, p = fog._render(_plane(), [brush], grid, np.array([1., .5, .25]), None,
                               (np.full((2, 2), .25), np.zeros((2, 2))))
        # The zone PS premultiplies by .5, then the finalizer multiplies
        # its RGB by the combined zone density (.5) once more.
        expected = .5*np.array(_plane()["color"]) + .25*np.array([.5, .375, .21875])
        np.testing.assert_allclose(c[4,4,:3]/255., expected, atol=.5/255.)
        np.testing.assert_allclose(p[4,4]/255., [.6*17./40., 1.75/6., .5, .325], atol=.5/255.)

    def test_wind_response_is_applied_after_brush_accumulation(self):
        b, = fog._brushes([_brush(.5, .5)], [1], {}, (0, _palette()))
        brushes = [dict(b, low=.125, high=.125, wind=.1), dict(b, wind=.8)]
        grid = np.full((8, 8), 31 << 12, dtype="<u4")
        with patch.object(fog, "_SIZE", 8):
            c, p = fog._render(None, brushes, grid, np.ones(3), None, (np.zeros((2, 2)),)*2)
        # Combined response .66 saturates at one in still air.
        expected = [.625*.5, .625*.75, .625*.875, np.sqrt(.625*.2*.7)]
        np.testing.assert_allclose(c[4, 4]/255., expected, atol=.5/255.)
        np.testing.assert_allclose(p[4, 4]/255., [.6*9./40., 2.5/6., .66, .65], atol=.5/255.)

    def test_invalid_missing_or_unverified_source_does_not_emit_files(self):
        with TemporaryDirectory() as folder:
            report = dict(build=25480438, environment={})
            self.assertIsNone(fog.prepare_zone_fog(folder, folder, {}, report))
            self.assertFalse(report["lighting"]["zone_fog"]["enabled"])
            self.assertFalse(list(Path(folder).iterdir()))

    def test_ambiguous_capture_skips_plane_but_timed_weather_keeps_its_own_phase(self):
        # All observations agree for two different plane densities.
        class Row:
            def __init__(self, key):
                self.key = key

            def u64(self, _):
                return self.key

        class Tables:
            def records(self, _):
                return [Row(1), Row(2)]

        steps = [dict(day="1", night="2", index=0, hold_seconds=10., transition_seconds=2.),
                 dict(day="2", night="1", index=2, hold_seconds=10., transition_seconds=2.)]
        env = dict(components=dict(
            time_of_day_utility=[dict(values=dict(night_amount=0.))],
            volumetric_clouds_dynamic=[dict(values=dict(weather_map_lerp=0., cloud_density_multiplier=1.,
                                                         cloud_coverage=1., cloud_start_height=1.))]))
        current = dict(fog_parameters=[300., 300.*.693147, 1.], near_ground_fog_height=4.,
                       near_ground_fog_curve=1., near_ground_fog_density=.1, near_ground_fog_noise_amount=1.,
                       fog_shadow_intensity=1., fog_noise_amount=1., near_ground_fog_color=[1.]*4)
        controls = {k: 1. for k in (0x98, 0x140, 0x144, 0x148, 0xb8, 0xac, 0x28, 0x2c, 0x34)}
        controls.update({0xb4: 0., 0xb0: 0., 0x13c: 4., 0x130: [1.]*3})
        def params(row, *_):
            return [row.key, 40., 1., 0., 0., 1., 1., 1.]
        info = {}
        with patch.object(fog, "_schedule", return_value=steps), patch.object(fog, "_controls"), \
             patch.object(fog, "_blend", return_value=controls), patch.object(fog, "_plane_controls", params):
            self.assertIsNone(fog._weather_plane(Tables(), 1, {}, (), env, current, info))
            self.assertIn("weather_plane_unresolved", info)
            # The sky was already modulated. Reconstruct the plane with the
            # earlier night blend and the original non-contiguous step IDs.
            timed = dict(scenario_id="0x0000000000000001", step_index=2, next_step_index=0,
                         phase_seconds=13., transition_amount=0., night_amount=.25)
            env.update(source="planet_settings", weather_phase=timed)
            plane = fog._weather_plane(Tables(), 1, {}, (), env, current, {})
            self.assertEqual(plane["density"], 1.75)
            for wrong in (dict(step_index=1), dict(phase_seconds=0.), dict(transition_amount=.5),
                          dict(scenario_id="0x0000000000000002"), dict(night_amount=-1.)):
                env["weather_phase"] = dict(timed, **wrong)
                with self.assertRaises(ValueError):
                    fog._weather_plane(Tables(), 1, {}, (), env, current, {})
            env["weather_phase"] = timed
            bad = dict(current, near_ground_fog_height=100.)
            self.assertIsNone(fog._weather_plane(Tables(), 1, {}, (), env, bad, {}))

    def test_local_generated_and_f9_match_when_fixtures_available(self):
        root = Path(__file__).resolve().parents[1]
        source = root/"captures"/"20261215_011453_965"
        generated = root/"build"/"visual-check"/"generated"
        folder = root/"build"/"visual-check"/"zone-fog"
        pattern, noise = folder/"9644ce7ba2fa4f84.raw", folder/"49da7f203b366092.raw"
        if not all(p.is_file() for p in (source/"environment.json", generated/"sky.json",
                                          pattern, noise, root/"settings.json")):
            self.skipTest("Optional local verification data unavailable")
        from environment_settings import resolve_lighting
        settings = json.loads((root/"settings.json").read_bytes())
        textures = (np.fromfile(pattern, "u1", 128*128, offset=21845).reshape(128, 128),
                    np.fromfile(noise, "u1", 256*256*4).reshape(256, 256, 4)[:, :, 0])
        samples = [a.astype("f4")/255. for a in textures]
        images = []
        with TemporaryDirectory() as temp, patch.object(fog, "_noise", return_value=samples):
            for p in (source, generated):
                scene = json.loads((p/"scene.json").read_bytes())
                lights, environment = resolve_lighting(p, scene)
                report = dict(build=scene["build"], lighting=lights, environment=environment)
                result = fog.prepare_zone_fog(p, temp, settings, report)
                info = lights["zone_fog"]
                self.assertIsNotNone(result, info)
                self.assertTrue(info["approximate"])
                self.assertEqual(info["active_zone_brushes"], 0)
                self.assertAlmostEqual(info["weather_plane"]["density"], .8)
                self.assertEqual(info["weather_plane"]["height_m"], 40.)
                images.append(tuple(Path(result[k]).read_bytes() for k in ("color_file", "parameters_file")))
                self.assertEqual(len(images[-1][0]), result["width"]*result["height"]*4)
        self.assertEqual(images[0], images[1])
        # The captured camera is at (+142.07, -105.53) in game metres.
        rgba, params = (np.frombuffer(data, "u1").reshape(512, 512, 4)[282, 291] for data in images[0])
        np.testing.assert_array_equal(rgba, [136, 188, 211, 73])
        np.testing.assert_array_equal(params, [122, 42, 128, 0])
