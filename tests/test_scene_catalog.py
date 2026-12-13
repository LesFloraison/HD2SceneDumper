import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generation_config import GenerationConfig
from generation_seed import decode_seed, load_seed
from scene_catalog import SceneCatalog, _label_keys


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "build/independent-config"


class SceneCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / "config"
        self.config = GenerationConfig(self.directory / "data")
        self.config.planets = {5: SimpleNamespace(u32=lambda p: {8: 42, 0x2e8: 37}[p])}
        self.config.mission_rules = None

    def test_names_are_local_and_optional(self):
        picker = SceneCatalog(self.root, self.config)
        self.assertIn("0x00000005", picker.options()["planets"][0]["name"])
        self.assertEqual(picker.options()["operations"], [])
        self.assertIsNone(picker.describe(dict(planet_settings=5))["map_type"])
        directory = self.directory / "localization"
        directory.mkdir(parents=True)
        for language, value in (("cn", "测试星球"), ("us", "TEST PLANET")):
            path = directory / f"strings_names_{language}.strings.json"
            path.write_text(json.dumps(dict(Items=[dict(Key=42, Value=value)])), encoding="utf-8")
        fields = dict(planet_settings=5, race=2, mission_id=119)
        picker = SceneCatalog(self.root, self.config)
        row = picker.options()["planets"][0]
        self.assertEqual((row["id"], row["name"], row["alias"]), (5, "测试星球", "TEST PLANET"))
        self.assertEqual(picker.describe(fields)["planet"], row["name"])
        self.assertIn("0x00000077", picker.describe(fields)["mission"])

    def test_filediver_failure_does_not_disable_static_inputs(self):
        (self.root / "settings.json").write_text(json.dumps(dict(game="test", filediver="missing")))
        with patch("scene_catalog.subprocess.run", side_effect=OSError) as run:
            picker = SceneCatalog(self.root, self.config)
            self.assertEqual(picker.options()["planets"][0]["id"], 5)
            self.assertEqual(run.call_count, 1)

    def test_static_names_discard_mismatched_rows(self):
        path = self.root / "names.bin"
        path.write_bytes(struct.pack("<IIII", 21, 41, 22, 42))
        self.assertEqual(_label_keys(self.root, path.name, 2, 8, 4, {21: {}, 22: {}}), {21: 41, 22: 42})
        self.assertEqual(_label_keys(self.root, path.name, 2, 8, 4, {21: {}, 23: {}}), {})
        self.assertEqual(_label_keys(self.root, path.name, 3, 8, 4, {21: {}, 22: {}}), {})

    def test_static_filters_cover_objective_and_effect_restrictions(self):
        row = dict(enabled=True, low=3, high=6, kind=1, race=2, slots=[[10, 1., 0, 0, 1, 1]])
        op = dict(enabled=True, low=1, high=11, race=2, entries=[[1, 1.]])
        self.config.mission_rules = SimpleNamespace(
            mission_counts=[1]*11,
            missions={1: row, 2: dict(row, enabled=False), 3: dict(row, kind=5)},
            operations={11: op, 12: dict(op, enabled=False)},
            objectives={10: dict(name="test", flags=[4], low=4, high=0)},
            region_flags=lambda _: [1, 2, 3, 4, 5])
        self.config.region_flags = lambda p, b, effects: {4} if b or 4242 in effects else {1}
        catalog = SceneCatalog(self.root, self.config)
        self.assertEqual([m["id"] for m in catalog.options()["missions"]], [1])
        empty = dict(operations=[], missions=[])
        valid = dict(operations=[11], missions=[1])
        self.assertEqual(catalog.eligible(5, 0, 4, 2, []), empty)
        self.assertEqual(catalog.eligible(5, 1, 3, 2, []), empty)
        self.assertEqual(catalog.eligible(5, 1, 4, 3, []), empty)
        self.assertEqual(catalog.eligible(5, 1, 7, 2, []), empty)
        self.assertEqual(catalog.eligible(5, 1, 4, 2, []), valid)
        self.assertEqual(catalog.eligible(5, 0, 6, 2, [4242]), valid)


@unittest.skipUnless(all((CONFIG / f).is_file() for f in
                         ("mission_rules.json", "inputs.json", "all_biomes_scatter_rules.json")),
                     "Requires local build 25480438 static configuration")
class InstalledSceneCatalogTests(unittest.TestCase):
    def test_real_recipes_match_catalogue_rows(self):
        config = GenerationConfig(CONFIG / "data")
        with patch("scene_catalog._extract_labels"):
            picker = SceneCatalog(ROOT, config)
        options = picker.options()
        json.dumps(options, allow_nan=False)
        self.assertEqual(len(options["planets"]), 438)
        self.assertEqual(len(options["operations"]), 24)
        self.assertEqual(len(options["missions"]), 129)
        for file, biome, kind in (("seeds/20261213_020622_348.json", "sandy", 0),
                                  ("structured/superearth.json", "superearth", 2),
                                  ("structured/cyberstan_blitz.json", "cyberstan", 2)):
            with self.subTest(file=file):
                fields = decode_seed(load_seed(ROOT / "examples" / file, config=config))
                result = picker.describe(fields)
                self.assertEqual((result["biome"], result["map_type"]), (biome, kind))
                self.assertEqual(len(result["objective_names"]), len(fields["objective_ids"]))
                offered = picker.eligible(fields["planet_settings"], fields["flag_c5"], fields["difficulty"],
                                          fields["race"], fields["effect_ids"])
                self.assertIn(fields["mission_id"], offered["missions"])
        self.assertEqual(picker.eligible(3923589145, 0, 7, 2, []), dict(operations=[], missions=[]))
        self.assertNotIn(0xba24a27b, picker.eligible(0x221bb955, 0, 7, 2, [])["missions"])
        self.assertIn(0xba24a27b, picker.eligible(1344035939, 0, 7, 2, [])["missions"])
