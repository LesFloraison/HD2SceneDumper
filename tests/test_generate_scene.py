"""Offline runner regression tests. These don't launch HellForge or UE."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import generate_scene as runner
from generation_passes import pass_seed
from generation_seed import decode_seed


class TestRunner(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.hf = self.root / "hf"
        (self.hf / "mods").mkdir(parents=True)
        self.run = self.hf / "logs/sessions" / ("a" * 32)
        self.run.mkdir(parents=True)
        self.output = self.root / "fresh"
        self.output.mkdir()
        self.start = dict(event="started", profile="scene-lab", runId=self.run.name,
                          war="open", run=str(self.run))
        self.example = runner.ROOT / "examples/seeds/20261213_020622_348.json"
        self.seed = runner.resolve_input(self.hf, None, str(self.example))["seed"]

    def test_input_without_history(self):
        self.assertEqual(decode_seed(self.seed)["mission_seed"], 0x2392a894)
        self.assertEqual(runner.resolve_input(self.hf, None, self.seed), {"seed": self.seed})
        self.assertFalse((self.hf / "logs/sessions" / self.run.name / "engine-logs").exists())

    def test_tables_only_request_omits_mission_input(self):
        (self.run / "session.log").write_text("game build 25480438, Local PlayFab on, multiplayer off")
        runner.request(self.output, self.run, None, 0, (0., 0.))
        self.assertEqual((self.output / "request.txt").read_text().splitlines(), [self.run.name, "tables"])

    def test_isolated_session(self):
        self.assertEqual(runner.session_path(self.start, self.hf), self.run)
        for wrong in (dict(runId=".."), dict(profile="default"), dict(war="live"), dict(run=str(self.root))):
            with self.assertRaises(RuntimeError):
                runner.session_path(self.start | wrong, self.hf)
        for status in ("preparing", "observing", "observed", "failed"):
            runner.save(self.run / "result.json", {"status": status})
            self.assertEqual(runner.ended(self.run), status in ("observed", "failed"))
        (self.run / "session.log").write_text("game build 25480438, Local PlayFab on, multiplayer on")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            runner.request(self.output, self.run, self.seed, 2500, (0., 0.))
        self.assertFalse((self.output / "request.txt").exists())

    def test_request_lifetime_and_cleanup_on_error(self):
        log = self.run / "session.log"
        log.write_text("game build 25480438, Local PlayFab on, multiplayer off")
        (self.run / f"mod-{runner.MOD}.log").write_text("Generation failed: invalid level")
        dll = self.root / "test.dll"
        dll.write_bytes(b"test")
        calls = []

        def launch(args, **kwargs):
            self.assertIn("play", args)
            self.assertEqual(args[args.index("--multiplayer")+1], "no")
            self.assertFalse((self.output / "request.txt").exists())
            kwargs["stdout"].write(json.dumps(self.start).encode())

        def cli(exe, *args):
            calls.append(args)
            self.assertEqual(args[0:3], ("stop", "--run", self.run))
            self.assertFalse((self.output / "request.txt").exists())
            runner.save(self.run / "result.json", dict(status="observed"))

        with patch.object(runner, "ROOT", self.root), patch.object(runner, "prepare_profile"), \
                patch.object(runner, "build_generator", return_value=dll), \
                patch.object(runner, "cli_call", side_effect=cli), \
                patch.object(runner.subprocess, "check_output", return_value=b""), \
                patch.object(runner.subprocess, "run", side_effect=launch):
            with self.assertRaisesRegex(RuntimeError, "invalid level"):
                runner.generate(self.hf, self.output, self.seed, 2500, (0, 0), 3)
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.hf / "mods/hd2-forward").exists())

    def test_archive_preserves_first_source(self):
        relative = Path("backend/mission-bodies/012345678-Operation_Mission_Start.json")
        body = self.run / relative
        body.parent.mkdir(parents=True)
        body.write_text("{}")
        archive = self.root / "archive"
        (self.run / "unrelated").write_text("not needed")
        runner.archive_inputs(self.hf, archive)
        body.write_text("changed")
        runner.archive_inputs(self.hf, archive)
        self.assertEqual((archive / self.run.name / relative).read_text(), "{}")
        self.assertFalse((archive / self.run.name / "unrelated").exists())

    def test_failed_launch_recovery_only_stops_verified_session(self):
        play = self.output / "play.json"
        with patch.object(runner, "cli_call") as cli:
            for info in ({}, self.start | {"profile": "other"}, self.start | {"run": str(self.hf)}):
                runner.save(play, info)
                runner.stop_generation("cli", self.hf, self.output, None)
            cli.assert_not_called()
            runner.save(play, self.start)
            with self.assertRaisesRegex(RuntimeError, "cleanup"):
                runner.stop_generation("cli", self.hf, self.output, None)
            cli.assert_called_once_with("cli", "stop", "--run", self.run, "--wait", "yes")

    def test_partial_scene_cannot_complete_generation(self):
        path = self.output / "scene.json"
        info = dict(session=self.run.name, build=runner.BUILD, test_only=False, units=[{}],
                    nodes_file="nodes.json", terrain=False)
        runner.save(path, info)
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            runner.check_scene(path, self.run)
        runner.save(path, info | {"terrain": True})
        with self.assertRaisesRegex(RuntimeError, "terrain.json"):
            runner.check_scene(path, self.run)
        runner.save(path, info | {"session": "other"})
        with self.assertRaisesRegex(RuntimeError, "session"):
            runner.check_scene(path, self.run)

    def test_logged_seed_and_prng_are_independent_checks(self):
        fields = decode_seed(self.seed)
        seed = fields["mission_seed"]
        row = dict(op=7, name="generate_routes", state=pass_seed(seed, "generate_routes"))
        trace = dict(initial=seed, effective=seed, restarts=0, selected_objectives=fields["objective_ids"],
                     attempts=[dict(seed=seed, restarts=0, passes=[row])])
        runner.save(self.output / "pass_trace.json", trace)
        log = self.run / "engine-logs/console.txt"
        log.parent.mkdir()
        log.write_text("[LevelGeneration] Setting up minimap generation using the " + self.seed)
        with self.assertRaisesRegex(ValueError, "differs"):
            runner.evidence(self.run, self.output, self.seed)
        log.write_text("[LevelGeneration] Setting up level generation with seed " + self.seed)
        result = runner.evidence(self.run, self.output, self.seed)
        self.assertTrue(result["verified"])
        self.assertEqual(result["unsampled"], ["grid", "route"])
        path = self.output / "route_trace.jsonl"
        path.write_text("{}")
        result = runner.evidence(self.run, self.output, self.seed)
        self.assertTrue(result["random_states_match"])
        self.assertFalse(result["verified"])
        path.unlink()
        row["state"] += 1
        runner.save(self.output / "pass_trace.json", trace)
        result = runner.evidence(self.run, self.output, self.seed)
        self.assertTrue(result["input_matches"])
        self.assertFalse(result["verified"])
