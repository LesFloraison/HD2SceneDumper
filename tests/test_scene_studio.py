"""Exercise the local Studio session and workspace index without running external tools."""
from contextlib import closing, nullcontext
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

import scene_studio
import studio_health


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


class StudioHttpTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.server = scene_studio.server_for(self.app)
        self.addCleanup(self.server.server_close)
        worker = Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)
        self.headers = {"Content-Type": "application/json", "X-Studio": "1",
                        "Origin": "http://" + self.server.host}

    def send(self, route, method="GET", body=None, headers=None, *, prefix=None):
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            path = (self.server.prefix if prefix is None else prefix) + route
            client.request(method, path, body=body, headers=headers or {})
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def test_private_local_session_and_json_post(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.app.request.return_value = {"status": "等待执行"}
        data = dict(action="generate", input={"seed": "f3fb"})
        status, headers, body = self.send("api/jobs", "POST", json.dumps(data), self.headers)
        self.app.request.assert_called_once_with("POST", "api/jobs", data)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.app.request.return_value)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def test_incorrect_host_or_session_never_dispatches(self):
        self.assertEqual(self.send("api/status", prefix="/")[0], 404)
        self.assertEqual(self.send("api/status", headers={"Host": "other.invalid"})[0], 404)
        self.app.request.assert_not_called()

    def test_window_registration_is_private_and_independent_of_status(self):
        with patch.object(self.server.windows, "attach", return_value=True) as attach:
            route = "api/window/0123456789ab"
            self.assertEqual(self.send(route, prefix="/")[0], 404)
            self.assertEqual(self.send(route, headers={"Host": "outside.invalid"})[0], 404)
            attach.assert_not_called()
            status, headers, body = self.send(route)
            self.assertEqual((status, headers.get_content_type()), (200, "text/event-stream"))
            self.assertEqual(body, b"data: attached\n\n")
            attach.assert_called_once_with("0123456789ab")
            self.app.request.assert_not_called()

    def test_tab_connection_ends_when_browser_disconnects(self):
        windows = self.server.windows
        with closing(HTTPConnection(*self.server.server_address, timeout=3)) as client:
            client.request("GET", self.server.prefix + "api/window")
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.readline(), b"retry: 1000\n")
                self.assertEqual(response.readline(), b"data: tab\n")
                self.assertEqual(windows.connections, 1)
                self.app.request.return_value = {}
                self.assertEqual(self.send("api/status")[0], 200)
        deadline = time.monotonic() + 2
        while windows.connections and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(windows.connections, 0)

    def test_only_same_origin_json_commands_are_accepted(self):
        for key, value in (("Origin", "https://other.invalid"), ("X-Studio", "0"),
                           ("Content-Type", "text/plain")):
            with self.subTest(header=key):
                headers = {**self.headers, key: value}
                self.assertEqual(self.send("api/jobs", "POST", "{}", headers)[0], 403)
        for body in ("[1]", "{"):
            with self.subTest(body=body):
                status, _, error = self.send("api/jobs", "POST", body, self.headers)
                self.assertEqual(status, 400)
                self.assertTrue(json.loads(error)["error"])
        with patch.object(scene_studio, "MAX_BODY", 1):
            self.assertEqual(self.send("api/jobs", "POST", "{}", self.headers)[0], 413)
        self.app.request.assert_not_called()

    def test_assets_images_and_action_errors(self):
        with TemporaryDirectory() as temp, patch.object(scene_studio, "ROOT", Path(temp)):
            folder = Path(temp) / "scene_ui"
            folder.mkdir()
            (folder / "index.html").write_bytes(b"<title>Studio</title>")
            status, headers, body = self.send("?v=1")
            self.assertEqual((status, headers.get_content_type(), body),
                             (200, "text/html", b"<title>Studio</title>"))
            self.app.request.assert_not_called()
        self.app.request.return_value = b"sample"
        status, headers, body = self.send("terrain/output/123?rev=456")
        self.app.request.assert_called_once_with("GET", "terrain/output/123", {})
        self.assertEqual((status, headers.get_content_type(), body), (200, "image/png", b"sample"))
        self.assertIn("private", headers["Cache-Control"])
        self.app.request.side_effect = ValueError("无效的采集目录名称")
        status, _, body = self.send("api/capture/bad")
        self.assertEqual((status, json.loads(body)), (400, {"error": "无效的采集目录名称"}))


class StudioLifetimeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.state = root / "build/scene-studio/server.json"
        self.enterContext(patch.object(scene_studio, "ROOT", root))
        self.enterContext(patch.object(scene_studio.logging, "basicConfig"))
        self.enterContext(patch.object(scene_studio, "singleton", return_value=nullcontext()))
        self.studio = self.enterContext(patch.object(scene_studio, "Studio")).return_value
        self.server = self.enterContext(patch.object(scene_studio, "server_for")).return_value.__enter__.return_value
        self.server.host = "127.0.0.1:49999"
        self.server.prefix = "/private/"
        self.show = self.enterContext(patch.object(scene_studio, "show"))
        self.enterContext(patch("sys.argv", ["scene_studio.py"]))

    def test_waits_for_pending_jobs_after_last_window_exits(self):
        self.server.windows.alive.side_effect = [True, False, False, False]
        self.studio.jobs.active.side_effect = [True, True, False]
        self.server.handle_request.side_effect = lambda: self.assertTrue(self.state.exists())
        scene_studio.main()
        self.assertEqual(self.server.handle_request.call_count, 3)
        self.show.assert_called_once_with("http://127.0.0.1:49999/private/")
        self.assertFalse(self.state.exists())

    def test_manual_session_ignores_windows_and_cleans_up_on_interrupt(self):
        self.server.windows = None
        self.server.handle_request.side_effect = [None, KeyboardInterrupt]
        with patch("sys.argv", ["scene_studio.py", "--no-browser"]), patch("builtins.print"), \
                self.assertRaises(KeyboardInterrupt):
            scene_studio.main()
        self.show.assert_not_called()
        self.assertEqual(self.server.handle_request.call_count, 2)
        self.assertFalse(self.state.exists())

    def test_browser_launch_failure_cleans_up_private_url(self):
        self.show.side_effect = OSError("browser launch failed")
        with self.assertRaises(OSError):
            scene_studio.main()
        self.assertFalse(self.state.exists())


