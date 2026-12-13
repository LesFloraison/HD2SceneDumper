"""Static mission selection checks. No game process or captured scene is required."""
from collections import Counter
from pathlib import Path
import struct
import unittest

from generation_config import GenerationConfig
from generation_mission_rules import (LEGACY_MODIFIERS, MissionRules, _LEGACY_EXCLUSIONS,
                                      _LEGACY_MISSION_COUNTS, mission_modifiers, serialize)
from generation_seed import decode_seed, derive_fields, encode_seed
from mission_objectives import Candidate, Mission, _advance, select_objectives
from prepare_mission_rules import project, project_modifiers


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "build" / "independent-config"
TABLES = ROOT / ".cache" / "gen" / "tables.bin"


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.rules = MissionRules.__new__(MissionRules)
        self.rules.mission_counts = _LEGACY_MISSION_COUNTS
        self.rules.missions = {
            i: dict(enabled=True, race=3, kind=i, low=1, high=11, flags=[i]) for i in range(1, 4)
        }
        self.op = dict(enabled=True, race=3, low=1, high=11, entries=[(i, 1.) for i in range(1, 4)],
                       quotas=[(2, 1, 1, 1.), (1, 1, 2, 1.)])
        self.rules.operations = {5: self.op}

    def test_quota_order_and_unweighted_kind_draw(self):
        # The mandatory kinds follow quota order. Kind 3 has no quota but
        # counts for the third draw, even though only kind 1 has weight.
        state = 1234
        for index, kind in enumerate((2, 1, 1)):
            if index == 2:
                state = _advance(state)
            state = _advance(state)
            self.assertEqual(self.rules.operation(5, 6, 1234, index, {1, 2, 3}), (kind, state >> 32))
        self.assertEqual(self.rules.operation(5, 6, 1234, 2, {1, 2}),
                         (1, _advance(_advance(_advance(1234))) >> 32))

    def test_empty_required_kind_and_region_wildcard(self):
        with self.assertRaisesRegex(ValueError, "No eligible mission"):
            self.rules.operation(5, 1, 0, 0, {4})
        self.rules.missions[1]["flags"] = [0]
        self.assertEqual(self.rules.operation(5, 1, 0, 0, {4}), (1, _advance(0) >> 32))
        for difficulty, count in enumerate(self.rules.mission_counts, 1):
            self.rules.operation(5, difficulty, 0, count - 1, {1, 2, 3})
            with self.assertRaises(ValueError):
                self.rules.operation(5, difficulty, 0, count, {1, 2, 3})

        self.rules.mission_counts = (2,)
        self.rules.operation(5, 1, 0, 1, {1, 2, 3})
        with self.assertRaisesRegex(ValueError, "difficulty budget"):
            self.rules.operation(5, 1, 0, 2, {1, 2, 3})

    def test_fixed_slot_and_exclusion_mask(self):
        step = Candidate("step", maximum=2, start=1)
        fixed = Candidate("fixed", maximum=4, start=4, fixed=True)
        main = Candidate("main", start=1)
        a, b = Candidate("a", exclusion=1), Candidate("b", exclusion=1)
        other = Candidate("other")
        row = Mission(3, 8, 1, 11, (step, fixed, main), (a, b, other))
        for seed in range(32):
            result = select_objectives(9, 11, seed, row, (), (0, 2, 3), 1)["objective_ids"]
            self.assertEqual(result[:7], [step.id]*2 + [fixed.id]*4 + [main.id])
            self.assertEqual(len(result), 9)
            self.assertIn(other.id, result[7:])
            self.assertEqual(sum(k in (a.id, b.id) for k in result[7:]), 1)


@unittest.skipUnless(all((TABLES.parent / name).is_file() for name in
                         ("tables.bin", "operations.bin", "level.bin")), "Requires original static exports")
class ProjectionTests(unittest.TestCase):
    def test_modifiers_keep_mission_and_pattern_row_order(self):
        image = (TABLES.parent / "level.bin").read_bytes()
        data = project_modifiers(image)
        self.assertEqual(len(data), 144)
        rows = mission_modifiers(data)
        self.assertEqual(list(rows), [6, 2, 7, 8])
        self.assertEqual(rows, LEGACY_MODIFIERS)
        self.assertEqual(rows[7].outposts, 1.25)
        self.assertAlmostEqual(rows[8].maps[2], .85)
        self.assertEqual(rows[8].patterns, (1., 1., 1.))
        with self.assertRaisesRegex(ValueError, "mission modifiers"):
            mission_modifiers(data[:-1])

    def test_both_fingerprints_and_source_columns(self):
        source = TABLES.parent
        data = TABLES.read_bytes()
        doc = project(data, (source / "operations.bin").read_bytes(), (source / "level.bin").read_bytes())
        current = MissionRules(serialize(doc))
        self.assertEqual(current.schema, 2)
        del doc["schema"]
        for obj in doc["objectives"].values():
            del obj["exclusion"]
        for item in doc["difficulty"]:
            del item["mission_count"]
        old = MissionRules(serialize(doc))
        self.assertEqual(old.schema, 1)
        self.assertEqual(current.difficulty, old.difficulty)
        start = 162 * 0x380
        for i, count in enumerate(current.mission_counts):
            pos = start + 0x9000 + i * 0x330 + 0x108
            self.assertEqual(count, struct.unpack_from("<I", data, pos)[0])
            self.assertEqual(count, struct.unpack_from("<I", current.difficulty[i], 0x108)[0])
        for i in range(1, 153):
            pos = start + 0xa0 * i
            oid, = struct.unpack_from("<I", data, pos)
            self.assertEqual(current.objectives[oid]["exclusion"], data[pos + 0x2c])
        for mid, item in current.missions.items():
            if not item["enabled"]:
                continue
            for flag in current.region_flags(mid):
                for d in range(item["low"], min(11, item["high"]) + 1):
                    try:
                        expected = old.fields(mid, d, 0x12345678, flag)
                    except ValueError as exc:
                        with self.assertRaisesRegex(ValueError, str(exc)):
                            current.fields(mid, d, 0x12345678, flag)
                    else:
                        self.assertEqual(current.fields(mid, d, 0x12345678, flag), expected)


