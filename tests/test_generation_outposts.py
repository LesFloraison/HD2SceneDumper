from collections import Counter
import hashlib
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

from generation_config import DLRecord, GenerationConfig
from generation_locations import Catalogue, _assign_regions, eligible, initial_locations, mode_flags, retry_scale
from generation_outposts import _counts, _outpost_flags, outposts, secondary_outposts
from generation_passes import retry_seed
from generation_seed import decode_seed, derive_fields, load_seed


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "build" / "independent-config" / "data"
DURGEN = ROOT / "examples" / "seeds" / "20261213_020622_348.json"


class OutpostTests(unittest.TestCase):
    def test_mode_flags_select_matching_location_filter(self):
        mode = DLRecord(struct.pack("<12x4I", 1, 2, 0, 3), 0, 0, 28)
        enabled = mode_flags(mode)
        self.assertEqual(enabled, {1, 2})
        template = bytearray(456)
        struct.pack_into("<H", template, 0x60, 0x3fc)
        struct.pack_into("<I", template, 0x70, 7)
        template[0x190] = 1
        region = DLRecord(template, 0, 0, len(template))
        rule = bytearray(68)
        for i in range(3):
            struct.pack_into("<QI", rule, 8+16*i, 56+4*i, 1)
        struct.pack_into("<3I", rule, 56, 1, 2, 3)
        filters = {7: DLRecord(rule, 0, 0, 56)}
        fields = dict(difficulty=2)
        self.assertTrue(eligible(region, fields, filters, enabled))
        for wrong in ({1}, {2}, {1, 2, 3}):
            self.assertFalse(eligible(region, fields, filters, wrong))

    @unittest.skipUnless((DATA.parent / "mission_rules.json").is_file() and
                         (DATA.parent / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_shared_objectives_and_planet_exclusions(self):
        cfg = GenerationConfig(DATA)
        for mission_id, primary in ((0x485a673c, "cy_steal_battery_cores"),
                                    (0x3742151c, "il_dropoff_black_box"),
                                    (0x6e7fdb62, "gen_upload_data")):
            with self.subTest(mission_id=mission_id):
                fields = derive_fields(dict(operation_seed=1343994926, mission_index=1, difficulty=7,
                                            mission_id=mission_id, planet_settings=3621417917,
                                            flag_c5=0, effect_ids=[]), config=cfg)
                catalogue = Catalogue(cfg, fields)
                locations, _ = catalogue.place(fields["mission_seed"])
                placed = [cfg.objective_name(loc.objective) for loc in locations if loc.objective]
                self.assertEqual(placed[0], primary)
                if primary == "il_dropoff_black_box":
                    self.assertIn("il_collect_black_box", placed)
                if primary == "gen_upload_data":
                    self.assertIn(0xece7ef4e, fields["objective_ids"])
                    self.assertNotIn("il_optional_extraction_zone", placed)

    def test_faction_quotas_are_separate(self):
        data = bytearray(0x100)
        for race in (2, 3, 4):
            struct.pack_into("<4I", data, 0x34 + 16*race, race, 1, 0, 0)
            struct.pack_into("<4I", data, 0x84 + 16*race, 0, 0, 1, race)
        cfg = SimpleNamespace(difficulty=lambda n: DLRecord(data, 0, 0, len(data)))
        for race in (2, 3, 4):
            fields = dict(mission_kind=6, race=race, difficulty=5, objective_ids=[])
            self.assertEqual(_counts(fields, config=cfg), [race, 1, 0, 0])
            self.assertEqual(_counts(fields, secondary=True, config=cfg), [0, 0, 1, race])

    def test_regions_reserve_restricted_objective_first(self):
        rng = SimpleNamespace(index=lambda size: 0)
        settings = SimpleNamespace(u32=lambda _: 1)
        chosen = _assign_regions(rng, settings, {1: 1., 2: 1.}, [0, 1, 2], [{1, 2}, {2}, {1}])
        self.assertEqual(chosen, {1: 2, 0: 1})

    def test_flags_cover_minima_before_open_pool(self):
        rng = SimpleNamespace(index=lambda size: size-1)
        minima = {1: 1, 2: 0, 3: 2}
        self.assertEqual(_outpost_flags(rng, minima, Counter()), {1, 3})
        self.assertEqual(_outpost_flags(rng, minima, Counter([3])), {3})
        self.assertEqual(_outpost_flags(rng, minima, Counter([3, 3])), {1})
        self.assertEqual(_outpost_flags(rng, minima, Counter([3, 3, 1])), {1, 2, 3})

    @unittest.skipUnless((DATA.parent / "mission_rules.json").is_file() and
                         (DATA.parent / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_city_and_blitz_initial_template_ids(self):
        # Reference hashes cover the ordered initial resources only. City
        # placement and terrain are separate passes.
        cfg = GenerationConfig(DATA)
        for name, count, digest in (
                ("20261212_193633_479", 8, "2488eb7045d1afd9b1becdec3ecfd04a9bb631e4a4cb369e0252f1208b5dafea"),
                ("20261212_232744_197", 12, "15415329647a519ca356a0d89d4ccc3f00eb4a65c16bde736b6841aec2ce5c3a")):
            with self.subTest(name=name):
                fields = decode_seed(load_seed(DURGEN.with_name(name+".json"), config=cfg))
                locations = initial_locations(cfg, fields, fields["mission_seed"])
                self.assertEqual(len(locations), count)
                ids = b"".join(struct.pack("<Q", loc.stamp_id) for loc in locations)
                self.assertEqual(hashlib.sha256(ids).hexdigest(), digest)

    def test_counts(self):
        fields = decode_seed(load_seed(DURGEN))
        self.assertEqual(_counts(fields), [1, 1, 2, 0])
        self.assertEqual(_counts(fields, secondary=True), [3, 2, 1, 0])
        self.assertEqual(_counts(fields | {"difficulty": 9}, secondary=True), [2, 2, 2, 0])
        self.assertEqual(_counts(fields | {"difficulty": 10}), [0, 1, 2, 1])
        self.assertEqual(_counts(fields | {"difficulty": 1}), [0, 0, 0, 0])
        self.assertEqual(_counts(fields | {"difficulty": 1, "objective_ids": [0xE4D3D6FA]}),
                         [4, 0, 0, 0])
        with self.assertRaises(ValueError):
            _counts(fields | {"mission_kind": 2})

    def test_retry_penalty(self):
        seed = initial = 0x13579024
        for step in range(13):
            self.assertAlmostEqual(retry_scale(initial, seed), max(.01, 1 - .099 * step), places=6)
            seed = retry_seed(seed)

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_durgen_attempts(self):
        cfg = GenerationConfig(DATA)
        fields = decode_seed(load_seed(DURGEN))
        seed = fields["mission_seed"]
        # Reference values recorded immediately after operation 130.
        cases = [
            ([1, 0, 9, 6], [0x3F780721, 0x4006DDA1, 0x3ED01395, 0x40A5E2F9]),
            ([1, 1, 4, 5], [0x40B2AF49, 0x3FD73EDB, 0x40900DE6, 0x3EAD6E01]),
            ([4, 3, 6, 7], [0x401F8E85, 0x404409F1, 0x40B92750, 0x409DF80F]),
        ]
        for variants, angles in cases:
            posts = outposts(cfg, fields, seed, [])
            self.assertEqual([p.category for p in posts], [6, 6, 5, 4])
            self.assertEqual([p.variant for p in posts], variants)
            self.assertEqual([struct.unpack("<I", struct.pack("<f", p.angle))[0] for p in posts], angles)
            for p in posts:
                self.assertEqual((p.group, p.x, p.y, p.z, p.kind, p.subregion, p.flags),
                                 (0x495D456D, 1024., 1024., 0., 3, 1, 64))
            seed = retry_seed(seed)
        self.assertEqual([p.stamp_id for p in posts],
                         [0xF1348C9C384DA96B, 0xD891DAE0A78F89A9, 0x49EC23007868515, 0x31BCA70805DFAA8A])
        queue = secondary_outposts(cfg, fields, fields["mission_seed"])
        self.assertEqual([(p.category, p.variant) for p in queue],
                         [(6, 1), (5, 3), (5, 0), (4, 6), (4, 9), (4, 0)])
        self.assertTrue(all(p.angle == 0. for p in queue))
