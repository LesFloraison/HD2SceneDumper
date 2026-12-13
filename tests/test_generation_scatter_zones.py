"""Synthetic preset routing and optional isolated checks on local stage inputs."""
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import generation_scatter as scatter
import generation_scatter_check as check
import generation_scatter_tables as tables
from generation_config import DLRecord, GenerationConfig
from generation_seed import decode_seed, load_seed
from stingray_hash import id_string64


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "build/independent-config"
CATALOGUE = STATIC / "all_biomes_scatter_rules.json"
if not CATALOGUE.is_file():
    CATALOGUE = ROOT.parent / "HF_analysis/out/all_biomes_scatter_rules.json"


def zone(name=None, override=None):
    data = bytearray(0xc0)
    struct.pack_into("<Q", data, 0xa8, len(data) if name else 2**64-1)
    if name:
        data.extend(name.encode()+b"\0")
    if override:
        struct.pack_into("<QI", data, 0xb0, len(data), 1)
        data.extend(struct.pack("<II", *override))
    return DLRecord(bytes(data), 0, 0, 0xc0)


class TestZoneRules(unittest.TestCase):
    @patch("terrain_materials._run")
    def test_unavailable_species_explicitly_recorded_only_for_absent_registrations(self, run):
        settings = {"game": None, "filediver": None}
        known = {0xa61ceaa04f134e7b, 0x9c8285c985ab6652}
        with self.assertLogs(level="WARNING"):
            self.assertEqual(tables._verify_cells(settings, known), tuple(sorted(known)))
        with self.assertRaisesRegex(ValueError, "Missing active"):
            tables._verify_cells(settings, known | {1})

        def wrong_cell(game, tool, folder, *args):
            (folder / "0x0000000000000001.speedtree.main").write_bytes(bytes(28))

        run.side_effect = wrong_cell
        with self.assertRaisesRegex(ValueError, "cell size"):
            tables._verify_cells(settings, {1})

    def setUp(self):
        self.palette = (1, 2, 3, 4)
        self.fields = dict(planet_settings=1, race=3)
        self.zones = [zone("normal"), zone("normal"), zone(override=(8, 9)), zone()]
        self.config = SimpleNamespace(
            planet=lambda key: SimpleNamespace(u32=lambda off: {0x2e8: 7}[off]),
            records=lambda table: {"zone_data": self.zones}[table])
        normal = id_string64("normal") >> 32
        bands = ((7, 0, 65535),)
        self.library = {7: ("first", {normal: ((200, .5, 1.5, 0, bands, 1),)}),
                        8: ("second", {9: ((100, 2., 2., 0, bands, 3),
                                           (200, .5, .5, 2, ((9, 0, 65535),), 3))})}
        self.rules = tables._select(self.config, self.fields, self.palette, self.library)
        self.material = np.full((4, 4), 7 << 26, "<u4")
        self.height = np.tile(np.array([0, 10000, 40000, 65535], "<u2"), (4, 1))

    def generate(self, word, **kwargs):
        return scatter.generate(self.height, self.material, np.full((4, 4), word, "<u4"),
                                radius_m=24, species_rules=self.rules, zone_palette=self.palette, **kwargs)

    def test_palettes_share_presets_and_preserve_registration_order(self):
        self.assertEqual(self.rules.biome, "first")
        self.assertEqual(self.rules.indices, (0, 0, 1, 2))
        self.assertEqual(self.rules.species, ((200, True), (100, True)))
        base = self.generate(127)
        self.assertEqual(base.tobytes(), self.generate((1 << 17) | 127).tobytes())
        self.assertEqual(len(self.generate((3 << 17) | 127)), 0)
        mixed = self.generate((2 << 27) | (15 << 12) | 127)
        self.assertEqual(len(mixed), len(base))
        self.assertEqual(set(mixed["id"]), {100, 200})
        self.assertTrue(np.all(mixed["id"][1:] <= mixed["id"][:-1]))
        self.assertTrue(np.all(mixed["v"][mixed["id"] == 100, 3] == 2))
        # Resource 200 is active in zone 1 but its zone 3 band requires faction 2.
        self.material.fill(9 << 26)
        self.assertEqual(len(self.generate(2 << 17 | 127)), 0)

    def test_upright_uses_third_draw_for_scale(self):
        xy = np.array([0], np.int32)
        _, records = scatter._batch(self.height, self.material, np.full((4, 4), 127, "<u4"),
                                    xy, xy, 680**2, 2, self.palette,
                                    scatter._compile(self.rules, self.palette, 3))
        self.assertEqual(len(records), 256)
        self.assertTrue(np.all(records["v"][:, 4:7] == (0, 0, 1)))
        self.assertTrue(np.all(records["v"][:, 8:11] == (1, 0, 0)))
        state = scatter.pattern_tile()[0][:16, :16].ravel()
        for _ in range(3):
            roll, state = scatter._draw(state)
        np.testing.assert_array_equal(records["v"][:, 3], (.5+roll.astype(float)*2**-32).astype("<f4"))

    def test_invalid_or_mismatched_sources(self):
        with self.assertRaisesRegex(ValueError, "filter"):
            self.generate(127, active_filter=2)
        with self.assertRaisesRegex(ValueError, "palette"):
            tables._select(self.config, self.fields, [1, 1], self.library)
        self.zones[0] = zone("unknown")
        with self.assertRaisesRegex(ValueError, "No scatter preset"):
            tables._select(self.config, self.fields, self.palette, self.library)
        self.zones[0] = zone("normal", (8, 9))
        with self.assertRaisesRegex(ValueError, "layered"):
            tables._select(self.config, self.fields, self.palette, self.library)
        with self.assertRaisesRegex(ValueError, "25480438"):
            tables.catalogue(dict(biomes={}))

    def test_empty_zone_has_no_procedural_instances(self):
        self.palette = (4,)
        self.rules = tables._select(self.config, self.fields, self.palette, self.library)
        self.assertEqual(self.rules.species, ())
        self.assertEqual(len(self.generate(127)), 0)


