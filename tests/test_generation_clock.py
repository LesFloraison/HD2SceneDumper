from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from generation_clock import _advance_clock, clock_context, clock_times, main


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.base = 84024080
        self.frames = dict(war_time_at_start=self.base, first_sky_frame=0,
                           frame_seconds=[.125, .125, .125],
                           syncs=[dict(frame=0, backend_elapsed_ticks=19_999_999)])

    def test_quantize_server_only_once(self):
        q = clock_times(**self.frames)
        self.assertEqual(q["sky_start_seconds"], self.base + 1.125)
        # At t1 the target is origin+1.25 and the rate is 0.125.
        self.assertEqual(q["war_seconds"], self.base + 1.169921875)
        packets = [dict(frame=0, secondsSinceStart=self.base + 1)]
        self.assertEqual(q, clock_times(**dict(self.frames, syncs=packets)))
        packets = [dict(frame=0, backend_elapsed_ticks=20_000_000)]
        self.assertEqual(q["war_seconds"] + 1, clock_times(**dict(self.frames, syncs=packets))["war_seconds"])

    def test_signed_rate_and_snap(self):
        for error, rate in ((-299., 0.), (-10., 0.), (-5., .5), (0., 0.),
                            (.5, .5), (60., 60.), (299., 60.)):
            self.assertEqual(_advance_clock(self.base, self.base + error, .125), self.base + rate/8)
        for error in (-301., -300., 300., 301.):
            self.assertEqual(_advance_clock(self.base, self.base + error, .125), self.base + error)

    def test_sync_precedes_update_and_dynamic_rate(self):
        syncs = [*self.frames["syncs"], dict(frame=2, secondsSinceStart=self.base+2)]
        source = dict(self.frames, syncs=syncs, first_sky_frame=1, synchronized_from_frame=2)
        q = clock_times(**source)
        self.assertEqual(q["sky_start_seconds"], self.base + 1.25)
        self.assertEqual(q["war_seconds"], self.base + 1.359375)
        self.assertEqual(clock_times(**dict(source, synchronized_from_frame=3))["war_seconds"],
                         self.base + 2.125)
        # A long uniform sequence has a steady lag of one second minus dt.
        source = dict(self.frames, frame_seconds=[1/64] * 2048)
        q = clock_times(**source)
        self.assertAlmostEqual(self.base + 33 - q["war_seconds"], 1 - 1/64, delta=1.e-6)

    def test_export_consumed_by_generator(self):
        from generate_independent import sky_inputs

        source = dict(self.frames, territory_index=178, active_sky_slots=[0])
        result = clock_context(**source)
        self.assertEqual(result["mission_start_elapsed_ms"], 1125)
        self.assertEqual(result["view_elapsed_ms"], 1170)
        config = Mock()
        config.territory.return_value.u32.return_value = 0
        exact = sky_inputs(config, dict(planet_settings=1, flag_c5=0), source)
        self.assertEqual(exact, dict(territory_index=178, **clock_times(**self.frames)))
        for invalid in (dict(view_elapsed_ms=100), dict(territory_index=-1), dict(active_sky_slots=[1, 1])):
            with self.assertRaises(ValueError):
                sky_inputs(config, dict(planet_settings=1, flag_c5=0), dict(source, **invalid))
        q = sky_inputs(config, dict(planet_settings=1, flag_c5=0), result)
        self.assertEqual(q["territory_index"], 178)
        for key, t in clock_times(**self.frames).items():
            self.assertAlmostEqual(q[key], t, delta=.0005)

        with tempfile.TemporaryDirectory() as tmp:
            inp, out = Path(tmp)/"clock.json", Path(tmp)/"context.json"
            inp.write_text(json.dumps(source), encoding="utf-8")
            with patch.object(sys, "argv", ["generation_clock.py", "--source", str(inp), "--output", str(out)]):
                main()
                self.assertEqual(json.loads(out.read_bytes()), result)
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    main()

    def test_reject_incomplete_or_ambiguous_clock(self):
        zero = self.frames["syncs"][0]
        for bad in (dict(syncs=[]), dict(syncs=[zero, zero]), dict(syncs=[dict(zero, frame=1)]),
                    dict(syncs=[dict(zero, secondsSinceStart=5)]), dict(first_sky_frame=3),
                    dict(frame_seconds=[]), dict(frame_seconds=[-.1]),
                    dict(frame_seconds=[float("nan")]), dict(frame_seconds=[True]),
                    dict(synchronized_from_frame=4), dict(war_time_at_start=-1),
                    dict(syncs=[zero, dict(frame=1, secondsSinceStart=400)])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                clock_times(**dict(self.frames, **bad))
        with self.assertRaises(ValueError):
            clock_context(**self.frames, territory_index=0, active_sky_slots=[0, 0])