class StudioIndexTests(unittest.TestCase):
    capture = "20261213_020622_348"
    run_id = "20261213-020623-abcdef01"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.build = self.root / "build"
        self.ref = self.root / "captures" / self.capture
        self.app = scene_studio.Studio(self.root)
        self.addCleanup(self.app.jobs.pool.shutdown)
        self.addCleanup(self.app.jobs.launcher.shutdown)
        self.app.tables = {"planets": {11: {"name": "Test", "biome": "moor"}},
                           "missions": {13: {"name": "Probe"}}}
        self.pair = dict(source_available=True, source_report={"seed": "same"}, density_tier=2)

    def output(self, name, seed="same", tier=2):
        folder = self.build / name
        write(folder / "independent.json", dict(source="independent_generation", seed=seed,
              density_tier=tier, levels=10, parameters={"region_name": "region_test"},
              fields=dict(planet_settings=11, mission_id=13, difficulty=7, race=4)))
        return folder

    def report(self, folder, output, *, reference=None, seed="same", tier=2):
        counts = dict(exact_matches=7, reference=8, generated=9, exact=False)
        raw = dict(reference={"path": str(reference or self.ref)}, generated={"path": str(output)},
                   terrain=dict(height=dict(different_samples=1, samples=64, max_abs_m=.125)),
                   stamps=counts, scatter=dict(procedural=counts, static_trees=counts), level_units=counts)
        write(folder / "verification.json", dict(
            manifest=dict(seed=seed, density_tier=tier), all_compared_records_exact=False,
            history=dict(raw=raw, summary=dict(ordered_stamps_exact=True, all_placed_unit_roots=counts)),
            ue=dict(inputs_exact=False, instances=counts)))

    def diagnostics(self):
        info = self.app.request("GET", "api/diagnostics", {})
        self.assertEqual(info["root"], str(self.root))
        return {row["key"]: row for row in info["checks"]}

    def test_diagnostics_missing_settings_and_static_inputs_are_read_only(self):
        before = set(self.root.rglob("*"))
        checks = self.diagnostics()
        self.assertEqual(set(checks), {"python", "game", "launcher", "mod", "filediver", "engine",
                                       "importer", "static", "gpu"})
        for row in checks.values():
            self.assertTrue(row["name"] and row["path"] and row["missing"] and row["hint"])
        self.assertIn("inputs.json", checks["static"]["missing"][0])
        self.assertIn("studio_bundle.py check", checks["static"]["hint"])
        self.assertEqual(set(self.root.rglob("*")), before)

    def test_source_editor_build_ids_must_match_and_unavailable_ids_are_flagged(self):
        engine = self.root / "Source Engine"
        self.app.settings["engine"] = engine
        binaries = engine / "Engine/Binaries/Win64"
        project = self.root / "UE/Binaries/Win64"
        write(engine / "Engine/Build/Build.version", dict(MajorVersion=5, MinorVersion=6, PatchVersion=1))
        write(binaries / "UnrealEditor.modules", dict(BuildId="source-build"))
        for app in ("UnrealEditor.exe", "UnrealEditor-Cmd.exe"):
            (binaries / app).touch()
        dll = "UnrealEditor-SceneDumper.dll"
        manifest = project / "UnrealEditor.modules"
        write(manifest, dict(BuildId="source-build", Modules={"SceneDumper": dll}))
        (project / dll).touch()
        rows = self.diagnostics()
        for key in ("engine", "importer"):
            self.assertFalse(rows[key]["missing"] or rows[key]["warning"])
        write(manifest, dict(BuildId="different", Modules={"SceneDumper": dll}))
        row = self.diagnostics()["importer"]
        self.assertIn("BuildId", row["missing"][0])
        self.assertIn("source-build", row["detail"])
        self.assertIn("different", row["detail"])
        write(manifest, dict(Modules={"SceneDumper": dll}))
        row = self.diagnostics()["importer"]
        self.assertFalse(row["missing"])
        self.assertIn("BuildId", row["warning"])
        write(manifest, dict(BuildId="source-build", Modules={"SceneDumper": "wrong.dll"}))
        self.assertTrue(self.diagnostics()["importer"]["missing"])
        (binaries / "UnrealEditor-Cmd.exe").unlink()
        self.assertIn("UnrealEditor-Cmd.exe", self.diagnostics()["engine"]["missing"][0])

    def test_importer_source_age_is_advisory_and_ignores_unrelated_files(self):
        self.app.settings["engine"] = "Engine Root"
        binaries = self.root / "Engine Root/Engine/Binaries/Win64"
        write(binaries / "UnrealEditor.modules", dict(BuildId="same"))
        project = self.root / "UE/Binaries/Win64"
        dll = project / "UnrealEditor-SceneDumper.dll"
        write(project / "UnrealEditor.modules", dict(BuildId="same", Modules={"SceneDumper": dll.name}))
        dll.touch()
        built = 1700000000
        os.utime(dll, (built, built))
        self.assertFalse(self.diagnostics()["importer"]["warning"])
        source = self.root / "UE/Source/SceneDumper"
        write(source / "notes.txt", {})
        write(self.root / "UE/Source/Other/Other.cpp", {})
        for name in ("ImportSceneCommandlet.cpp", "Private/GroundMist.inl", "ReferenceGrade.h"):
            with self.subTest(source=name):
                path = source / name
                write(path, {})
                os.utime(path, (built+60, built+60))
                row = self.diagnostics()["importer"]
                self.assertFalse(row["missing"])
                self.assertIn(path.name, row["warning"])
                self.assertIn("Setup.cmd", row["warning"])
                os.utime(path, (built, built))
                self.assertFalse(self.diagnostics()["importer"]["warning"])

    def test_diagnostics_check_game_build_data_and_deployed_capture_target(self):
        hf = self.root / "HellForge"
        game, mod = hf / "game", hf / "mods/hd2-scene-dumper"
        self.app.settings["game"] = str(game)
        write(hf / "app/engine.json", dict(build="other"))
        write(mod / "hellforge-mod.json", dict(id="local.hd2-scene-dumper"))
        (mod / "hd2_scene_dumper.dll").touch()
        (mod / "outputs.txt").write_text(str(self.root / "other"), encoding="utf-8")
        rows = self.diagnostics()
        self.assertIn(str(game / "data"), rows["game"]["missing"])
        self.assertIn("25480438", " ".join(rows["game"]["missing"]))
        self.assertIn(str(self.root / "captures"), rows["mod"]["missing"][0])
        self.assertIn("HellForge.Cli.exe", rows["launcher"]["missing"][0])
        (game / "data").mkdir(parents=True)
        (hf / "app/cli").mkdir()
        (hf / "app/cli/HellForge.Cli.exe").touch()
        write(hf / "app/engine.json", dict(build="25480438"))
        (mod / "outputs.txt").write_text(str(self.root / "captures") + "\n", encoding="utf-8-sig")
        rows = self.diagnostics()
        for key in ("game", "mod", "launcher"):
            self.assertFalse(rows[key]["missing"] or rows[key]["warning"])
        write(self.root / "mod/hellforge-mod.json", dict(version="0.3.0"))
        self.assertIn("0.3.0", self.diagnostics()["mod"]["warning"])
        write(mod / "hellforge-mod.json", dict(id="local.hd2-scene-dumper", version="0.3.0"))
        self.assertFalse(self.diagnostics()["mod"]["warning"])

    def test_diagnostics_check_actual_python_gpu_files_and_fast_inventory(self):
        python = self.root / "python.exe"
        python.touch()
        self.app.settings["python"] = str(python)
        runtime = Mock(executable=str(self.root / "pythonw.exe"), version_info=(3, 10, 9))
        with patch.object(studio_health, "sys", runtime):
            self.assertIn("3.11", self.diagnostics()["python"]["missing"][0])
            runtime.version_info = (3, 11, 4)
            with patch("studio_bundle.check", return_value=875) as check:
                rows = self.diagnostics()
            check.assert_called_once_with(self.root, fast=True)
            self.assertFalse(rows["python"]["missing"] or rows["python"]["warning"])
            self.assertIn("3.11.4", rows["python"]["detail"])
            self.assertIn("875", rows["static"]["detail"])
            self.assertEqual(len(rows["gpu"]["missing"]), 4)
            for tool in ("height_patch", "height_zone", "material", "material_weights"):
                (self.build / f"generation_{tool}_gpu.exe").touch()
            runtime.executable = str(self.root / "other.exe")
            rows = self.diagnostics()
            self.assertFalse(rows["gpu"]["missing"])
            self.assertTrue(rows["python"]["warning"])

    def test_capture_and_status_available_without_static_configuration(self):
        write(self.ref / "scene.json", dict(test_only=False, build="25480438", terrain=True, units=[]))
        write(self.ref / "terrain.json", dict(width=32, height=32, extent_m=64,
                                                radius_squared=256, density_tier=0))
        listed, = self.app.request("GET", "api/captures", {})
        self.assertEqual(listed["id"], self.capture)
        row = self.app.request("GET", "api/capture/" + self.capture, {})
        self.assertEqual((row["density_tier"], row["extent"]), (0, 32))
        self.assertFalse(row["source_available"])
        self.assertEqual(self.app.request("GET", "api/matches/" + self.capture, {}),
                         {"outputs": [], "reports": []})
        with patch.object(scene_studio, "watcher_state", return_value=dict(mode="watch", pid=1, token="secret")):
            status = self.app.request("GET", "api/status", {})
            self.assertEqual(status["watcher"]["mode"], "watch")
            self.assertNotIn("token", status["watcher"])
        self.assertTrue(status["error"])
        with self.assertRaises(ValueError):
            self.app.request("POST", "api/plan", {"input": {}})

    def test_only_workspace_output_ids_and_capture_names_are_accepted(self):
        outside = self.root.parent / (self.root.name + "-other")
        with self.assertRaises(ValueError):
            scene_studio.in_root(self.root, outside)
        with self.assertRaises(ValueError):
            self.app.output_id(self.ref)
        with patch.object(scene_studio, "terrain_png") as render:
            for route in ("terrain/capture/bad", "terrain/output/missing", "api/capture/bad"):
                with self.subTest(route=route), self.assertRaises(ValueError):
                    self.app.request("GET", route, {})
            render.assert_not_called()
        with patch.object(scene_studio.os, "startfile", create=True) as launch:
            with self.assertRaises(ValueError):
                self.app.request("POST", "api/reveal", {"kind": "output", "key": str(self.root)})
            with self.assertRaises(LookupError):
                self.app.request("GET", "api/reveal", {"kind": "runs"})
            launch.assert_not_called()

    def test_eligible_inputs_are_validated_before_lookup(self):
        self.app.catalog = Mock()
        self.app.catalog.eligible.return_value = {"missions": [13], "operations": [7]}
        args = dict(planet=11, race=4, difficulty=7, branch=0, effects=[8, 19])
        for changed in (dict(planet=2**32), dict(race=1), dict(difficulty=12), dict(branch=True),
                        dict(effects=[-1])):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.app.request("POST", "api/eligible", dict(args, **changed))
        self.app.catalog.eligible.assert_not_called()
        self.assertEqual(self.app.request("POST", "api/eligible", args), self.app.catalog.eligible.return_value)
        self.app.catalog.eligible.assert_called_once_with(11, 0, 7, 4, [8, 19])

    def test_running_job_progress_and_existing_image_pair(self):
        base = self.app.jobs.base / self.run_id
        folder = base / "generated"
        self.app.jobs.items[self.run_id] = dict(id=self.run_id, status="running", stage="独立生成",
                                               output_id=self.app.output_id(folder))
        write(folder / "report.json", dict(status="importing", verified=False))
        write(base / "input.json", dict(seed="same"))
        (base / "run.log").write_text("A"*15000 + "done")
        task, = self.app.request("GET", "api/status", {})["tasks"]
        self.assertEqual(task["progress"], "importing")
        detail = self.app.request("GET", "api/task/" + self.run_id, {})
        self.assertEqual(detail["input"]["seed"], "same")
        self.assertEqual(detail["import_info"]["status"], "importing")
        self.assertTrue(detail["log"].endswith("done"))
        self.assertLess(len(detail["log"]), 15000)
        for side in ("reference", "generated"):
            (base / (side + ".png")).write_bytes(side.encode())
            self.assertEqual(self.app.request("GET", f"preview/{side}/{self.run_id}", {}), side.encode())
        with self.assertRaises(ValueError):
            self.app.request("GET", "preview/reference/not-a-task", {})

    def test_outputs_are_scoped_to_the_logged_seed_and_density(self):
        one = self.output("independent/a")
        write(one / "report.json", dict(verified=True, imported_instances=24, status="verified_import"))
        self.output("generalization/b", seed="other")
        self.output("f9-check/legacy/generated", tier=1)
        self.output("scene-studio/runs/" + self.run_id + "/generated")
        write(self.build / "independent/unrelated/independent.json", {"source": "test"})
        self.assertEqual(len(self.app.request("GET", "api/outputs", {})), 4)
        matching = {item["label"]: item for item in self.app.outputs(self.pair)}
        self.assertEqual(set(matching), {"a", self.run_id})
        row = matching["a"]
        self.assertEqual((row["planet"], row["mission"], row["biome"]), ("Test", "Probe", "moor"))
        self.assertEqual((row["instances"], row["verified"]), (24, True))
        self.assertEqual(self.app.output_path(row["id"]), one)
        with patch.object(scene_studio, "terrain_png", return_value=b"image") as render:
            self.assertEqual(self.app.request("GET", "terrain/output/" + row["id"], {}), b"image")
            render.assert_called_once_with(one, self.app.base / "maps")

    def test_reports_require_matching_reference_output_seed_and_density(self):
        generated = self.output("independent/scene")
        legacy = self.build / "f9-check" / (self.capture + "-good")
        self.report(legacy, generated)
        self.report(legacy.with_name(self.capture + "-wrong-ref"), generated, reference=self.ref.parent)
        self.report(legacy.with_name(self.capture + "-wrong-seed"), generated, seed="other")
        self.report(legacy.with_name(self.capture + "-wrong-tier"), generated, tier=3)
        self.report(legacy.with_name(self.capture + "-unknown"), self.build / "unindexed")
        self.report(legacy.with_name(self.capture + "-outside"), self.root / "captures")
        write(legacy.with_name(self.capture + "-unfinished") / "verification.json", {})
        broken = legacy.with_name(self.capture + "-broken") / "verification.json"
        self.report(broken.parent, generated)
        partial = scene_studio.read(broken)
        partial["history"]["raw"]["terrain"] = None
        write(broken, partial)
        self.app.jobs.items[self.run_id] = dict(id=self.run_id, capture=self.capture, result={"exact": False})
        self.report(self.app.jobs.base / self.run_id, generated)
        with patch.object(self.app, "capture", return_value=self.pair):
            doc = self.app.request("GET", "api/matches/" + self.capture, {})
            for key in (legacy.name, self.run_id):
                report = self.app.request("POST", "api/report", dict(capture=self.capture, key=key))
                self.assertEqual(report["manifest"]["seed"], "same")
            with self.assertRaises(ValueError):
                self.app.request("POST", "api/report", dict(capture=self.capture, key="../unrelated"))
        self.assertCountEqual([report["key"] for report in doc["reports"]], [legacy.name, self.run_id])
        for report in doc["reports"]:
            self.assertEqual(report["output_id"], self.app.output_id(generated))
            self.assertEqual(report["result"]["terrain"]["height"]["different"], 1)
            self.assertEqual(report["result"]["instances"]["exact_matches"], 7)
            self.assertFalse(report["result"]["exact"])