@unittest.skipUnless(CATALOGUE.is_file() and (STATIC / "data").is_dir(), "Requires local static tables")
class TestBuildTables(unittest.TestCase):
    def test_all_registrations(self):
        library = tables.catalogue(json.loads(CATALOGUE.read_bytes()))
        config = GenerationConfig(STATIC / "data")
        self.assertFalse({p.u32(0x2e8) for p in config.planets.values()} - library.keys())
        presets = [rows for _, zones in library.values() for rows in zones.values()]
        self.assertEqual((len(library), len(presets)), (28, 118))
        self.assertEqual(sum(len(row[4]) for rows in presets for row in rows), 4576)
        for rows in presets:
            scatter._table(2, rows)  # enables all native and faction bands, rejecting overlaps

    @unittest.skipUnless(sys.platform == "win32", "Requires Windows single-precision trigonometry")
    def test_local_stage_inputs(self):
        # The earlier passes are deliberately held fixed for this scatter-only check.
        config = GenerationConfig(STATIC / "data")
        recipes = [path for path in (ROOT / "examples/seeds").glob("*.json")
                   if (ROOT / "captures" / path.stem / "scatter.bin").is_file()]
        if not recipes:
            self.skipTest("No paired local stage inputs")
        for recipe in recipes:
            directory = ROOT / "captures" / recipe.stem
            with self.subTest(recipe=recipe.stem):
                fields = decode_seed(load_seed(recipe, config=config))
                meta = json.loads((directory / "terrain.json").read_bytes())
                params = config.parameters(fields)
                rules = tables.rules_for(config, fields, meta["zone_palette"], {"scatter_rules": CATALOGUE})
                predicted = check.from_rasters(directory, zone_palette=rules.zone_palette,
                                               species_rules=rules, active_filter=fields["race"],
                                               density_tier=meta["density_tier"],
                                               radius_m=params["world"]*params["fraction"]*.5)
                result = check.compare(predicted, directory)
                self.assertTrue(result["verified"], result)
