"""Local F9 source matching without UE, the game, or a user profile."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from generation_seed import decode_seed, encode_seed, load_seed
from scene_library import SceneLibrary


ROOT = Path(__file__).resolve().parents[1]


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


class SceneLibraryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lib = SceneLibrary(self.root, None)
        self.id = "20261213_020622_348"
        self.folder = self.root / "captures" / self.id
        self.seed = load_seed(ROOT / "examples/seeds/20261213_020622_348.json")
        self.header = dict(build="25480438", test_only=False, session="1"*32,
                           mission_start="180537769-Operation_Mission_Start.json",
                           terrain=True, units=[0]*4096)
        write(self.folder / "scene.json", self.header)
        write(self.folder / "terrain.json", dict(density_tier=2, procedural_count=321, static_tree_count=22))
        write(self.folder / "stamps.json", dict(level_count=7, levels=[0]*4096))
        write(self.root / "settings.json", dict(game="offline/game"))
        self.session = self.root / "offline/logs/sessions" / self.header["session"]
        self.bodies = self.session / "backend/mission-bodies"
        self.log = self.session / "engine-logs/console_2026-12-13-00112233-user.txt"
        self.log.parent.mkdir(parents=True)
        self.log.write_text("[LevelGeneration] Setting up level generation with seed " + self.seed)
        write(self.bodies / self.header["mission_start"], dict(operationId=12, missionIndex=2, planetIndex=152,
                                                               warId=801, participants=["NOT_PUBLIC"]))
        op = dict(id=12, planetIndex=152, warId=801, operationSettingsId=2807074392,
                  difficulty=8, seed=1343994926, race=3, participants=["NOT_PUBLIC"])
        write(self.bodies / "180445277-Operation_Create.json", dict(operations=[op]))

    def test_summary_details_and_cache_survive_missing_session(self):
        source = self.folder / "scene.json"
        before = source.read_bytes()
        row, = self.lib.list_captures()
        self.assertEqual(row["timestamp"], "2026-12-13 02:06:22.348")
        self.assertFalse(row["source_cached"])
        self.assertEqual((row["difficulty"], row["race"], row["levels"], row["planet_settings"]),
                         (8, 3, 7, 572242261))
        self.assertEqual((row["operation_seed"], row["mission_index"], row["source_origin"]),
                         (1343994926, 2, "session"))
        self.assertNotIn("source_report", row)
        self.log.unlink()
        lib = SceneLibrary(self.root, None)
        detail = lib.detail(self.id)
        self.assertTrue(detail["source_cached"])
        self.assertEqual(detail["recipe_differences"], {})
        self.assertEqual(lib.source(self.id), detail["source_report"])
        self.assertNotIn("NOT_PUBLIC", json.dumps(detail))
        self.assertNotIn("units", detail["capture_header"])
        self.assertEqual(detail["source_report"]["seed"], self.seed)
        self.assertEqual(load_seed(lib.cache / (self.id + ".json")), self.seed)
        self.assertEqual(source.read_bytes(), before)

    def test_never_reuse_changed_log_link_or_unrelated_source(self):
        self.lib.source(self.id)
        self.log.unlink()
        other_id = "20261213_021122_348"
        write(self.folder.parent / other_id / "scene.json", self.header)
        (self.lib.cache / f"{other_id}.json").write_bytes((self.lib.cache / f"{self.id}.json").read_bytes())
        self.assertFalse(self.lib.detail(other_id)["source_available"])
        for override in (dict(session="2"*32), dict(mission_start="012345678-Operation_Mission_Start.json"),
                         dict(build="1")):
            with self.subTest(override=override):
                write(self.folder / "scene.json", dict(self.header, **override))
                with self.assertRaises(ValueError):
                    self.lib.source(self.id)

    def test_damaged_cache_requires_real_log(self):
        self.lib.source(self.id)
        path = self.lib.cache / (self.id + ".json")
        data = json.loads(path.read_bytes())
        data["seed"] = "f3fb"
        write(path, data)
        self.assertEqual(self.lib.source(self.id)["seed"], self.seed)
        self.log.unlink()
        write(path, data)
        self.assertFalse(self.lib.detail(self.id)["source_available"])

    def test_ambiguous_session_test_capture_and_unfinished_export(self):
        self.log.write_text((self.log.read_text() + "\n")*2)
        write(self.folder.parent / "20261213_020623_001/scene.json", dict(self.header, test_only=True))
        (self.folder.parent / "20261213_030422_111").mkdir()
        (self.folder.parent / "20261232_000000_000").mkdir()
        (self.folder.parent / "misc").mkdir()
        (self.folder / "report.json").write_text("{")
        pending, test, row = self.lib.list_captures()
        self.assertEqual(pending["status"], "capturing")
        self.assertTrue(test["test_only"])
        self.assertFalse(test["source_available"])
        self.assertEqual(row["status"], "pending")
        self.assertFalse(row["source_available"])
        self.assertTrue(row["source_error"])
        for key in (test["id"], "../captures/" + self.id, "", None):
            with self.assertRaises(ValueError):
                self.lib.source(key)

    def test_lighting_summary_keeps_capture_metadata_private(self):
        lighting = dict(sky_colors_preview=dict(model="captured_surface_v1", night_amount=.65,
                                                grade_estimate="time_of_day"),
                        local_lights=dict(point=5, spot=3),
                        clouds_preview=dict(pattern="NOT_PUBLIC", layout_source="captured_weather_maps"),
                        reference=dict(status="applied", capture=dict(source="NOT_PUBLIC")))
        write(self.folder / "report.json", dict(status="matching_reference", lighting=lighting))
        row = self.lib.detail(self.id)
        self.assertEqual(row["status"], "matching_reference")
        self.assertEqual(row["report_summary"]["rendering"],
                         dict(point=5, spot=3, grade="time_of_day", night=.65,
                              clouds="captured_weather_maps", reference="applied"))
        self.assertNotIn("NOT_PUBLIC", json.dumps(row))
        self.assertNotIn("report_summary", self.lib.list_captures()[0])

    def test_refresh_ue_progress_and_partial_capture(self):
        report = self.folder / "report.json"
        write(report, dict(status="importing", verified=False))
        self.assertEqual(self.lib.detail(self.id)["status"], "importing")
        write(report, dict(status="verified_import", verified=True, level="Mission_ABC", imported_instances=42,
                           snapshot_check_passed=False, approximated_materials=[1]*9, participants=["NOT_PUBLIC"]))
        row = self.lib.detail(self.id)
        self.assertTrue(row["verified"])
        self.assertFalse(row["map_exists"])
        self.assertEqual(row["report_summary"]["approximated_materials"], 9)
        self.assertEqual(row["imported_instances"], 42)
        self.assertNotIn("NOT_PUBLIC", json.dumps(row))
        self.assertTrue(any("快照" in issue for issue in row["issues"]))
        path = self.root / "UE/Content/Captures/Mission_ABC/Scene.umap"
        path.parent.mkdir(parents=True)
        path.touch()
        self.assertTrue(self.lib.detail(self.id)["map_exists"])

    def test_mismatched_recipe_preserves_actual_seed_despite_readonly_cache(self):
        fields = decode_seed(self.seed)
        fields["subfaction"] = (fields["subfaction"] % 8) + 1
        actual = encode_seed(fields)
        self.log.write_text("[LevelGeneration] Setting up level generation with seed " + actual)
        with patch.object(self.lib, "_save", side_effect=PermissionError()):
            row = self.lib.detail(self.id)
        self.assertTrue(row["source_available"])
        self.assertEqual(row["source_report"]["seed"], actual)
        self.assertEqual(row["recipe_differences"], {
            "subfaction": dict(logged=fields["subfaction"], derived=decode_seed(self.seed)["subfaction"])})
        self.assertTrue(any("F3FB" in issue for issue in row["issues"]))
        self.assertTrue(any("缓存" in issue for issue in row["issues"]))
