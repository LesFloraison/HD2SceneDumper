import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import terrain_materials as tm
from terrain_shading import apply_shading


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
        self.config = root / "build" / "independent-config"
        config = patch.object(tm, "_CONFIG", self.config)
        config.start()
        self.addCleanup(config.stop)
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

    def test_capture_rules_precedence_and_build(self):
        plants = [{"speedtree_id": f"0x{i:016x}", "rules": [{"filter": 0}]} for i in range(3)]
        terrain = {"species": [{"id": p["speedtree_id"]} for p in plants]}
        biome = {"zones": {"default": {"zone_hash": "0x5", "species": plants}}}
        scene = {"build": "25480438"}

        def write_rules(directory, name):
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "all_biomes_scatter_rules.json"
            path.write_text(json.dumps({"build": 25480438, "biomes": {name: biome}}), encoding="utf-8")
            return path

        write_rules(self.game.parent.parent / "HF_analysis" / "out", "moor")
        self.assertEqual(tm._biome(scene, terrain, self.game), "moor")
        write_rules(self.config, "deciduous")
        self.assertEqual(tm._biome(scene, terrain, self.game), "deciduous")
        custom = write_rules(self.cache, "coniferous")
        self.assertEqual(tm._biome(scene, terrain, self.game, scatter_rules=custom), "coniferous")
        with self.assertLogs("terrain_materials", level="WARNING"):
            self.assertIsNone(tm._biome({"build": 24826606}, terrain, self.game))
            self.assertIsNone(tm._biome(scene, terrain, self.game, scatter_rules=self.cache / "missing.json"))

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

    def test_planet_material_then_texture_overrides(self):
        original, target, albedo, replacement, nar = [f"0x{i:016x}" for i in range(1, 6)]
        source = self.catalogue[self.specific]["12"]
        source.update(material=original, shading={"snow_index": 3})
        terrain = dict(projectors=[self.specific],
                       resource_overrides=dict(material={original: target}, texture={albedo: replacement}))

        def extract(game, fd, folder, kind, pattern, *options):
            self.assertEqual((kind, pattern), ("material", target))
            data = bytearray(136)
            struct.pack_into("<I", data, 64, 2)
            data.extend(struct.pack("<2I2Q", 0xdc88db85, 0x1d6fe607, int(albedo, 16), int(nar, 16)))
            (folder / (target + ".material.main")).write_bytes(data)

        with patch.object(tm, "_catalogue", return_value=self.catalogue), \
                patch.object(tm, "_run", side_effect=extract), \
                patch.object(tm, "_textures", return_value={replacement: "new.png", nar: "normal.png"}):
            row = tm.resolve_terrain({}, terrain, self.game, self.fd, self.cache)[12]
            self.assertEqual((row["original_material"], row["material"]), (original, target))
            self.assertEqual((row["albedo"], row["nar"]), ("new.png", "normal.png"))
            self.assertNotIn("snow_index", row.get("shading", {}))
            self.assertEqual((source["material"], source["albedo"]), (original, "0x002"))
            terrain["resource_overrides"]["material"][original] = "*"
            with self.assertLogs("terrain_materials", level="WARNING"):
                self.assertFalse(tm.resolve_terrain({}, terrain, self.game, self.fd, self.cache))

    def test_arctic_pnrb_maps_and_distinct_sampling_rates(self):
        projector = "arctic_planet_specific_projector"
        rows = {}
        for slot, index, base, tile in [
            (9, 3, "0x96eb0557e68fabdc", dict(snow_tile=.75)),
            (13, 2, "0x856baaff700e93ce", dict(snow_tile_01=.2)),
            (16, 3, "0x96eb0557e68fabdc", dict(snow_tile=.75)),
        ]:
            rows[str(slot)] = dict(snow=True, tiling=.25, name="snow", baked=False,
                material=tm._SNOW_MATERIALS[slot][0], shading=dict(base_material=base, snow_index=index,
                    uv_mapping_technique=0, glints="0x91a1cd28100d6a82", **tile))
        slices = [self.game/f"{i}.png" for i in range(4)]
        for i, path in enumerate(slices):
            Image.new("RGBA", (4,4), (100+i,140,255,50+i)).save(path)
        snow = dict(texture="snow_pnrb_array", glints="glitter.png", pnrb=slices,
                    shader=dict(snow_base_color=[1, .5, 0], snow_roughness=.8),
                    control_entity=33, resource_entity=34)

        def resolve():
            return tm.resolve_terrain(dict(build=25480438), dict(projectors=[projector]),
                                      self.game, self.fd, self.cache, source=self.game)

        with patch.object(tm, "_catalogue", return_value={projector: rows}), \
                patch("snow_resources.resolve_snow", return_value=snow) as bindings:
            result = resolve()
            self.assertEqual(set(result), {9, 13, 16})
            self.assertEqual(result[9]["albedo"], result[16]["albedo"])
            for slot, rate in ((9,.140625), (13,.2), (16,.140625)):
                item, layer = result[slot], {"slot": slot}
                apply_shading(layer, item, {}, None, dict(build="25480438"))
                self.assertTrue(layer["tiling_verified"])
                self.assertAlmostEqual(layer["tiling"], rate)
                index = 2 if slot == 13 else 3
                with Image.open(item["albedo"]) as im:
                    self.assertEqual(im.getpixel((0,0)), (255,188,0,50+index))
                with Image.open(item["nar"]) as im:
                    self.assertEqual(im.getpixel((0,0)), (100+index,140,255,204))
            snow["shader"]["snow_base_color"][0] = .4
            self.assertNotEqual(result[9]["albedo"], resolve()[9]["albedo"])
            rows["9"]["shading"]["snow_index"] = 0
            self.assertEqual(set(resolve()), {13,16})
            bindings.return_value = None
            self.assertEqual(resolve(), {})

    def test_city_snow_requires_matching_redirect_and_environment(self):
        name = "super_earth_city_scenario_projector"
        original, target = "0x9a5cb3ffb2771740", "0xc67989b95145d9ce"
        source = dict(material=original, albedo="paving", nar="normals", tiling=.25, baked=False)
        rows = {"28": source}
        overrides = dict(material={original: target}, texture={})
        terrain = dict(projectors=[name], resource_overrides=overrides)
        slices = [self.game / f"{i}.png" for i in range(4)]
        Image.new("RGBA", (2, 2), (11, 22, 255, 44)).save(slices[3])
        snow = dict(texture="snow_pnrb_array", glints="glitter.png", pnrb=slices,
                    shader=dict(snow_base_color=[1, .5, 0], snow_roughness=.8),
                    control_entity=33, resource_entity=34)
        params = {0x51764e98: 16, 0x016ba55d: 3, 0xed8bddbe: .75, 0x8499a8cd: 0, 0x2c0e446c: 0}

        def extract(game, fd, folder, kind, pattern, *options):
            self.assertEqual((kind, pattern), ("material", target))
            data = bytearray(136)
            struct.pack_into("<Q", data, 24, 0x96eb0557e68fabdc)
            struct.pack_into("<I", data, 64, 2)
            struct.pack_into("<I", data, 104, len(params))
            data.extend(struct.pack("<2I2Q", 0x09bdff27, 0x213aa1e1,
                                    0x119fe03a8a7bd62f, 0x91a1cd28100d6a82))
            for i, key in enumerate(params):
                data.extend(struct.pack("<5I", 0, 1, key, 4*i, 4))
            data.extend(struct.pack(f"<{len(params)}f", *params.values()))
            (folder / (target + ".material.main")).write_bytes(data)

        def resolve(build=25480438):
            return tm.resolve_terrain(dict(build=build), terrain, self.game,
                                      self.fd, self.cache, source=self.game)

        with patch.object(tm, "_catalogue", return_value={name: rows}), \
                patch.object(tm, "_run", side_effect=extract), \
                patch("snow_resources.resolve_snow", return_value=snow) as bindings:
            row = resolve()[28]
            self.assertEqual((row["original_material"], row["material"]), (original, target))
            self.assertEqual((row["projector_slot"], row["shader_material_index"]), (28, 16))
            self.assertEqual((row["snow"]["slice"], row["snow"]["repeats_per_metre"]), (3, .140625))
            self.assertTrue(row["verified"] and row["snow"]["rotated"])
            self.assertFalse(row["minimap"])
            self.assertEqual(source["albedo"], "paving")
            self.assertEqual(resolve(build=1), {})
            bindings.return_value = None
            self.assertEqual(resolve(), {})
            bindings.return_value = snow
            with self.assertLogs("terrain_materials", level="WARNING"):
                overrides["texture"]["0x119fe03a8a7bd62f"] = "0x0000000000000001"
                self.assertEqual(resolve(), {})
                overrides["texture"].clear()
                params[0x016ba55d] = 2
                self.assertEqual(resolve(), {})
                params[0x016ba55d] = 3
                rows["27"] = rows.pop("28")
                self.assertEqual(resolve(), {})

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
