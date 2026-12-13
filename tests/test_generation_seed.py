import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation_seed import decode_seed, derive_fields, encode_seed, extract_seed, load_seed
from mission_objectives import mission_fields, mission_roll, mission_seed, operation_mission_id


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "seeds"

# Ground truth transcribed from [LevelGeneration] lines, independent of the
# seven much smaller inputs used in actual generation.
LOGGED = {
    "20261212_172732_520": (
        "f3fb6ea285e4f3abdacd03064c7b7881fa0b2bbb282ac9bfda01867a43770106"
        "05359da6d95501d5ab4f05c99de117ab6cac3f28cab216b00302010b00000600000000"),
    "20261212_193633_479": (
        "f3fb0c4aabd8f3abdacd03070b7b7881fa0b2bbb282ac9bfda01a41d64ac0604"
        "e4d3d6fab34e46ea75294ef59de117ab0302010b00000600010000"),
    "20261212_212823_395": (
        "f3fbc2a15c957c348c6c0206d31878af8668c82f6b46e7f5db010ca9ffc60106"
        "47d16d9547d16d95f1969b14f8c79b4386cfeedb2ca0e3a70302010a00000500010001959a0ca1"),
    "20261212_231025_223": (
        "f3fba4edc0787c348c6c0205041878af86054c5fde95a9eaea0111a97e220201"
        "9c3c8ba70302010a00000500000001959a0ca1"),
    "20261212_232744_197": (
        "f3fb0819638d53e7bd8e0406acd18d1627003621037ec6ffee0133c4a88b0107"
        "b469db1cbb622974fd5054dac46443b286cfeedbf1969b14fdab51c30302010c00000700000000"),
    "20261213_015401_222": (
        "f3fbfabcb3f248f4e06003076c36fb392e0b2bbb282ac9bfda01b1423c350106"
        "47d16d9547d16d959de117abf1969b14ab4f05c9cab216b00302010600000100000000"),
    "20261213_020622_348": (
        "f3fb2392a89415d0f65a03085e221bb9550b2bbb282ac9bfda01e7a328ac0108"
        "89d445330eb04e4a0eb04e4aab4f05c9c46443b2b454d9caf1969b14f981c2c70302010800000300000000"),
}
DURGEN = LOGGED["20261213_020622_348"]
CONFIG = EXAMPLES.parents[1] / "build" / "independent-config"


