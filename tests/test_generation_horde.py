"""Horde settings, component deltas and a complete ordered layout regression."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generate_layout import attempts, level_origins
from generation_clusters import mission_boundary
from generation_config import DLRecord, GenerationConfig
from generation_locations import initial_locations
from generation_mission_rules import MISSION_DELTAS_SHA256, _component_delta, mission_delta_ids
from generation_seed import decode_seed, derive_fields, load_seed
from generation_stamps import unconnected_stamps
from verify_independent import _validate_manifest


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "build" / "independent-config"
FILES = ("inputs.json", "mission_rules.json", "mission_deltas.json",
         "visibility/generated_entities.dl_bin", "visibility/generated_entity_deltas.dl_bin")


class ComponentDeltaTests(unittest.TestCase):
    def test_final_boundary_skips_border_and_outside_templates(self):
        settings = dict(world=128., mission_fraction=.125)
        inside = SimpleNamespace(x=67., y=68., stamp_id=1, category=0, variant=0)
        outside = SimpleNamespace(x=100., y=100., stamp_id=2, category=0, variant=1)
        border = SimpleNamespace(x=0., y=0., stamp_id=0, category=255, variant=255)
        config = SimpleNamespace(stamps={1: 7., 2: 13.})
        regular = SimpleNamespace(f32=lambda _: 3.4028234663852886e38)
        clipped = SimpleNamespace(f32=lambda _: 0.)
        with (patch("generation_clusters.variant", side_effect=[clipped, regular]),
              patch("generation_clusters.stamp_radius", side_effect=lambda radius: radius)):
            self.assertEqual(mission_boundary(config, settings, [border, outside]), .125)
            self.assertEqual(mission_boundary(config, settings, [inside]), 12./64)

    def test_delta_fingerprint_rejects_fabricated_table(self):
        with self.assertRaisesRegex(ValueError, "delta references"):
            mission_delta_ids(b'{"build":25480438,"mission_deltas":{}}')

    def test_only_mission_component_edits_run_in_order(self):
        # Five arrays of keys, groups, components, edits and payload bytes.
        data = bytearray(169)
        for i, (start, count) in enumerate(((80, 1), (96, 1), (104, 2), (128, 3), (164, 5))):
            struct.pack_into("<QI", data, i*16, start, count)
        struct.pack_into("<QQ", data, 80, 123, 0)
        struct.pack_into("<II", data, 96, 2, 0)
        struct.pack_into("<6I", data, 104, 7, 0, 1, 8, 1, 2)
        struct.pack_into("<9I", data, 128, 0, 1, 0, 1, 2, 1, 2, 2, 3)
        data[164:] = b"abcde"
        base = b"12345"
        table = DLRecord(data, 0, 0, len(data))
        self.assertEqual(_component_delta(base, table, None), base)
        self.assertEqual(_component_delta(base, table, 123), b"1bde5")
        with self.assertRaisesRegex(ValueError, "Missing mission entity delta"):
            _component_delta(base, table, 124)
        for edit in ((4, 2, 0), (1, 2, 4)):
            struct.pack_into("<3I", data, 152, *edit)
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "component edit"):
                _component_delta(base, table, 123)


@unittest.skipUnless(all((CONFIG / name).is_file() for name in FILES),
                     "Local build 25480438 mission rules and components unavailable")
class HordeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = GenerationConfig(CONFIG / "data")
        cls.seed = load_seed(ROOT / "examples/seeds/20261212_231025_223.json", config=cls.config)
        cls.fields = decode_seed(cls.seed)

    def test_radius_override_and_sentinel(self):
        scales = self.config.horde_distances
        self.assertAlmostEqual(scales[0x11a97e22], .3)
        self.assertAlmostEqual(scales[0xddd086e1], .4)
        self.assertEqual(scales[0xc341eefa], -1.)
        self.assertEqual(self.config.parameters(self.fields)["mission_fraction"], .11400000005960464)
        with self.assertRaisesRegex(ValueError, "radius override"):
            self.config.parameters(dict(self.fields, mission_id=0xe7a328ac))

    def test_defense_radius_expands_after_routes_in_all_three_factions(self):
        # These are synthetic static inputs, with no recorded native output.
        for race, operation, seed, planet, mission in (
                (2, 0x057b0e1c, 1343994935, 410562438, 0xc341eefa),
                (3, 0x20126884, 1343994928, 572242261, 0x44f0b9ab),
                (4, 0xa6b6b774, 1343994926, 1096398337, 0x937b735f)):
            with self.subTest(race=race):
                fields = derive_fields(dict(operation_seed=seed, operation_settings_id=operation,
                                            mission_index=1, difficulty=7, planet_settings=planet,
                                            flag_c5=0, effect_ids=[]), config=self.config)
                self.assertEqual((fields["race"], fields["mission_id"]), (race, mission))
                params = self.config.parameters(fields)
                self.assertEqual(params["mission_fraction"], 1./1024)
                initial = initial_locations(self.config, fields, fields["mission_seed"])
                self.assertEqual(len(initial), 1)
                self.assertEqual(initial[0].stamp_id, 0x4c05e22cd4ee1678)
                self.assertEqual(mission_boundary(self.config, params, initial)*1024, 131.30784606933594)
                self.assertEqual(params["mission_fraction"], 1./1024)

    def test_horde_initial_anchor_only(self):
        initial = initial_locations(self.config, self.fields, self.fields["mission_seed"])
        anchor, = unconnected_stamps(self.config, initial)
        self.assertEqual(anchor.stamp_id, 0x6647B41EE4829C1B)
        self.assertEqual((anchor.x, anchor.y, anchor.yaw), (1024., 1024., 1.2302225828170776))

    def test_ordered_level_resources_and_matrices(self):
        row = next(attempts(self.config, self.fields, count=1, include_levels=True))
        self.assertEqual(row["parameters"]["boundary_fraction"], row["parameters"]["mission_fraction"])
        levels = level_origins(self.config, self.fields, row)["levels"]
        self.assertEqual(len(levels), 224)
        # F9 ordered resource IDs and float32 matrices, with signed zeros normalized.
        data = b"".join(struct.pack("<Q16f", int(level["hash"], 16),
                                   *(v or 0. for v in level["pose"])) for level in levels)
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         "4776605b5c9f2676320b8bdcd77d2638f588bdb079374451eff40020436f7ffb")

    def test_manifest_binds_radius_and_deltas(self):
        mission = self.fields["mission_seed"]
        manifest = dict(build=25480438, seed=self.seed, fields=self.fields, source="independent_generation",
                        attempts=[mission], effective_seed=mission, sha256={},
                        parameters=self.config.parameters(self.fields),
                        mission_rules_sha256=self.config.mission_rules.sha256,
                        mission_deltas_sha256=MISSION_DELTAS_SHA256)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("height.u16", "material.u32", "zone.u32"):
                (folder/name).write_bytes(name.encode())
                manifest["sha256"][name] = hashlib.sha256(name.encode()).hexdigest()
            path = folder/"independent.json"
            path.write_text(json.dumps(manifest))
            self.assertEqual(_validate_manifest(folder, self.seed, self.config), manifest)
            for key, changed, message in (("mission_deltas_sha256", "0"*64, "fingerprint"),
                                          ("mission_rules_sha256", "0"*64, "fingerprint"),
                                          ("parameters", dict(manifest["parameters"], boundary_fraction=0.), "boundary"),
                                          ("parameters", {"mission_fraction": .38}, "radius")):
                path.write_text(json.dumps({**manifest, key: changed}))
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
                    _validate_manifest(folder, self.seed, self.config)
