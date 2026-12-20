import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import export_scene
from reference_alignment import improves, match_reference, _tiles, propose


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root/"Mission_reference"
        self.folder.mkdir()
        self.profile = dict(model="captured_surface_v1", gain=[1.,1.,1.])
        self.job = dict(camera=[1.,2.,3.,4.,5.,6.], vertical_fov=55., aspect_ratio=16/9,
                        sky_colors=self.profile)
        self.frame = np.tile(np.linspace(35, 205, 320)[None,:,None], (180, 1, 3))
        self.game = self.image("Game.png", self.frame)
        self.before = self.image("before.png", self.frame*.7)
        self.trial = self.image("trial.png", self.frame*.96)
        ctx = patch.dict(os.environ, {"HD2_SCENE_SKIP_REFERENCE": "0"})
        ctx.start()
        self.addCleanup(ctx.stop)

    def image(self, name, arr):
        path = self.root/name
        Image.fromarray(arr.astype(np.uint8)).save(path)
        return path

    def run_match(self):
        return match_reference({}, self.root, self.folder, self.job)

    def test_accept_both_partitions_only(self):
        with patch("reference_alignment._render", side_effect=[self.before, self.trial]):
            result = self.run_match()
        self.assertEqual(result["status"], "accepted")
        self.assertGreater(min(result["gain"]), 1.)
        self.assertLess(result["trial"]["validation_mae"], result["before"]["validation_mae"])
        with patch("reference_alignment._render", side_effect=[self.before, self.before]):
            self.assertEqual(self.run_match()["status"], "no_improvement")

    def test_ignore_hud_and_refuse_unrelated_and_flat(self):
        target, train = _tiles(self.game, 16/9)
        with self.assertRaises(ValueError):
            propose(target, 255-target, train, [1.]*3)
        with self.assertRaises(ValueError):
            _tiles(self.game, 4/3)
        with self.assertRaises(ValueError):
            _tiles(self.image("black.png", self.frame*0.), 16/9)
        self.frame[:30] = 255.
        self.frame[85:170,125:195] = 0.
        cells, _ = _tiles(self.image("overlay.png", self.frame), 16/9)
        np.testing.assert_array_equal(target, cells)

    def test_backlit_scene_and_scarce_highlights(self):
        baseline = np.repeat(np.linspace(40., 215., 200)[:, None], 3, axis=1)
        train = np.arange(200) % 2 == 0
        target = baseline * np.where(baseline < 150., 1.2, .9)
        result = propose(target, baseline, train, [1.] * 3)
        self.assertGreater(min(result["gain"]), 1.)
        self.assertLess(max(np.multiply(result["gain"], result["highlight_gain"])), 1.)
        dark = baseline * .8
        self.assertEqual(propose(dark * 1.1, dark, train, [1.] * 3)["highlight_gain"], [1.]*3)

    def test_require_meaningful_improvement_on_unseen_tiles(self):
        before = dict(fit_mae=40., validation_mae=10.)
        for fit, validation in ((39.5, 5.), (20., 9.8), (20., 11.)):
            trial = dict(fit_mae=fit, validation_mae=validation)
            self.assertFalse(improves(dict(before=before, trial=trial)))

    def test_dim_sky_uses_linear_band_and_never_fits_validation_tiles(self):
        rows = np.linspace(18., 119., 200)
        baseline = np.repeat(rows[:, None], 3, axis=1)
        train = np.arange(len(rows)) % 2 == 0
        target = baseline * np.interp(rows, [43., 83.], [1.6, .82])[:, None]
        profile = self.profile | dict(gamma=[1.07]*3, contrast=.985)
        fit = propose(target, baseline, train, profile["gain"], profile)
        self.assertTrue(.005 <= fit["highlight_start"] < fit["highlight_end"] < .2)
        self.assertGreater(min(fit["gain"]), 1.)
        self.assertTrue(all(.5 <= x < 1. for x in fit["highlight_gain"]))
        target[~train] = 255.
        baseline[~train] = 0.
        changed = propose(target, baseline, train, profile["gain"], profile)
        for name in ("gain", "highlight_gain", "highlight_start", "highlight_end", "correlation"):
            self.assertEqual(fit[name], changed[name])
        self.assertGreater(changed["before"]["validation_mae"], fit["before"]["validation_mae"])

    def test_flat_correction_and_narrow_range_leave_band_unchanged(self):
        for high in (60., 115.):
            baseline = np.repeat(np.linspace(32., high, 200)[:, None], 3, axis=1)
            train = np.arange(len(baseline)) % 2 == 0
            fit = propose(baseline*1.08, baseline, train, [1.]*3, self.profile)
            self.assertNotIn("highlight_start", fit)
            self.assertNotIn("highlight_end", fit)
            self.assertEqual(fit["highlight_gain"], [1.]*3)

    def test_hdr_or_stale_and_failed_or_disabled_never_launch_gpu(self):
        record = dict(version=1, source="windows_graphics_capture", status="ok",
                      width=320, height=180, frame_offset_ms=-15., format="sdr_bgra8")
        with patch("reference_alignment._render") as render:
            for bad in (dict(status="failed"),dict(frame_offset_ms=-1150),dict(display_hdr=True),
                        dict(frame_offset_ms=1200),dict(format="unknown"),dict(frame_offset_ms=float("nan"))):
                (self.root/"reference.json").write_text(json.dumps(record|bad))
                self.assertEqual(self.run_match(), dict(status="unusable_reference"))
            os.environ["HD2_SCENE_SKIP_REFERENCE"] = "1"
            self.assertEqual(self.run_match()["status"], "disabled")
            render.assert_not_called()
        os.environ["HD2_SCENE_SKIP_REFERENCE"] = "0"
        (self.root/"reference.json").write_text(json.dumps(record))
        with patch("reference_alignment._render", return_value=self.game):
            self.assertEqual(self.run_match()["status"], "already_close")

    def test_corrupt_or_oversized_reference_never_blocks_map_verification(self):
        report = dict(lighting={})
        with patch("reference_alignment._tiles", side_effect=Image.DecompressionBombError("too large")):
            self.assertFalse(export_scene._match_reference({}, self.folder, self.job, report, None))
        self.assertEqual(report["lighting"]["reference"]["status"], "skipped")

    def test_apply_and_reverify_or_restore_original_map_and_job(self):
        output = self.root/"Scene.umap"
        for fail in (True,False):
            data = dict(self.job)
            report = dict(lighting={})
            output.write_bytes(b"original")
            calls = []

            def fake_engine(cfg, job, verify, *, apply_reference=False):
                calls.append((verify, apply_reference))
                if apply_reference:
                    output.write_bytes(b"adjusted")
                if verify and fail:
                    raise RuntimeError("Saved volume mismatch")

            with patch("reference_alignment._render", side_effect=[self.before,self.trial]), \
                    patch("export_scene.unreal", side_effect=fake_engine):
                applied = export_scene._match_reference({}, self.folder, data, report, output)
            self.assertEqual(calls, [(False,True),(True,False)])
            self.assertEqual(bool(applied), not fail)
            self.assertEqual(output.read_bytes(), b"original" if fail else b"adjusted")
            self.assertEqual(export_scene.read(self.folder/"job.json"), data)
            self.assertEqual("baseline_gain" in data["sky_colors"], not fail)
            self.assertEqual(report["lighting"]["reference"]["status"], "restored" if fail else "applied")