@unittest.skipUnless((CONFIG / "mission_rules.json").is_file(), "Requires static mission tables")
class ConfiguredSeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from generation_config import GenerationConfig
        cls.config = GenerationConfig(CONFIG / "data")

    def test_static_operation_tables_match_logged_descriptors(self):
        for name, expected in LOGGED.items():
            with self.subTest(name=name):
                self.assertEqual(load_seed(EXAMPLES / (name + ".json"), config=self.config), expected)

    def test_additional_mission_and_biome_variants(self):
        recipe = json.loads((EXAMPLES / "20261213_020622_348.json").read_bytes())
        for seed, region in ((1343994931, "mountain_islands"), (1343994953, "surrounding_mountains"),
                             (1343995053, "mix")):
            fields = derive_fields(dict(recipe, operation_seed=seed), config=self.config)
            self.assertEqual(self.config.parameters(fields)["region_name"], "region_sandy_" + region)
            if seed == 1343994931:
                self.assertEqual(fields["mission_id"], 0x2ef80b86)
                from generation_seed import _report
                report = _report(encode_seed(fields), config=self.config)
                self.assertTrue(all(report["cross_checks"].values()))
                self.assertTrue(all(report["labels"]["objectives"]))

    def test_projectors_resolve_for_all_planets_and_factions(self):
        from generation_projectors import projectors
        self.assertEqual(len(self.config.planets), 438)
        for key in self.config.planets:
            for race, name in enumerate(("bugs", "bots", "illuminate"), 2):
                names = projectors(self.config, dict(planet_settings=key, race=race))
                self.assertEqual(len(names), 4)
                self.assertIn(name + "_enemy_faction_projector", names)

    def test_structured_projector_depends_on_variant(self):
        from generation_projectors import projectors
        for planet, mission, expected in ((897386910, 0x3428204c, "super_earth_city"),
                                          (3621417917, 0x4e931a5a, "factory_city")):
            recipe = dict(planet_settings=planet, difficulty=7, operation_seed=1, mission_index=1,
                          mission_id=mission, flag_c5=0, effect_ids=[])
            fields = derive_fields(recipe, config=self.config)
            names = projectors(self.config, fields)
            self.assertEqual([n for n in names if "scenario" in n], [expected + "_scenario_projector"])

    def test_extended_difficulty_has_its_own_location_and_distance_rows(self):
        from generation_outposts import _counts
        recipe = dict(planet_settings=0x221bb955, difficulty=11, operation_seed=2, mission_index=0,
                      flag_c5=0, effect_ids=[])
        for operation, quota in ((0x8c136427, [0, 3, 6, 3]), (0xa7508e58, [0, 3, 6, 3]),
                                 (0xa6b6b774, [3, 3, 6, 0])):
            fields = derive_fields(dict(recipe, operation_settings_id=operation), config=self.config)
            self.assertEqual(_counts(fields, config=self.config), quota)
            self.assertAlmostEqual(self.config.parameters(fields)["mission_fraction"], .76)
            with self.assertRaises(ValueError):
                _counts(fields)
            with self.assertRaises(ValueError):
                self.config.parameters(dict(fields, difficulty=12))

    def test_blitz_retry_radius_saturates(self):
        fields = decode_seed(LOGGED["20261212_193633_479"])
        values = [self.config.parameters(dict(fields, _restarts=i))["mission_fraction"]
                  for i in (0, 1, 10, 15)]
        self.assertLess(values[0], values[1])
        self.assertLess(values[1], values[2])
        self.assertEqual(values[2], values[3])
        self.assertAlmostEqual(values[2], .38)

    def test_static_projection_rejects_corruption(self):
        from generation_mission_rules import MissionRules
        payload = (CONFIG / "mission_rules.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "Unexpected mission rules"):
            MissionRules(payload[:-1])


class GenerationSeedTests(unittest.TestCase):
    def test_forward_and_roundtrip(self):
        for name, expected in LOGGED.items():
            with self.subTest(capture=name):
                example = EXAMPLES / (name + ".json")
                recipe = json.loads(example.read_text(encoding="utf-8"))
                self.assertNotIn("seed", recipe)
                self.assertNotIn("objective_ids", recipe)
                self.assertNotIn("mission_seed", recipe)
                self.assertNotIn("mission_id", recipe)
                self.assertIn("operation_settings_id", recipe)
                self.assertNotIn("planet_name_id", recipe)
                self.assertEqual(load_seed(example), expected)
                self.assertEqual(encode_seed(decode_seed(expected.upper())), expected)

    def test_operation_previews(self):
        # Additional minimap previews for the same backend operations.
        previews = {
            "20261212_193633_479": {0: 0x2EB0A566},
            "20261212_212823_395": {0: 0xC4E5F4E1, 2: 0x11A97E22},
            "20261212_231025_223": {0: 0x8EC2C315, 1: 0x11670381},
            "20261212_232744_197": {1: 0x937B735F, 2: 0x6E7FDB62},
            "20261213_015401_222": {0: 0xE7A328AC, 2: 0x6E079048},
            "20261213_020622_348": {0: 0x66973339},
        }
        for name, expected in previews.items():
            recipe = json.loads((EXAMPLES / (name + ".json")).read_text())
            for index, mission_id in expected.items():
                with self.subTest(capture=name, index=index):
                    self.assertEqual(operation_mission_id(
                        recipe["operation_settings_id"], recipe["difficulty"],
                        recipe["operation_seed"], index), mission_id)

    def test_explicit_mission_and_legacy_planet_field(self):
        recipe = json.loads((EXAMPLES / "20261213_020622_348.json").read_text())
        del recipe["operation_settings_id"]
        recipe.update(mission_id=0xE7A328AC, planet_seed=0x15D0F65A)
        fields = derive_fields(recipe)
        self.assertEqual(encode_seed(fields), DURGEN)
        fields["planet_seed"] = fields.pop("planet_name_id")
        self.assertEqual(encode_seed(fields), DURGEN)

    def test_fields_and_order(self):
        data = decode_seed(DURGEN)
        self.assertEqual(data["planet_settings"], 0x221BB955)
        self.assertEqual(data["mission_seed"], 0x2392A894)
        self.assertEqual(data["mission_tags"], [2, 1, 8])
        self.assertEqual(data["objective_ids"][1:3], [0x0EB04E4A] * 2)
        self.assertEqual(data["mission_mode"], "0x0b2bbb282ac9bfda")
        data.update(field_a9=[4, 2, 1], field_ad=[9, 8], field_c4=[1, 0xFFFFFFFF],
                    effect_ids=[3, 3], mission_tags=[], objective_ids=[7] * 32)
        self.assertEqual(decode_seed(encode_seed(data)), data)

    def test_signed_seed_and_negative_controls(self):
        self.assertEqual(mission_seed(-1523288064, 1), 0xC2A15C95)
        self.assertEqual(mission_seed(0xA5347800, 1), 0xC2A15C95)
        self.assertEqual(mission_roll(0x2392A894), 94)
        recipe = json.loads((EXAMPLES / "20261213_020622_348.json").read_text())
        for change in (dict(operation_seed=1343994928), dict(mission_index=1), dict(difficulty=6)):
            derived = derive_fields(recipe | change)
            self.assertNotEqual(derived["objective_ids"], decode_seed(DURGEN)["objective_ids"])
        for change in (dict(mission_index=-1), dict(difficulty=11), dict(planet_name_id=1),
                       dict(mission_id=0), dict(operation_settings_id=0), dict(difficulty=4),
                       dict(objective_ids=[1]), dict(flag_c5=2)):
            with self.assertRaises(ValueError):
                derive_fields(recipe | change)

    def test_other_missions_same_algorithm(self):
        # Additional level generation outside the seven examples.
        actual = mission_fields(0x485A673C, 6, 0x5F0FB9D2)
        self.assertEqual(actual["mission_tags"], [1, 2])
        self.assertEqual(actual["objective_ids"], [
            0x5B32E136, 0xAF498E2B, 0x81AF60FA, 0x75294EF5, 0xB454D9CA, 0xD333E28D])

    def test_reject_bad_width_version_counts_and_length(self):
        for value in ("", "f3fa" + DURGEN[4:], DURGEN[1:], DURGEN[:-2], DURGEN + "00",
                      DURGEN[:62] + "21" + DURGEN[64:], DURGEN.replace("ab", "gg")):
            with self.assertRaises(ValueError):
                decode_seed(value)
        for bad in (dict(unknown=2), dict(roll=True), dict(mission_seed=-1), dict(difficulty=256),
                    dict(mission_mode=2**64), dict(mission_tags=[1] * 9), dict(field_a9=[1] * 4),
                    dict(field_ad=[1] * 3), dict(field_c4=[1] * 5), dict(effect_ids=[1] * 9)):
            with self.assertRaises(ValueError):
                encode_seed(decode_seed(DURGEN) | bad)

    def test_structured_input(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "seed.json"
            fields = decode_seed(DURGEN)
            for obj in (fields, {"seed": DURGEN}, {"fields": fields, "seed": DURGEN}):
                path.write_text(json.dumps(obj))
                self.assertEqual(load_seed(path), DURGEN)
            path.write_text(json.dumps({"fields": fields | {"roll": 0}, "seed": DURGEN}))
            with self.assertRaises(ValueError):
                load_seed(path)


class SeedLogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hf = Path(tmp.name)
        self.capture = self.hf / "20261213_020622_348"
        self.capture.mkdir()
        self.start = "180537769-Operation_Mission_Start.json"
        session = "3" * 32
        meta = dict(build="25480438", session=session, mission_start=self.start)
        (self.capture / "scene.json").write_text(json.dumps(meta))
        self.session = self.hf / "logs" / "sessions" / session
        self.log = (f"02:04:37.329 [LevelGeneration] Setting up minimap generation using the "
                    f"{DURGEN} as minimap generation seed\n"
                    f"02:05:44.725 [LevelGeneration] Setting up level generation with seed {DURGEN}\n"
                    "02:06:05.955 [Game] on game state change, Exit: PrepareMission, Enter: Mission\n"
                    "02:06:32.732 [Game] End\n")

    def test_actual_launch_and_private_metadata(self):
        engine = self.session / "engine-logs"
        engine.mkdir(parents=True)
        bodies = self.session / "backend" / "mission-bodies"
        bodies.mkdir(parents=True)
        sta = dict(planetIndex=152, warId=801, operationId=2, missionIndex=2, participants=["private"])
        (bodies / self.start).write_text(json.dumps(sta))
        op = dict(seed=1343994926, id=2, difficulty=8, race=3, planetIndex=152, warId=801,
                  operationSettingsId=2807074392)
        (bodies / "123-Operation_Create.json").write_text(json.dumps({"operations": [op]}))
        path = engine / "example.txt"
        path.write_text(self.log)
        report = extract_seed(self.capture, self.hf)
        self.assertTrue(report["cross_checks"]["full_seed_from_recipe"])
        self.assertTrue(report["cross_checks"]["mission_id_from_operation"])
        self.assertNotIn("mission_id", report["recipe"])
        self.assertEqual(report["recipe"]["operation_settings_id"], 2807074392)
        self.assertEqual(report["source"]["line"], 2)
        self.assertNotIn("private", json.dumps(report))
        path.write_text(self.log.splitlines()[0])
        with self.assertRaises(ValueError):
            extract_seed(self.capture, self.hf)

    def test_timed_fallback_rejects_ambiguity_and_stale_mission(self):
        logs = self.hf / "userdata" / "logs"
        logs.mkdir(parents=True)
        path = logs / "console_2026-12-13-02.02.16-aaaabbbb-PC.txt"
        path.write_text(self.log)
        report = extract_seed(self.capture, self.hf)
        self.assertEqual(report["seed"], DURGEN)
        self.assertEqual(report["source"]["origin"], "userdata_timed")
        other = logs / "console_2026-12-13-02.00.00-ccccdddd-PC.txt"
        other.write_text(self.log)
        with self.assertRaises(ValueError):
            extract_seed(self.capture, self.hf)
        path.write_text(self.log.replace("02:05:44", "02:04:44"))
        other.write_text(self.log.replace("02:06:32", "02:06:07.000 [Game] Exit: Mission,\n02:06:32"))
        with self.assertRaises(ValueError):
            extract_seed(self.capture, self.hf)
