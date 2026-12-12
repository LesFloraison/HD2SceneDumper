import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import terrain_materials as tm


def projector():
    """Minimal synthetic unit resource. Local slot 4 maps to splatmap layer 12."""
    data = bytearray(512)
    struct.pack_into("<I", data, 76, 128)
    struct.pack_into("<I", data, 128, 320)
    for i, (key, kind, value) in enumerate([
        (0x84e2a9fa, 2, struct.pack("<f", 12)),
        (0x1c6b8264, 2, struct.pack("<f", 5)),
        (0xd26218f5, 0x6b, struct.pack("<Q", 0x1122334455667788)),
    ]):
        index = 8 + i * 20
        offset = 128 + i * 32
        struct.pack_into("<5I", data, 132 + index, key, index + 20 if i < 2 else 0xffffffff,
                         0xffffffff, 4, offset)
        struct.pack_into("<4I", data, 132 + offset, 4, 0xffffffff, kind, len(value))
        data[148 + offset:148 + offset + len(value)] = value
    return data


class TerrainMaterialsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.game = root / "HF" / "game"
        (self.game / "data").mkdir(parents=True)
        self.fd = root / "filediver.exe"
        self.fd.touch()
        self.cache = root / "cache"
        self.specific = "deciduous_planet_specific_projector"
        self.catalogue = {self.specific: {"12": dict(tiling=0.25, baked=False, name="grass",
                                                    material="0x001", albedo="0x002", nar="0x003")},
                          "moor_planet_specific_projector": {},
                          "deciduous_planet_generic_projector": {}}

    def test_data_driven_material_slot(self):
        src = projector()
        self.assertEqual(tm._projector(src), {12: dict(material="0x1122334455667788", tiling=0.2)})
        struct.pack_into("<I", src, 144, 8)
        with self.assertRaises(ValueError):
            tm._projector(src)

    def test_texture_usage_bindings(self):
        data = bytearray(136)
        struct.pack_into("<I", data, 64, 3)
        data.extend(struct.pack("<3I3Q", 0x1d6fe607, 0, 0xdc88db85, 2, 3, 4))
        self.assertEqual(tm._material(data), dict(albedo="0x0000000000000004", nar="0x0000000000000002"))
        with self.assertRaises(ValueError):
            tm._material(data[:-1])
        struct.pack_into("<I", data, 104, 1)
        data.extend(struct.pack("<5If", 0, 1, 0x51764e98, 0, 4, 17))
        self.assertEqual(tm._material(data)["material_index"], 17)

    def test_live_unit_beats_stale_loaded_resource(self):
        scene = {"unplaced": [{"hash": "0x42e800beb60010b5"}]}
        terrain = {"projectors": ["moor_planet_specific_projector"]}
        chosen = dict(tm._select(self.catalogue, scene, terrain, self.game))
        self.assertEqual(chosen, {self.specific: "world"})
        terrain["projector_overrides"] = ["moor_planet_specific_projector"]
        chosen = dict(tm._select(self.catalogue, scene, terrain, self.game))
        self.assertEqual(chosen, {"moor_planet_specific_projector": "override"})

    def test_planet_hint_breaks_a_tie_only_with_corroborating_species(self):
        session = "aa15"
        start = "1000-Operation_Mission_Start.json"
        directory = self.game.parent / "logs" / "sessions" / session / "backend" / "mission-bodies"
        directory.mkdir(parents=True)
        (directory / start).write_text('{"planetIndex": 281}', encoding="utf-8")
        analysis = self.game.parent.parent / "HF_analysis" / "out"
        analysis.mkdir(parents=True)
        entries = {"planets": [{"idx": 281, "short": "planet_forest_deciduous_base",
                                "scatter_planet_name": "deciduous"}],
                   "zones": [{"idx": 4, "scatter_a8_hash": 5}]}
        (analysis / "zones_and_planets_dump.json").write_text(json.dumps(entries), encoding="utf-8")
        plants = [{"speedtree_id": f"0x{i:016x}", "rules": [{"filter": 0}]} for i in range(5)]
        biome = {"zones": {"default": {"zone_hash": "0x5", "species": plants[:3]},
                           "unused": {"zone_hash": "0x7", "species": plants[3:]}}}
        rules = {"biomes": {"deciduous": biome, "deciduous_autumn": biome}}
        (analysis / "all_biomes_scatter_rules.json").write_text(json.dumps(rules), encoding="utf-8")
        scene = dict(session=session, mission_start=start)
        self.assertEqual(dict(tm._select(self.catalogue, scene, {}, self.game)), {})
        terrain = {"species": [{"id": p["speedtree_id"]} for p in plants[:3]], "zone_palette": [4]}
        chosen = dict(tm._select(self.catalogue, scene, terrain, self.game))
        self.assertEqual(chosen[self.specific], "inferred")
        self.assertEqual(chosen["deciduous_planet_generic_projector"], "inferred")
        scene["session"] = "../aa15"
        self.assertEqual(dict(tm._select(self.catalogue, scene, terrain, self.game)), {})

    def test_ambiguous_and_unknown_candidates_are_reported(self):
        terrain = {"projectors": [*self.catalogue, "unknown"]}
        with self.assertLogs("terrain_materials", level="WARNING"):
            chosen = dict(tm._select(self.catalogue, {}, terrain, self.game))
        self.assertEqual(chosen, {"deciduous_planet_generic_projector": "loaded"})

    def test_full_binding_and_approximation_flags(self):
        with patch.object(tm, "_catalogue", return_value=self.catalogue), \
                patch.object(tm, "_textures", return_value={"0x002": "c.png", "0x003": "n.png"}):
            direct = tm.resolve_terrain({}, {"projectors": [self.specific]}, self.game,
                                        self.fd, self.cache)
            self.assertTrue(direct[12]["verified"])
            self.assertFalse(direct[12]["tiling_verified"])
            self.assertEqual(direct[12]["nar"], "n.png")
            fallback = tm.resolve_terrain({}, {"biome": "deciduous"}, self.game, self.fd, self.cache)
            self.assertFalse(fallback[12]["verified"])
            self.assertEqual(fallback[12]["albedo"], "c.png")

    def test_legacy_fixture_uses_material_index_only_for_old_build(self):
        self.catalogue[self.specific]["12"]["material_index"] = 18
        with patch.object(tm, "_catalogue", return_value=self.catalogue), \
                patch.object(tm, "_textures", return_value={"0x002": "c.png"}):
            context = {"projectors": [self.specific], "active_slots": [12, 18]}
            old = tm.resolve_terrain({"build": "24826606"}, context, self.game, self.fd, self.cache)
            new = tm.resolve_terrain({"build": "25480438"}, context, self.game, self.fd, self.cache)
            self.assertEqual(list(old), [18])
            self.assertEqual(list(new), [12])
            self.assertEqual(old[18]["projector_slot"], 12)
            self.assertEqual(new[12]["shader_material_index"], 18)
            self.assertFalse(old[18]["verified"])
