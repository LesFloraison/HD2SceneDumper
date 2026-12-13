"""Mission kinds 3, 7 and 8. Static inputs only."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from generation_border import paint_faction_zone
from generation_clusters import clusters
from generation_config import GenerationConfig
from generation_locations import Catalogue, initial_locations
from generation_outposts import _counts, outposts, secondary_outposts
from generation_passes import pass_seed
from generation_seed import derive_fields


CONFIG = Path(__file__).resolve().parents[1] / "build" / "independent-config"
FILES = ("inputs.json", "mission_rules.json", "mission_deltas.json",
         "visibility/generated_entities.dl_bin", "visibility/generated_entity_deltas.dl_bin")


class OutpostTests(unittest.TestCase):
    def test_kind_seven_rounding_and_tier_order(self):
        fields = dict(mission_kind=7, difficulty=6, race=2, objective_ids=[])
        for quotas, primary, secondary in (
                ([0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]),
                ([1, 0, 0, 0], [1, 0, 0, 0], [1, 0, 0, 0]),
                ([0, 1, 1, 0], [0, 2, 1, 0], [0, 2, 1, 0]),
                ([0, 5, 0, 1], [0, 7, 0, 1], [0, 6, 0, 2])):
            with self.subTest(quotas=quotas):
                row = SimpleNamespace(u32=lambda offset: quotas[((offset-4) // 4) % 4])
                config = SimpleNamespace(difficulty=lambda level: row)
                self.assertEqual(_counts(fields, config=config), primary)
                self.assertEqual(_counts(fields, secondary=True, config=config), secondary)
                self.assertEqual(_counts(dict(fields, mission_kind=1), config=config), quotas)


@unittest.skipUnless(all((CONFIG / name).is_file() for name in FILES),
                     "Requires local build 25480438 tables and level resources")
class SpecialMissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = GenerationConfig(CONFIG / "data")

    def fields(self, seed=1, **choice):
        recipe = dict(planet_settings=0x221bb955, operation_seed=seed, mission_index=0,
                      difficulty=6, flag_c5=0, effect_ids=[], **choice)
        return derive_fields(recipe, config=self.config)

    def test_infiltration_clusters_and_retries(self):
        config = self.config
        for seed, mid in enumerate((0x26daee26, 0x892e1f56, 0x365c15a3), 1):
            with self.subTest(seed=seed):
                fields = self.fields(seed, operation_settings_id=0xfda460d7)
                self.assertEqual((fields["mission_id"], fields["mission_kind"]), (mid, 8))
                for retry, limit in ((0, .9), (5, .95), (10, 1.), (20, 1.)):
                    params = config.parameters(fields, restarts=retry)
                    self.assertAlmostEqual(params["mission_fraction"], .38 * limit)
                scene_seed = fields["mission_seed"]
                initial = initial_locations(config, fields, scene_seed)
                groups = clusters(config, fields, scene_seed, initial)
                respawns = [sum(initial[i].kind == 9 for i in g.members) for g in groups]
                self.assertEqual(respawns, [2, 1, 1])
                self.assertEqual(sorted(i for g in groups for i in g.members), list(range(len(initial))))

    def test_kind_three_entity_defaults_and_placement(self):
        fields = self.fields(operation_settings_id=0x5b9beaf8)
        self.assertEqual((fields["mission_id"], fields["mission_kind"]), (0xccac965e, 3))
        for mid, scale in ((0x9f772b40, .25), (0xd328bd53, .25), (0x317ef3ed, 1.),
                           (0xccac965e, .3), (0x5100f5ba, .6)):
            params = self.config.parameters(self.fields(mission_id=mid))
            self.assertAlmostEqual(params["mission_fraction"], .38 * scale)
        seed = fields["mission_seed"]
        initial, streams = Catalogue(self.config, fields).place(seed)
        self.assertEqual(set(streams), {22})
        anchor, = initial
        self.assertEqual((anchor.kind, anchor.flags & 2), (7, 0))
        self.assertEqual(outposts(self.config, fields, seed, initial), [])
        self.assertEqual(secondary_outposts(self.config, fields, seed), [])
        self.assertEqual(paint_faction_zone(self.config, fields, seed, initial),
                         pass_seed(seed, "add_super_earth_zone"))

    def test_kind_seven_requires_explicit_selection(self):
        rules = self.config.mission_rules
        offered = {mid for op in rules.operations.values() if op["enabled"] for mid, _ in op["entries"]}
        ids = {mid for mid, row in rules.missions.items() if row["enabled"] and row["kind"] == 7}
        self.assertEqual(len(ids), 7)
        self.assertTrue(ids.isdisjoint(offered))
        for mid in ids:
            with self.subTest(mid=hex(mid)):
                fields = self.fields(mission_id=mid)
                initial = initial_locations(self.config, fields, fields["mission_seed"])
                self.assertEqual(sum(loc.kind == 3 for loc in initial), 5)
                self.assertEqual(_counts(fields, secondary=True, config=self.config), [2, 1, 1, 0])

    def test_tutorial_stays_out_of_planet_layouts(self):
        fields = self.fields(mission_id=0x31506322)
        self.assertEqual(fields["mission_kind"], 5)
        with self.assertRaisesRegex(ValueError, "Unsupported mission size"):
            self.config.parameters(fields)
