from collections import Counter
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generation_config import GenerationConfig
from tools.overlay_labels import generate


ROOT = Path(__file__).resolve().parents[1]


class OverlayLabelTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "build/independent-config/data"

    def write_planets(self, rows):
        self.directory.mkdir(parents=True)
        data = bytearray(struct.pack("<I", len(rows)))
        for key, preview, confirmed in rows:
            body = bytearray(0x310)
            struct.pack_into("<I", body, 8, key + 1)
            struct.pack_into("<QQ", body, 0x300, confirmed, preview)
            data.extend(struct.pack("<4s5I", b"LDLD", 1, 0, len(body), 1, 0))
            data.extend(body)
        for key, _, _ in rows:
            data.extend(struct.pack("<Q", key << 32))
        (self.directory / "generated_planet_data.dl_bin").write_bytes(data)

    def test_capture_only(self):
        self.assertEqual(generate(self.root), b"")

    def test_shared_packages_and_incomplete_localization_do_not_run_filediver(self):
        self.write_planets([(6, 0xAB, 0xCD), (2, 0xAB, 0xCD)])
        (self.root / "settings.json").write_text(json.dumps(dict(game="game", filediver="filediver")))
        locale = self.directory.parent / "localization"
        locale.mkdir()
        (locale / "strings_names_cn.strings.json").write_text(json.dumps(dict(Items=[
            dict(Key=3, Value="甲\t乙\r\n丙\0丁\u2028戊"), dict(Key=7, Value="其他星球")])))
        with patch("scene_catalog._extract_labels") as extract:
            result = generate(self.root)
            extract.assert_not_called()
        self.assertEqual(result.decode("utf-8"), (
            "P\t00000002\t甲 乙 丙 丁 戊\t未知群系\n"
            "P\t00000006\t其他星球\t未知群系\n"
            "K\t00000000000000AB\t选星资源\t未知群系 · 2 颗共用\n"
            "K\t00000000000000CD\t行动资源\t未知群系 · 2 颗共用\n"))

    def test_mission_and_objective_fallbacks_and_ambiguous_package(self):
        self.write_planets([(1, 0x123, 0x123)])
        config = GenerationConfig(self.directory)
        config.mission_rules = SimpleNamespace(
            objectives={10: dict(name="internal_name")}, operations={},
            missions={20: dict(slots=[[10, 1., 0, 0, 1, 1]], kind=6, race=3, low=1, high=10)},
            region_flags=lambda _: [1])
        with patch("tools.overlay_labels.GenerationConfig", return_value=config):
            lines = generate(self.root).decode().splitlines()
        self.assertEqual(lines[1:], ["M\t00000014\tinternal_name\t闪击",
                                     "O\t0000000A\tinternal_name\tinternal_name"])

    def test_stdout_is_binary_and_independent_of_working_directory(self):
        result = subprocess.run([sys.executable, "-B", "-S", ROOT / "tools/overlay_labels.py", "--stdout"],
                                cwd=self.root, capture_output=True, check=True)
        self.assertEqual(result.stdout, generate(ROOT))
        self.assertEqual(result.stderr, b"")

    @unittest.skipUnless(all((ROOT / "build/independent-config" / file).is_file()
                             for file in ("data/generated_planet_data.dl_bin", "mission_rules.json")),
                         "Requires local build 25480438 static configuration")
    def test_installed_key_widths_and_identifiers(self):
        rows = [line.split("\t") for line in generate(ROOT).decode().splitlines()]
        self.assertEqual(Counter(row[0] for row in rows), {"P": 438, "M": 162, "O": 152, "K": 51})
        labels = {}
        for kind, code, title, detail in rows:
            self.assertRegex(code, r"^[0-9A-F]{16}$" if kind == "K" else r"^[0-9A-F]{8}$")
            self.assertTrue(title and detail)
            self.assertNotIn((kind, code), labels)
            labels[kind, code] = title, detail
        self.assertEqual(labels["O", "64714D87"][1], "cy_claim_mine_quarry")
        self.assertEqual(labels["M", "B891BC91"][1], "普通")
        self.assertIn("19 颗共用", labels["K", "6DDBDA9CB572B4CD"][1])
