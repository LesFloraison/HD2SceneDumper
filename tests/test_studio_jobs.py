"""Scene Studio input and queue checks. All external processes are test doubles."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from generation_seed import decode_seed, encode_seed, load_seed
from studio_jobs import Jobs, generate_args, plan_input, read, save


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
RECIPE = EXAMPLES / "seeds/20261213_020622_348.json"
SEED = load_seed(RECIPE)
FIELDS = decode_seed(SEED)


def config_stub():
    config = Mock(mission_rules=None, planets={FIELDS["planet_settings"]: None})
    config.planet.return_value.u32.return_value = FIELDS["planet_name_id"]
    config.territory.return_value.u32.return_value = 0
    config.parameters.return_value = {"map_type": 0, "region_name": "sandy"}
    return config


class StudioInputTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config_stub()

    def test_recipe_fields_and_exported_json_round_trip(self):
        recipe = read(RECIPE)
        explicit = dict(recipe, mission_id=FIELDS["mission_id"])
        del explicit["operation_settings_id"]
        for value in (recipe, explicit, " " + SEED.upper() + "\n", FIELDS, {"fields": FIELDS},
                      {"seed": SEED}, {"seed": SEED, "fields": FIELDS, "recipe": dict(recipe, difficulty=7)}):
            with self.subTest(value=value):
                plan = plan_input(dict(mode="seed", input=value), self.cfg, {})
                self.assertEqual(plan["fields"], FIELDS)
                self.assertEqual(plan["seed"], SEED)
                self.assertEqual(plan["parameters"]["map_type"], 0)
        self.assertEqual(plan_input(dict(input=recipe), self.cfg, {})["recipe"], recipe)

    def test_invalid_fields_paths_and_unsupported_modes_are_not_inputs(self):
        recipe = read(RECIPE)
        changed = dict(FIELDS, difficulty=5)
        for value in (None, str(RECIPE), "f3fb", "xyz", [], {"seed": SEED, "fields": changed},
                      dict(FIELDS, planet_name_id=0), dict(FIELDS, race=0),
                      dict(recipe, effect_ids=[0]*9), dict(recipe, effect_ids=[-1]),
                      dict(recipe, effect_ids=[True]), dict(recipe, effect_ids="3"),
                      dict(recipe, operation_settings_id=2**32), dict(recipe, operation_settings_id=False)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                plan_input(dict(input=value), self.cfg, {})
        with self.assertRaises(ValueError):
            plan_input(dict(mode="custom_command", input=SEED), self.cfg, {})

    def test_optional_clock_checks_territory_and_times(self):
        ctx = read(EXAMPLES / "contexts" / RECIPE.name)
        self.assertEqual(plan_input(dict(input=SEED, context=ctx), self.cfg, {})["context"], ctx)
        for context in (dict(ctx, view_elapsed_ms=0), dict(ctx, active_sky_slots=[0, 0])):
            with self.assertRaises(ValueError):
                plan_input(dict(input=SEED, context=context), self.cfg, {})
        self.cfg.territory.return_value.u32.return_value = 1
        with self.assertRaises(ValueError):
            plan_input(dict(input=SEED, context=ctx), self.cfg, {})

    @staticmethod
    def _request_pair():
        op = dict(planetIndex=152, warId=801, id=2, type=0, jointOperationId=-1, seed=1343994926,
                  difficulty=8, race=3, operationSettingsId=2807074392, missions=[dict(index=2, type=1)])
        start = dict(planetIndex=152, warId=801, operationId=2, missionIndex=2, regionIndex=-1,
                     territoryIndex=178, participants=["private-user"])
        war = dict(warId=801, status=dict(warId=801),
                   warInfo=dict(warId=801, planetInfos=[dict(index=152, settingsHash=572242261)]))
        return dict(create=dict(operations=[op]), start=start, war=dict(snapshot=war), effects=[])

    def test_request_pair_uses_snapshot_without_forwarding_participants(self):
        value = self._request_pair()
        plan = plan_input(dict(mode="requests", input=value), self.cfg, {})
        self.assertEqual(plan["seed"], SEED)
        self.assertEqual(plan["recipe"], read(RECIPE))
        self.assertNotIn("private-user", json.dumps(plan))
        with self.assertRaises(ValueError):
            plan_input(dict(mode="requests", input=dict(value, effects=[2**32])), self.cfg, {})

    def test_request_files_report_which_container_is_malformed(self):
        for key, bad, label in (("create", [], "Operation_Create"), ("create", {}, "Operation_Create"),
                                ("create", {"operations": [None]}, "Operation_Create"),
                                ("start", "file.json", "Operation_Mission_Start"),
                                ("start", {}, "Operation_Mission_Start"),
                                ("war", [], "战争数据 war"), ("war", {}, "战争数据 war"),
                                ("war", {"snapshot": None}, "war.snapshot"),
                                ("war", {"snapshot": {"status": []}}, "war.snapshot")):
            value = self._request_pair()
            value[key] = bad
            with self.subTest(key=key, bad=bad), self.assertRaisesRegex(ValueError, label):
                plan_input(dict(mode="requests", input=value), self.cfg, {})
        value = self._request_pair()
        value["create"]["operations"][0]["missions"] = [None]
        with self.assertRaisesRegex(ValueError, "内部字段"):
            plan_input(dict(mode="requests", input=value), self.cfg, {})

    def test_request_clock_must_belong_to_the_selected_territory_and_snapshot(self):
        value = self._request_pair()
        context = read(EXAMPLES / "contexts" / RECIPE.name)
        value["war"]["snapshot"]["status"]["time"] = context["war_time_at_start"]
        value["start"]["territoryIndex"] = context["territory_index"]
        args = dict(mode="requests", input=value, context=context)
        self.assertEqual(plan_input(args, self.cfg, {})["context"], context)
        for key in ("territory_index", "war_time_at_start"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "时钟上下文"):
                plan_input(dict(args, context={**context, key: context[key]+1}), self.cfg, {})

    def test_missing_local_war_and_mismatched_request_have_actionable_errors(self):
        value = self._request_pair()
        doc = dict(mode="requests", input=value)
        war = value.pop("war")["snapshot"]
        with patch("studio_jobs.frozen_war", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(ValueError, "战争快照 JSON"):
                plan_input(doc, self.cfg, {"game": "offline/game"})
        value["war"] = war
        value["start"]["operationId"] = 771
        with self.assertRaisesRegex(ValueError, "同一局"):
            plan_input(doc, self.cfg, {})
        value["start"]["warId"] = 999
        with self.assertRaisesRegex(ValueError, "战争 ID 不一致"):
            plan_input(doc, self.cfg, {})

    def test_cli_with_structured_opt_in_and_all_output_modes(self):
        out = Path("path with spaces/generated")
        plan = dict(parameters={"map_type": 2}, context={}, seed=SEED)
        opts = dict(density=3, credits=0, output="raw", intermediates=True, structured=False)
        with self.assertRaises(ValueError):
            generate_args("python", out, plan, opts)
        for mode, flag in (("ue", "--ue"), ("prepare", "--prepare-only"), ("raw", None)):
            args = generate_args("python", out, plan, dict(opts, output=mode, structured=True))
            self.assertEqual(args[args.index("--output")+1], str(out))
            self.assertEqual(args[args.index("--context")+1], str(out.parent / "context.json"))
            self.assertEqual(args[args.index("--forge-credits-chance")+1], "0")
            self.assertEqual(args[args.index("--density-tier")+1], "3")
            self.assertIn("--intermediates", args)
            self.assertIn("--experimental-structured", args)
            self.assertEqual(set(args).intersection({"--ue", "--prepare-only"}), {flag} if flag else set())


def verification(exact):
    counts = dict(reference=10, generated=10 if exact else 12, exact_matches=10 if exact else 9, exact=exact)
    terrain = dict(height=dict(different_samples=0, samples=99, max_abs_m=0))
    raw = dict(terrain=terrain, stamps=counts, scatter=dict(procedural=counts, static_trees=counts),
               level_units=counts)
    details = dict(ordered_stamps_exact=True, all_placed_unit_roots=counts)
    return dict(all_compared_records_exact=exact, history=dict(raw=raw, summary=details),
                ue=dict(inputs_exact=exact, instances=dict(counts, mesh_differences=[1, 2])))


class StudioQueueTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="studio unit tests ")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        external = patch("studio_jobs.subprocess")
        self.proc = external.start()
        self.addCleanup(external.stop)
        self.proc.run.return_value.returncode = 0
        self.cfg = config_stub()
        # The seven-field recipe and recorded subfaction can differ.
        self.logged = encode_seed(dict(FIELDS, subfaction=7))
        self.f9 = dict(id="20261213_020622_348", density_tier=3, terrain=True,
                       test_only=False, source_available=True, status="verified_import",
                       source_report=dict(seed=self.logged, recipe=read(RECIPE)))
        self.gt = root / "captures" / self.f9["id"]
        self.gt.mkdir(parents=True)
        save(self.gt / "report.json", dict(level="Mission_Ref", verified=True))
        self.out = root / "build/older run"
        self.out.mkdir(parents=True)
        self.manifest = dict(seed=self.logged, density_tier=3, source="independent_generation")
        save(self.out / "independent.json", self.manifest)
        save(self.out / "report.json", dict(level="Mission_Gen", verified=True))
        self.studio = SimpleNamespace(
            root=root, settings=dict(python="pythonw.exe", engine=str(root / "Engine")),
            plan=lambda d: plan_input(d, self.cfg, {}), capture=lambda key: self.f9,
            captures=lambda: [dict(test_only=True), dict(self.f9, status="capturing"), self.f9],
            output_id=lambda p: p.relative_to(root).as_posix(), output_path=lambda _: self.out)
        self.jobs = self._jobs()

    def _jobs(self):
        jobs = Jobs(self.studio)
        self.addCleanup(jobs.pool.shutdown)
        self.addCleanup(jobs.launcher.shutdown)
        return jobs

    def _finish(self, **data):
        key = self.jobs.submit(data)["id"]
        self.jobs.futures[key].result(timeout=5)
        return self.jobs.get(key)

    def test_invalid_options_rejected_before_job_or_subprocess(self):
        with self.assertRaises(ValueError):
            self.jobs.submit(dict(action="run arbitrary command"))
        for options in (dict(credits=True), dict(credits=101), dict(density=-1), dict(density=4),
                        dict(output="../../escape")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.jobs.submit(dict(action="generate", input=SEED, **options))
        self.assertEqual(self.jobs.list(), [])
        self.assertEqual(list(self.jobs.base.iterdir()), [])
        self.proc.run.assert_not_called()

    def test_generate_checks_the_preview_before_creating_any_run(self):
        for expected in (self.logged, "stale", "", None, [SEED]):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, "预览"):
                self.jobs.submit(dict(action="generate", input=read(RECIPE), expected_seed=expected))
        self.assertEqual(self.jobs.list(), [])
        self.assertEqual(list(self.jobs.base.iterdir()), [])
        self.proc.run.assert_not_called()
        task = self._finish(action="generate", input=read(RECIPE), output="raw",
                            expected_seed=" " + SEED.upper() + "\n")
        self.assertEqual(task["status"], "done")
        args = self.proc.run.call_args.args[0]
        self.assertEqual(args[args.index("--seed")+1], SEED)
        self.assertNotIn("--ue", args)

    def test_closed_queue_does_not_leave_a_permanently_active_job(self):
        self.jobs.pool.shutdown()
        with self.assertRaises(RuntimeError):
            self.jobs.submit(dict(action="generate", input=SEED))
        self.assertFalse(self.jobs.active())
        self.assertEqual(self.jobs.list()[0]["status"], "failed")
        self.proc.run.assert_not_called()

    def test_verify_preserves_full_log_seed_and_density_not_caller_overrides(self):
        def fake(args, **kwargs):
            if "generate_independent.py" in args:
                folder = Path(args[args.index("--output")+1])
                folder.mkdir()
                save(folder / "independent.json", self.manifest)
                save(folder / "report.json", dict(verified=True, level="Mission_Gen"))
            if "verify_independent.py" in args:
                save(Path(args[args.index("--output")+1]), verification(False))
                return SimpleNamespace(returncode=1)
            return SimpleNamespace(returncode=0)
        self.proc.run.side_effect = fake
        task = self._finish(action="verify", capture=self.f9["id"], density=0, output="raw", input=SEED)
        self.assertEqual(task["status"], "different")
        self.assertEqual(task["result"]["instances"], dict(reference=10, generated=12, exact_matches=9, exact=False))
        self.assertTrue(task["result"]["ordered"])
        self.assertEqual(task["result"]["terrain"]["height"]["total"], 99)
        folder = self.jobs.folder(task["id"])
        self.assertEqual(read(folder / "input.json")["seed"], self.logged)
        check, generate, verify = [call.args[0] for call in self.proc.run.call_args_list]
        self.assertIn("-Wait", check)
        self.assertIn("-Check", check)
        self.assertEqual(generate[generate.index("--seed")+1], self.logged)
        self.assertEqual(generate[generate.index("--density-tier")+1], "3")
        self.assertEqual(Path(generate[0]).name.lower(), "python.exe")
        self.assertIn("--ue", generate)
        self.assertNotIn(str(self.gt), generate)
        self.assertEqual(verify[verify.index("--history")+1], str(self.gt))
        self.assertIn("--ue", verify)
        self.assertNotIn("--control", verify)
        self.assertTrue(all(not call.kwargs.get("shell") for call in self.proc.run.call_args_list))

    def test_compare_accepts_differences_only_with_matching_report(self):
        def fake(args, **kwargs):
            if "verify_independent.py" not in args:
                return SimpleNamespace(returncode=0)
            if exact is not None:
                save(Path(args[args.index("--output")+1]), verification(exact))
            return SimpleNamespace(returncode=code)
        self.proc.run.side_effect = fake
        for code, exact, expected in ((0, True, "done"), (1, False, "different"), (1, True, "failed"),
                                      (0, False, "failed"), (1, None, "failed"), (2, False, "failed")):
            with self.subTest(code=code, exact=exact):
                task = self._finish(action="compare", capture=self.f9["id"], output_id="existing")
                self.assertEqual(task["status"], expected)
        self.assertFalse(any("generate_independent.py" in c.args[0] for c in self.proc.run.call_args_list))

    def test_pair_rejects_wrong_capture_seed_density_source_or_unverified_ue(self):
        for change in (dict(test_only=True), dict(terrain=False), dict(density_tier=None),
                       dict(source_available=False, source_error="missing")):
            with self.subTest(change=change), patch.dict(self.f9, change), self.assertRaises(ValueError):
                self.jobs.submit(dict(action="verify", capture=self.f9["id"]))
        for change in (dict(seed=SEED), dict(density_tier=2), dict(source="capture")):
            save(self.out / "independent.json", dict(self.manifest, **change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.jobs.submit(dict(action="compare", capture=self.f9["id"], output_id="existing"))
        save(self.out / "independent.json", self.manifest)
        save(self.out / "report.json", dict(verified=False))
        with self.assertRaises(ValueError):
            self.jobs.submit(dict(action="preview", capture=self.f9["id"], output_id="existing"))
        self.proc.run.assert_not_called()

    def test_zero_exit_requires_a_valid_and_consistent_ue_report(self):
        def fake(args, **kwargs):
            if "verify_independent.py" in args:
                doc = verification(True)
                doc["ue"]["inputs_exact"] = value
                save(Path(args[args.index("--output")+1]), doc)
            return SimpleNamespace(returncode=0)

        self.proc.run.side_effect = fake
        for value in (False, "false", None, 1):
            with self.subTest(value=value):
                task = self._finish(action="compare", capture=self.f9["id"], output_id="existing")
                self.assertEqual(task["status"], "failed")

    def test_reference_is_rechecked_after_waiting_for_import(self):
        changed = dict(self.f9, source_report=dict(seed=SEED))
        self.studio.capture = Mock(side_effect=[self.f9, changed])
        task = self._finish(action="compare", capture=self.f9["id"], output_id="existing")
        self.assertEqual(task["status"], "failed")
        self.assertIn("F9", task["stage"])
        self.proc.run.assert_called_once()
        self.assertIn("-Wait", self.proc.run.call_args.args[0])

    def test_preview_uses_same_default_camera_and_preserves_both_images(self):
        views = []

        def fake(args, **kwargs):
            if "verify_independent.py" in args:
                save(Path(args[args.index("--output")+1]), verification(True))
            elif any(arg.endswith("Preview.ps1") for arg in args):
                target = Path(args[args.index("-Capture")+1])
                views.append((target, args[args.index("-Name"):]))
                directory = target / read(target / "report.json")["level"]
                directory.mkdir()
                (directory / (args[args.index("-Name")+1] + ".png")).write_bytes(target.name.encode())
            return SimpleNamespace(returncode=0)

        self.proc.run.side_effect = fake
        task = self._finish(action="preview", capture=self.f9["id"], output_id="existing")
        self.assertEqual(task["status"], "done")
        self.assertTrue(task["preview"])
        self.assertEqual([path for path, _ in views], [self.gt, self.out])
        self.assertEqual(views[0][1], views[1][1])
        self.assertEqual(views[0][1][-2:], ["-NoFog", "-Unlit"])
        folder = self.jobs.folder(task["id"])
        self.assertEqual((folder / "reference.png").read_bytes(), self.gt.name.encode())
        self.assertEqual((folder / "generated.png").read_bytes(), self.out.name.encode())

    def test_only_pending_jobs_can_be_cancelled_and_launch_lane_is_separate(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        def fake(args, **kwargs):
            if "generate_independent.py" in args:
                started.set()
                if not release.wait(5):
                    raise TimeoutError()
            return SimpleNamespace(returncode=0)
        self.proc.run.side_effect = fake
        data = dict(action="generate", input=SEED, output="raw")
        first = self.jobs.submit(data)["id"]
        self.assertTrue(started.wait(3))
        second = self.jobs.submit(data)["id"]
        self.assertTrue(self.jobs.active())
        with self.assertRaises(ValueError):
            self.jobs.cancel(first)
        self.jobs.cancel(second)
        self.assertEqual(self.jobs.get(second)["status"], "cancelled")
        with self.assertRaises(ValueError):
            self.jobs.cancel(second)
        self.assertEqual(self._finish(action="watch")["status"], "done")
        watch = self.proc.run.call_args.args[0]
        self.assertEqual(watch[-2:], ["-WatchOnly", "-Hidden"])
        release.set()
        self.jobs.futures[first].result(timeout=5)
        self.assertFalse(self.jobs.active())
        self.assertEqual(self.proc.run.call_count, 2)

    def test_offline_controls_are_exclusive_and_open_requires_mission_level(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        def fake(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return SimpleNamespace(returncode=0)
        self.proc.run.side_effect = fake
        key = self.jobs.submit(dict(action="play"))["id"]
        self.assertTrue(started.wait(3))
        for action in ("play", "stop", "watch"):
            with self.assertRaises(ValueError):
                self.jobs.submit(dict(action=action))
        release.set()
        self.jobs.futures[key].result(timeout=5)
        self.assertEqual(self._finish(action="latest")["status"], "done")
        self.assertEqual(self.proc.Popen.call_args.args[0][-1], "/Game/Captures/Mission_Ref/Scene")
        save(self.gt / "report.json", dict(verified=True, level="../different"))
        self.assertEqual(self._finish(action="open", capture=self.f9["id"])["status"], "failed")
        self.proc.Popen.assert_called_once()

    def test_restart_marks_interrupted_tasks_without_replaying_them(self):
        for i, status in enumerate(("queued", "running", "done")):
            key = f"20261213-120000-{i:08x}"
            path = self.jobs.base / key
            path.mkdir()
            save(path / "task.json", dict(id=key, action="generate", status=status))
        other = self._jobs()
        self.assertEqual([row["status"] for row in other.list()], ["done", "interrupted", "interrupted"])
        self.assertFalse(other.active())
        with self.assertRaises(ValueError):
            other.folder("../elsewhere")
        self.proc.run.assert_not_called()
        self.proc.Popen.assert_not_called()