@unittest.skipUnless((CONFIG / "mission_rules.json").is_file(), "Requires local static rules")
class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = MissionRules((CONFIG / "mission_rules.json").read_bytes())

    @unittest.skipUnless(TABLES.is_file(), "Requires original static export")
    def test_legacy_defaults_match_random_pool_columns(self):
        data = TABLES.read_bytes()
        start = 162 * 0x380
        counts = tuple(struct.unpack_from("<I", data, start + 0x9000 + i*0x330 + 0x108)[0]
                       for i in range(11))
        self.assertEqual(counts, _LEGACY_MISSION_COUNTS)
        pooled = {oid for m in self.rules.missions.values()
                  for oid, _, _, category, _, _ in m["slots"] if category >= 2}
        masks = {}
        for i in range(1, 153):
            at = start + i * 0xa0
            oid, = struct.unpack_from("<I", data, at)
            if oid in pooled and data[at + 0x2c]:
                masks[self.rules.objectives[oid]["name"]] = data[at + 0x2c]
        self.assertEqual(masks, _LEGACY_EXCLUSIONS)

    def test_logged_step_before_primary(self):
        for mid, difficulty, seed, flag, expected in (
                (0x66973339, 5, 0x7ab2038e, 1,
                 [0xc62ef090, 0x89d44533, 0x6cac3f28, 0x6cac3f28, 0xbfc502e7]),
                (0x23cdb47a, 4, 0xdacfbd9a, 2,
                 [0x0291dd0a, 0x7ab516fd, 0x86cfeedb, 0xf1969b14, 0x3209b101])):
            result = self.rules.fields(mid, difficulty, seed, flag)
            self.assertEqual(result["objective_ids"], expected)

    def test_enabled_mission_slots(self):
        tested = Counter()
        for mid, mission in self.rules.missions.items():
            if not mission["enabled"]:
                continue
            for flag in self.rules.region_flags(mid):
                for d in range(mission["low"], min(11, mission["high"]) + 1):
                    primary = [k for k, _, _, c, _, _ in mission["slots"] if c == 0
                               and (not (allowed := self.rules.objectives[k]["flags"]) or flag in allowed)]
                    if not primary:
                        with self.assertRaisesRegex(ValueError, "No primary"):
                            self.rules.fields(mid, d, 0, flag)
                        continue
                    out = self.rules.fields(mid, d, 0, flag)
                    self.assertTrue(set(out["objective_ids"]).intersection(primary))
                    self.assertLessEqual(len(out["objective_ids"]), 32)
                    tested[mid] += 1
        self.assertEqual((len(tested), sum(tested.values())), (130, 1316))

    @unittest.skipUnless((CONFIG / "data").is_dir(), "Requires unplaced planet tables")
    def test_operation_region_difficulty_matrix(self):
        """Check structural coverage independently of the supported scene modes."""
        cfg = GenerationConfig(CONFIG / "data")
        variants = {frozenset(cfg.region_flags(p, b, [])): (p, b) for p in cfg.planets for b in (0, 1)}
        self.assertEqual(len(variants), 7)
        tested = set()
        total = 0
        for key, op in self.rules.operations.items():
            if not op["enabled"]:
                continue
            for d in range(op["low"], min(11, op["high"]) + 1):
                eligible = [self.rules.missions[mid] for mid, _ in op["entries"]
                            if self.rules.missions[mid]["enabled"]
                            and self.rules.missions[mid]["low"] <= d <= self.rules.missions[mid]["high"]]
                for flags, (planet, branch) in variants.items():
                    # A wildcard mission can only be used when this region
                    # has a primary objective for it. Check that independently.
                    choices = [m for m in eligible if 0 in m["flags"] or flags.intersection(m["flags"])]
                    if not choices or not all(any(c == 0 and (not (f := self.rules.objectives[k]["flags"])
                                                               or flags.intersection(f))
                                                  for k, _, _, c, _, _ in m["slots"]) for m in choices):
                        continue
                    for index in range(self.rules.mission_counts[d-1]):
                        for seed in (0, -1, 78, 0x80000000, 0x7fffffff):
                            recipe = dict(operation_settings_id=key, operation_seed=seed, mission_index=index,
                                          difficulty=d, planet_settings=planet, flag_c5=branch, effect_ids=[])
                            fields = derive_fields(recipe, config=cfg)
                            self.assertEqual(decode_seed(encode_seed(fields)), fields)
                            tested.add((key, d, index))
                            total += 1
        self.assertEqual(len({k for k, d, i in tested}), 24)
        self.assertEqual(len({(k, d) for k, d, i in tested}), 254)
        self.assertEqual((len(tested), total), (622, 11090))
