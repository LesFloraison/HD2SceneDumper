"""Isolated watcher tests. Never start HellForge, UE or a project watcher."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import venv
from unittest.mock import patch

import watch


class WatcherTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "离线 test"
        self.folder = self.root / "captures"
        self.folder.mkdir(parents=True)
        self.converter = self.root / "dummy converter.py"
        self.converter.write_text(
            "from pathlib import Path\n"
            "import sys, time\n"
            "path = Path(sys.argv[1])\n"
            "with open('order', 'a') as stream:\n"
            "    print('start', path.name, file=stream, flush=True)\n"
            "    time.sleep(.06)\n"
            "    print('end', path.name, file=stream)\n"
            "sys.exit(1 if (path/'fail').exists() else 0)\n", encoding="utf-8")

    def publish(self, n, diagnostic=False, ready=True):
        item = self.folder / f"20261010_090000_{n:03}"
        item.mkdir()
        name = "scene.json" if ready else "scene.json.tmp"
        (item / name).write_text(json.dumps(dict(test_only=diagnostic)))
        return item

    def test_baseline_publication_and_existing_report(self):
        self.publish(1)
        previous = self.publish(2, ready=False)
        queue = watch.Queue(self.folder, self.converter)
        self.publish(3, diagnostic=True)
        pending = self.publish(4, ready=False)
        existing = self.publish(5)
        (existing / "report.json").touch()
        previous.joinpath("scene.json.tmp").rename(previous / "scene.json")
        queue.scan()
        self.assertFalse(queue.pending)
        pending.joinpath("scene.json.tmp").rename(pending / "scene.json")
        queue.scan()
        queue.scan()
        self.assertEqual(list(queue.pending), [pending])
        (pending / "report.json").touch()
        queue.advance()
        self.assertFalse(queue.active or queue.pending)
        self.assertFalse((self.root / "order").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows file locking")
    def test_exit_during_import_drains_last_capture_and_recovers_from_failure(self):
        class Game:
            returncode = 0
            polls = 0

            def poll(game):
                game.polls += 1
                if game.polls == 1:
                    return None
                self.publish(2)
                return 0

        def start(*args):
            (self.publish(1) / "fail").touch()
            return Game()

        with patch.object(watch, "start_game", side_effect=start), self.assertLogs(level="ERROR"):
            code = watch.monitor(self.folder, self.converter, "mock", threading.Event(), interval=.01)
        self.assertEqual(code, 1)
        self.assertEqual((self.root / "order").read_text().splitlines(), [
            f"{op} 20261010_090000_{num:03}" for num in (1, 2) for op in ("start", "end")])
        self.assertFalse((self.folder / ".watch.json").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows file locking")
    def test_signal_and_single_instance(self):
        (self.folder / ".watch.stop").write_text("stale")
        old_scan = watch.Queue.scan

        def signal(queue):
            with self.assertRaises(RuntimeError), watch.singleton(self.folder):
                pass
            self.publish(1)
            watch.stop_standalone(self.folder)
            old_scan(queue)

        # Send the stop signal on the first scan, then allow the monitor to
        # notice it on the next iteration, when the converter is active.
        calls = iter([signal, old_scan])
        with patch.object(watch.Queue, "scan", lambda q: next(calls)(q)):
            code = watch.monitor(self.folder, self.converter, None, threading.Event(), interval=.01)
        self.assertEqual(code, 0)
        self.assertFalse((self.folder / ".watch.stop").exists())
        self.assertEqual(len((self.root / "order").read_text().splitlines()), 2)
        with self.assertRaisesRegex(RuntimeError, "No watcher"):
            watch.stop_standalone(self.folder)

    def test_offline_session_flags(self):
        cli = self.root / "Fake CLI.exe"
        with patch.object(watch.subprocess, "Popen") as start:
            watch.start_game(cli, self.folder)
        self.assertEqual(start.call_args.args[0],
                         [str(cli), "play", "--multiplayer", "no", "--war", "open",
                          "--local-playfab", "yes", "--engine-log", "yes", "--wait", "yes"])

    @unittest.skipUnless(sys.platform == "win32", "Windows file locking")
    def test_status_requires_local_lock_and_matching_workspace(self):
        state = self.folder / ".watch.json"
        meta = dict(pid=os.getpid(), mode="watch", token="x", workspace=str(self.root.parent))
        state.write_text(json.dumps(meta))
        self.assertEqual(watch.watcher_state(self.folder)["mode"], "idle")
        with watch.singleton(self.folder):
            with self.assertRaisesRegex(RuntimeError, "another workspace"):
                watch.watcher_state(self.folder)
            meta["workspace"] = str(self.root)
            state.write_text(json.dumps(meta))
            self.assertEqual(watch.watcher_state(self.folder)["mode"], "watch")
            watch.stop_standalone(self.folder)
            self.assertEqual(watch.watcher_state(self.folder)["mode"], "draining")
        self.assertEqual(watch.watcher_state(self.folder)["mode"], "idle")


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell")
class LauncherTest(unittest.TestCase):
    """Execute an isolated launcher against a fake CLI, never the installed game."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "测试 workspace"
        self.folder = self.root / "captures"
        self.folder.mkdir(parents=True)
        self.state = self.folder / ".watch.json"
        self.launcher = self.root / "StartOffline.ps1"
        source = (watch.ROOT / self.launcher.name).read_text(encoding="utf-8")
        self.launcher.write_text(source.replace("HellForge.Cli.exe", "mock-cli.ps1"), encoding="utf-8")
        shutil.copyfile(watch.ROOT / "watch.py", self.root / "watch.py")
        self.install = self.root / "fake installation"
        mod = self.install / "mods" / "hd2-scene-dumper"
        mod.mkdir(parents=True)
        (mod / "outputs.txt").write_text(str(self.folder), encoding="utf-8")
        (mod / "hd2_scene_dumper.dll").touch()
        ue = self.root / "UE/Binaries/Win64"
        ue.mkdir(parents=True)
        (ue / "UnrealEditor-SceneDumper.dll").touch()
        self.cli = self.install / "app/cli/mock-cli.ps1"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("$args -join ' '\n$global:LASTEXITCODE = 0\n")
        (self.root / "settings.json").write_text(json.dumps(dict(
            game=str(self.install / "game"), python=sys.executable)))

    def launch(self, *args, shell=None):
        shell = shell or shutil.which("pwsh") or "powershell.exe"
        return subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
             "-File", str(self.launcher), *args],
            cwd=self.root, text=True, encoding="utf-8", errors="replace", timeout=30,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=watch.HIDDEN)

    def isolated_python(self, dependencies=True):
        env = self.root / ".venv"
        venv.EnvBuilder(with_pip=False).create(env)
        # The launcher imports these two modules. The isolated watcher never
        # converts anything and needs neither a package download nor a GPU.
        if dependencies:
            for name in ("numpy.py", "PIL.py"):
                (env / "Lib/site-packages" / name).touch()
        return str(env / "Scripts/python.exe")

    def finish_isolated_session(self):
        (self.cli.parent / "finished").touch()
        for _ in range(200):
            mode = watch.watcher_state(self.folder)["mode"]
            if mode == "idle":
                # The child releases the workspace lock before the Windows
                # venv launcher has exited and released its executable.
                try:
                    (self.root / ".venv/Scripts/python.exe").unlink(missing_ok=True)
                except PermissionError:
                    time.sleep(.05)
                    continue
                return
            if mode == "watch":
                watch.stop_standalone(self.folder)
            time.sleep(.05)
        self.fail("Temporary watcher failed to finish")

    def temporary_monitor(self, directory, relative=False):
        script = "watch.py" if relative else str(directory / "watch.py")
        proc = subprocess.Popen([sys.executable, script], cwd=directory,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=watch.HIDDEN)

        def cleanup():
            if proc.poll() is None:
                watch.stop_standalone(directory / "captures")
                proc.wait(timeout=10)

        self.addCleanup(cleanup)
        for _ in range(100):
            if (directory / "captures/.watch.json").is_file():
                return proc
            time.sleep(.05)
        self.fail("Isolated monitor did not start")

    def test_reuse_legacy_standalone_and_launch_once(self):
        watcher = self.temporary_monitor(self.root)
        metadata = json.loads(self.state.read_text())
        metadata.pop("workspace")
        self.state.write_text(json.dumps(metadata))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"standalone watcher (PID {metadata['pid']})", result.stdout)
        self.assertEqual((self.folder / "hellforge.log").read_text(encoding="utf-8-sig").strip(),
                         "play --multiplayer no --war open --local-playfab yes --engine-log yes")
        again = self.launch("-WatchOnly", "-Hidden")
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn(f"standalone watcher (PID {metadata['pid']})", again.stdout)
        self.assertIsNone(watcher.poll())
        self.assertEqual(json.loads(self.state.read_text()), metadata)

    def test_relative_script_requires_matching_workspace(self):
        watcher = self.temporary_monitor(self.root, relative=True)
        result = self.launch("-WatchOnly", "-Hidden")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"standalone watcher (PID {watch.watcher_state(self.folder)['pid']})", result.stdout)
        self.assertIsNone(watcher.poll())

    def test_reject_live_pid_in_another_workspace(self):
        other = self.root.parent / "other"
        other.mkdir()
        shutil.copyfile(watch.ROOT / "watch.py", other / "watch.py")
        foreign = self.temporary_monitor(other)
        with watch.singleton(self.folder):
            pid = watch.watcher_state(other / "captures")["pid"]
            self.state.write_text(json.dumps(dict(pid=pid, mode="watch", token="other")))
            result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another workspace", result.stdout)
        self.assertFalse((self.folder / "hellforge.log").exists())
        self.assertIsNone(foreign.poll())

    def test_venv_background_watcher_reports_live_pid_and_is_reusable(self):
        python = self.isolated_python()
        self.addCleanup(self.finish_isolated_session)
        result = self.launch("-WatchOnly", "-Hidden", "-Python", python, shell="powershell.exe")
        self.assertEqual(result.returncode, 0, result.stdout)
        info = watch.watcher_state(self.folder)
        self.assertEqual(info["mode"], "watch")
        self.assertIn(f"Watcher PID {info['pid']}.", result.stdout)
        again = self.launch("-Python", python)
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn(f"standalone watcher (PID {info['pid']})", again.stdout)
        self.assertEqual(watch.watcher_state(self.folder), info)
        self.assertEqual((self.folder / "hellforge.log").read_text(encoding="utf-8-sig").strip(),
                         "play --multiplayer no --war open --local-playfab yes --engine-log yes")
        stop = self.launch("-Stop", "-Python", python)
        self.assertEqual(stop.returncode, 0, stop.stdout)

    def test_venv_offline_session_is_confirmed_but_never_reused(self):
        python = self.isolated_python()
        # Route only this temporary copy's --play through a blocking fake CLI.
        script = self.root / "watch.py"
        source = script.read_text(encoding="utf-8")
        fake = ('["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", '
                '"-File", str(cli), "play",')
        script.write_text(source.replace('[str(cli), "play",', fake), encoding="utf-8")
        with self.cli.open("a") as stream:
            stream.write("for ($i = 0; $i -lt 800 -and !(Test-Path finished); $i++) { Start-Sleep -Milliseconds 50 }\n")
        self.addCleanup(self.finish_isolated_session)
        result = self.launch("-Python", python)
        self.assertEqual(result.returncode, 0, result.stdout)
        info = watch.watcher_state(self.folder)
        self.assertEqual(info["mode"], "offline")
        self.assertIn(f"Watcher PID {info['pid']}.", result.stdout)
        again = self.launch("-Python", python)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("watcher is offline", again.stdout)
        # A misleading state file cannot make --play look like a standalone watcher.
        self.state.write_text(json.dumps(dict(info, mode="watch")))
        try:
            forged = self.launch("-WatchOnly", "-Hidden", "-Python", python)
            self.assertNotEqual(forged.returncode, 0)
            self.assertIn("Unexpected command for watcher", forged.stdout)
        finally:
            self.state.write_text(json.dumps(info))

    def test_missing_python_or_dependencies_recommends_setup(self):
        for python in (str(self.root / "missing.exe"), self.isolated_python(dependencies=False)):
            with self.subTest(python=python):
                result = self.launch("-Python", python)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Setup.cmd", result.stdout)
                self.assertIn("Python 3.11+", result.stdout)
                self.assertFalse(self.state.exists())
