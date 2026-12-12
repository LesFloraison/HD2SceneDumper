"""Exercise the cache and Filediver boundary without requiring any game files."""

import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import assets


def write_glb(path, kind, resource):
    doc = {
        "asset": {"version": "2.0"},
        "scenes": [{"nodes": [0]}],
        "nodes": [{"extras": {"hash": f"{resource}.{kind}"}, "mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "buffers": [{"byteLength": 36}],
        "bufferViews": [{"buffer": 0, "byteLength": 36}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
    }
    body = json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    header = struct.pack("<4sIII4s", b"glTF", 2, 28 + len(body) + 36, len(body), b"JSON")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + body + struct.pack("<I4s", 36, b"BIN\0") + bytes(36))


class AssetsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.game = root / "game"
        self.filediver = root / "filediver.exe"
        self.cache = root / "cache"
        (self.game / "data").mkdir(parents=True)
        self.filediver.touch()

    def resolve(self, units, trees=None):
        return assets.resolve_assets(units, trees or set(), self.game, self.filediver, self.cache)

    @staticmethod
    def filediver_success(cmd, **kwargs):
        out = Path(cmd[cmd.index("-o") + 1])
        kind = cmd[cmd.index("-T") + 1]
        for item in cmd[cmd.index("-i") + 1].strip("{}").split(","):
            write_glb(out / item / "same_name.glb", kind, item)
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    @patch("assets.subprocess.run")
    def test_separate_batches_by_type_and_read_cache(self, run):
        run.side_effect = self.filediver_success
        units = {f"0x{idx:016x}" for idx in range(assets._BATCH_SIZE + 1)}
        tree = "0x000000000000000a"
        result = self.resolve(units, {"0XA"})
        self.assertEqual(len(result), len(units) + 1)
        self.assertTrue(all(path.is_absolute() and path.is_file() for path in result.values()))
        self.assertNotEqual(result["unit", tree], result["speedtree", tree])
        self.assertEqual(run.call_count, 3)
        self.assertEqual(self.resolve(units, {tree}), result)
        self.assertEqual(run.call_count, 3)

        result["unit", tree].write_bytes(b"truncated")
        with self.assertLogs("assets", level="WARNING"):
            self.assertEqual(self.resolve(units, {tree}), result)
        self.assertEqual(run.call_count, 4)
        (self.game / "data" / "bundles.nxa").write_bytes(b"patched")
        self.assertNotEqual(self.resolve({tree})["unit", tree], result["unit", tree])

    @patch("assets.subprocess.run")
    def test_partial_failure_and_invalid_input(self, run):
        valid = "0x1122334455667788"

        def partial(cmd, **kwargs):
            out = Path(cmd[cmd.index("-o") + 1])
            write_glb(out / "unknown.glb", "unit", valid)
            write_glb(out / "wrong.glb", "unit", "0x000000000000000a")
            (out / "broken.glb").write_bytes(b"broken")
            return subprocess.CompletedProcess(cmd, 1, stdout="[ERROR] Failed")

        run.side_effect = partial
        with self.assertLogs("assets", level="WARNING") as logs:
            result = self.resolve({valid, "0xb", "*"})
        self.assertEqual(list(result), [("unit", valid)])
        self.assertNotIn("*", run.call_args[0][0][-1])
        self.assertIn("0x000000000000000b", str(logs.output))

    @patch("assets.subprocess.run")
    def test_lod_retry_targets_only_unresolved_units(self, run):
        first, second = "0x0000000000000001", "0x0000000000000002"

        def extract(cmd, **kwargs):
            out = Path(cmd[cmd.index("-o") + 1])
            resource = second if "--model-include-lods" in cmd else first
            write_glb(out / "same.glb", "unit", resource)
            return subprocess.CompletedProcess(cmd, 0, stdout="")

        run.side_effect = extract
        result = self.resolve({first, second})
        self.assertEqual(set(result), {("unit", first), ("unit", second)})
        self.assertEqual(run.call_count, 2)
        initial, retry = [call.args[0] for call in run.call_args_list]
        self.assertNotIn("--model-include-lods", initial)
        self.assertIn("--model-include-lods", retry)
        self.assertEqual(retry[retry.index("-i") + 1], second)
        self.assertEqual(self.resolve({first, second}), result)
        self.assertEqual(run.call_count, 2)

    @patch("assets.subprocess.run")
    def test_timeout_and_missing_executable(self, run):
        run.side_effect = subprocess.TimeoutExpired("filediver", 1200)
        with self.assertLogs("assets", level="WARNING"):
            self.assertEqual(self.resolve({"0xa"}), {})
            self.filediver.unlink()
            self.assertEqual(self.resolve({"0xa"}), {})
            self.assertEqual(self.resolve(set()), {})
        self.assertEqual(run.call_count, 1)
