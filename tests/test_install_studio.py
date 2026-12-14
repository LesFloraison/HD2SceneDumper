"""No real engine, game session, global pip installation or mod changes."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, call

import install_studio as setup


def write(path, value=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="Scene Studio ")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "项目"
        self.root.mkdir()
        self.hf = base / "HellForge"
        self.engine = base / "源码 UE"
        self.fd = base / "filediver-cli/filediver.exe"
        self.cli = self.hf / "app/cli/HellForge.Cli.exe"
        self.mod = self.hf / "mods/hd2-scene-dumper"
        self.settings = self.root / "settings.json"
        self.project = self.root / "UE/Binaries/Win64"
        self.hf_manifest = self.hf / "app/engine.json"
        (self.hf / "game/data").mkdir(parents=True)
        write(self.hf_manifest, {"build": 25480438})
        write(self.cli)
        write(self.fd)
        write(self.engine / "Engine/Build/Build.version", dict(MajorVersion=5, MinorVersion=6, PatchVersion=1))
        for name in ("UnrealEditor.exe", "UnrealEditor-Cmd.exe", "ShaderCompileWorker.exe"):
            write(self.engine / "Engine/Binaries/Win64" / name)
        write(self.engine / "Engine/Binaries/Win64/UnrealEditor.modules", dict(BuildId="source-id"))
        self.args = ["--Engine", str(self.engine / "Engine"), "--HellForge", str(self.hf / "game"),
                     "--Filediver", str(self.fd.parent)]
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(patch.object(setup, "dependencies", return_value="available"))
        self.enterContext(patch.object(setup, "ensure_idle"))
        self.enterContext(patch.object(setup, "toolchain", return_value=[]))
        self.proc = self.enterContext(patch.object(setup.subprocess, "run"))
        self.proc.return_value.stdout = json.dumps({"mods": [{"id": setup.MOD_ID, "enabled": True}]}).encode()

    def stage(self, build_id="source-id", gpu=False):
        write(self.root / "build/mod/hd2_scene_dumper.dll", "version 2")
        write(self.root / "build/mod/hellforge-mod.json", dict(id=setup.MOD_ID,
              code=dict(game="25480438", sdk=20, dll="hd2_scene_dumper.dll")))
        dll = "UnrealEditor-SceneDumper.dll"
        write(self.project / dll)
        write(self.project / "UnrealEditor.modules", dict(BuildId=build_id, Modules={"SceneDumper": dll}))
        if gpu:
            for name in ("height_patch", "height_zone", "material", "material_weights"):
                write(self.root / f"build/generation_{name}_gpu.exe")

    def install(self, *args):
        setup.run(self.root, setup.arguments([*self.args, *args]))

    def test_skip_build_rejects_outdated_capture_mod(self):
        self.stage()
        write(self.root / "mod/hellforge-mod.json", dict(version="0.3.0"))
        with self.assertRaisesRegex(ValueError, "SkipBuild"):
            setup.verify_stage(self.root)

    def test_wizard_suggests_known_paths_and_can_abort_without_writing(self):
        with patch.dict(os.environ, {"UE_ROOT": str(self.engine)}), \
                patch("builtins.input", side_effect=["2", "", "", "", "n"]):
            setup.run(self.root, setup.arguments(["--Interactive"]))
        self.assertIn("已取消", self.output.getvalue())
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.mod.exists())
        self.proc.assert_not_called()

    def test_preflight_auto_detects_pack_and_does_not_build_or_write(self):
        archive = self.root / setup.PACKAGE
        write(archive)
        with patch.object(setup.studio_bundle, "install", return_value=881) as copy:
            self.install("--Preflight")
        copy.assert_called_once_with(self.root, archive, dry_run=True)
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.mod.exists())
        self.proc.assert_not_called()

    def test_full_setup_imports_pack_builds_both_native_targets_and_checks_output(self):
        self.stage(gpu=True)
        archive = self.root / "local pack.zip"
        with patch.object(setup.studio_bundle, "install", return_value=881) as copy:
            self.install("--StaticPack", str(archive))
        self.assertEqual(copy.call_args_list, [call(self.root, archive, dry_run=True), call(self.root, archive)])
        builds = [c.args[0] for c in self.proc.call_args_list if c.args[0][0] == "powershell.exe"]
        self.assertEqual([Path(cmd[cmd.index("-File")+1]).name for cmd in builds],
                         ["build.ps1", "generation_material_build.ps1", "BuildUE.ps1"])
        self.assertEqual(builds[-1][-1], self.engine)
        self.assertEqual(setup.read_json(self.settings)["filediver"], str(self.fd))
        self.assertEqual((self.mod / "outputs.txt").read_text(encoding="utf-8").strip(), str(self.root / "captures"))

    def test_capture_only_repeat_uses_saved_paths_and_preserves_unknown_settings(self):
        self.stage()
        write(self.settings, {"scatter_rules": "my-custom-file"})
        self.install("--CaptureOnly", "--SkipBuild")
        settings = setup.read_json(self.settings)
        self.assertEqual(settings["engine"], str(self.engine))
        self.assertEqual(settings["game"], str(self.hf / "game"))
        self.assertEqual(settings["scatter_rules"], "my-custom-file")
        self.proc.reset_mock()
        setup.run(self.root, setup.arguments(["--CheckOnly", "--CaptureOnly"]))
        self.proc.assert_not_called()
        with self.assertRaisesRegex(ValueError, "静态数据"):
            setup.run(self.root, setup.arguments(["--CheckOnly"]))
        setup.run(self.root, setup.arguments(["--SkipBuild", "--CaptureOnly"]))
        self.assertEqual(setup.read_json(self.settings), settings)

    def test_no_pip_and_missing_deps_prevent_writes(self):
        with patch.object(setup, "dependencies", return_value=""), self.assertRaisesRegex(ValueError, "requirements"):
            self.install("--NoPip", "--CaptureOnly")
        self.proc.assert_not_called()

    def test_new_virtual_environment_is_the_one_saved_in_settings(self):
        self.stage()
        target = self.root / "build/studio-venv/Scripts/python.exe"
        with patch.object(setup, "dependencies", side_effect=["", "ok"]):
            self.install("--SkipBuild", "--CaptureOnly")
        calls = [c.args[0] for c in self.proc.call_args_list]
        self.assertEqual(calls[0][:3], [sys.executable, "-m", "venv"])
        self.assertEqual(calls[1][:4], [target, "-m", "pip", "install"])
        self.assertEqual(setup.read_json(self.settings)["python"], str(target))

    def test_reports_multiple_missing_inputs_before_install(self):
        write(self.hf_manifest, {"build": "other"})
        self.fd.unlink()
        with self.assertRaises(ValueError) as problem:
            self.install()
        for fragment in ("25480438", "filediver.exe", "-StaticPack"):
            self.assertIn(fragment, str(problem.exception))
        self.proc.assert_not_called()
        self.assertFalse(self.mod.exists())

    def test_refuses_wrong_project_module_before_deployment(self):
        self.stage("different-engine")
        for flags in (["--SkipBuild"], []):
            with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "BuildId"):
                self.install("--CaptureOnly", *flags)
        self.assertFalse(self.mod.exists())
        self.assertFalse(self.settings.exists())
        self.assertTrue(all(c.args[0][0] == "powershell.exe" for c in self.proc.call_args_list))

    def test_protects_unrelated_mod(self):
        self.stage()
        write(self.mod / "hellforge-mod.json", {"id": "unrelated"})
        with self.assertRaisesRegex(ValueError, "不属于"):
            self.install("--SkipBuild", "--CaptureOnly")
        self.proc.assert_not_called()

    def test_cli_rejection_restores_original_files_and_disabled_state(self):
        self.stage()
        write(self.settings, {"custom": "old"})
        write(self.mod / "hellforge-mod.json", dict(id=setup.MOD_ID))
        write(self.mod / "outputs.txt", "old workspace")
        write(self.mod / "hd2_scene_dumper.dll", "old DLL")
        self.proc.return_value.stdout = json.dumps({"mods": [{"id": setup.MOD_ID, "enabled": False}]}).encode()
        with self.assertRaisesRegex(ValueError, "未接受"):
            self.install("--SkipBuild", "--CaptureOnly")
        self.assertEqual(self.proc.call_args.args[0][-1], "no")
        self.assertEqual(setup.read_json(self.settings), {"custom": "old"})
        self.assertEqual((self.mod / "outputs.txt").read_text(), "old workspace")
        self.assertEqual((self.mod / "hd2_scene_dumper.dll").read_text(), "old DLL")

    def test_failed_first_install_does_not_block_retry(self):
        self.stage()
        self.proc.side_effect = subprocess.CalledProcessError(5, self.cli)
        with self.assertRaises(subprocess.CalledProcessError):
            self.install("--SkipBuild", "--CaptureOnly")
        self.assertFalse(self.mod.exists())
        self.assertFalse(self.settings.exists())
        self.proc.side_effect = None
        self.install("--SkipBuild", "--CaptureOnly")
        self.assertTrue(self.settings.exists())
