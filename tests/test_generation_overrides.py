import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from compare_layout import _matches_origins
from generate_layout import level_origins
from generation_config import DLRecord, GenerationConfig
from generation_height import load_patches
from generation_material_check import layout_inputs
from generation_stamps import Stamp, ordered_stamps
from stingray_hash import id_string64


DATA = Path(__file__).resolve().parents[1] / "build" / "independent-config" / "data"
SETTINGS = Path(__file__).resolve().parents[1] / "settings.json"


def level_pairs(config):
    return [(entry.u64(8), entry.u64(16)) for group in config._override_groups.values()
            for entry in group.array(24, 24) if entry.u64(0) == id_string64("level")]


def mock_config():
    def key(name):
        return id_string64(name) >> 32

    cfg = GenerationConfig(".")
    planet = bytearray(0x378)
    struct.pack_into("<QQ6I", planet, 0x350, 0x360, 3, key("shared"), 0, key("base"), 0, key("city"), 3)
    cfg.planets = {99: DLRecord(planet, 0, 0, len(planet))}
    # Store the more specific group before the shared group in the table.
    # Resolution must follow the planet's references, independently of that order.
    table = bytearray(16+3*40+7*24)
    struct.pack_into("<QQ", table, 0, 16, 3)
    for index, (name, first, count) in enumerate((("base", 0, 2), ("shared", 2, 3), ("city", 5, 2))):
        struct.pack_into("<QI4xQQQ", table, 16+40*index, len(table), key(name), 9, 136+24*first, count)
        table.extend(name.encode()+b"\0")
    for index, (name, target) in enumerate((("unit", 2), ("prefab", 3), ("prefab", 4),
                                             ("speedtree", 5), ("level", 6), ("material", 7), ("texture", 8))):
        struct.pack_into("<QQQ", table, 136+index*24, id_string64(name), 1, target)
    cfg._tables["planet_override_settings"] = [DLRecord(table, 0, 0, len(table))]
    cfg.mode_settings = lambda fields: DLRecord(bytes(28)+bytes([fields["flag"], 2]), 0, 0, 30)
    cfg.selection = lambda fields: (DLRecord(bytes(32), 0, 0, 32), None, cfg.mode_settings(fields))
    return cfg


class ResourceOverrides(unittest.TestCase):
    def test_urban_stamp_order_through_overrides_and_density_projection(self):
        stamps = [Stamp(key, key, 4., 0., (0, 0, 1, 1)).record(2048) for key in (2, 3, 1, 4, 5)]
        row = dict(seed=9, location_stamps=stamps[:1], road_stamps=stamps[1:2], city_lots=stamps[2:3],
                   wall_stamps=stamps[3:4], terrain_stamps=stamps[4:], convoy=dict(retry=False),
                   route_owners=[0], final_cell_types=[7])
        layout = dict(effective_seed=9, attempts=[row])
        self.assertEqual(ordered_stamps(row), stamps)
        self.assertEqual(ordered_stamps(dict(location_stamps=stamps[:1])), stamps[:1])
        labels, patches = layout_inputs(layout, 9)
        self.assertEqual(labels, [7])
        self.assertEqual(patches, [dict(hash="0x"+s["stamp_id"], pose=s["pose"]) for s in stamps])
        loaded = level_origins(mock_config(), dict(planet_settings=99, flag=1), row)
        self.assertEqual([int(level["hash"], 16) for level in loaded["levels"]], [2, 3, 6, 4, 5])
        self.assertTrue(_matches_origins(layout, loaded))
        row.update(experimental_structured=True, stage="structured_layout", complete=False, terrain_stamps=[])
        loaded = level_origins(mock_config(), dict(planet_settings=99, flag=1), row)
        self.assertTrue(_matches_origins(layout, loaded))
        loaded["levels"][2].pop("source_hash")
        self.assertFalse(_matches_origins(layout, loaded))

    def test_planet_order_type_and_previous_destination(self):
        config = mock_config()
        result = config.resource_overrides(dict(planet_settings=99, flag=1))
        self.assertEqual(result["prefab"], {1: 3, 4: 3})
        self.assertEqual(result["unit"], {1: 2})
        self.assertEqual(result["speedtree"], {1: 5})
        self.assertEqual(result["level"], {1: 6})
        self.assertFalse(result["material"])

    def test_mode_flag_does_not_leak_across_sessions(self):
        config = mock_config()
        city = config.resource_overrides(dict(planet_settings=99, flag=3))
        factory = config.resource_overrides(dict(planet_settings=99, flag=5))
        self.assertEqual(city["material"], {1: 7})
        self.assertEqual(city["texture"], {1: 8})
        self.assertFalse(factory["material"])
        self.assertFalse(factory["texture"])
        struct.pack_into("<I", config.planet(99).data, 0x370, 42)
        with self.assertRaisesRegex(ValueError, "Unknown planet override group"):
            config.resource_overrides(dict(planet_settings=99, flag=3))

    def test_loaded_level_keeps_source_pose_and_id(self):
        config = mock_config()
        original = dict(stamp_id="0000000000000001", pose=list(range(16)))
        stable = dict(stamp_id="000000000000000a", pose=list(range(16)))
        row = dict(location_stamps=[stable], terrain_stamps=[original], convoy=dict(retry=False))
        levels = level_origins(config, dict(planet_settings=99, flag=1), row)["levels"]
        self.assertNotIn("source_hash", levels[0])
        self.assertEqual(levels[1]["hash"], "0x0000000000000006")
        self.assertEqual(levels[1]["source_hash"], "0x0000000000000001")
        self.assertEqual(levels[1]["pose"], original["pose"])
        self.assertEqual(original["stamp_id"], "0000000000000001")

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_zone_templates_use_authored_ids_and_footprints(self):
        cfg = GenerationConfig(DATA)
        pairs = level_pairs(cfg)
        self.assertEqual((len(pairs), len(set(pairs))), (129, 95))
        sources = {a for a, b in pairs}
        targets = {b for a, b in pairs}
        references = [t.u64(8) for z in cfg.records("zone_data") for group in z.array(16, 112)
                      for t in group.array(0, 104)]
        self.assertEqual(len(sources), 81)
        self.assertTrue(sources.issubset(references))
        self.assertTrue(targets.isdisjoint(references))
        different_modes = set()
        for a, b in pairs:
            before, after = cfg.stamps[a], cfg.stamps[b]
            for offset, stride in ((0, 20), (16, 28), (32, 12), (48, 32)):
                def parts(stamp):
                    return [item.data[item.offset:item.offset+stride] for item in stamp.array(offset, stride)]
                self.assertEqual(parts(before), parts(after))
            if before.u8(0x60) != after.u8(0x60):
                different_modes.add((a, b))
        self.assertEqual(len(different_modes), 3)

    @unittest.skipUnless(DATA.is_dir() and SETTINGS.is_file(), "Local static resources unavailable")
    def test_julheim_city_snow_and_unresolved_ice(self):
        from export_scene import ground
        from generation_projectors import projectors
        from generation_seed import derive_fields

        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        if not ((Path(settings.get("game", "")) / "data").is_dir()
                and Path(settings.get("filediver", "")).is_file()
                and (DATA.parent / "mission_rules.json").is_file()):
            self.skipTest("Requires local game resources, Filediver and mission rules")
        config = GenerationConfig(DATA)
        recipe = json.loads((SETTINGS.parent / "examples/seeds/20261213_015401_222.json").read_bytes())
        recipe.pop("operation_settings_id")
        fields = derive_fields(dict(recipe, mission_id=0x5100f5ba), config=config)
        overrides = {name: {f"0x{k:016x}": f"0x{v:016x}" for k, v in rows.items()}
                     for name, rows in config.resource_overrides(fields).items()
                     if name in ("material", "texture")}
        terrain = dict(width=4, height=2, material_width=4, material_height=2, zone_width=4, zone_height=2,
                       scatter_count=0, biome="arctic", projectors=projectors(config, fields),
                       asset_grading_entity=f"0x{config.planet(fields['planet_settings']).u64(0xb0):016x}",
                       resource_overrides=overrides)

        def project(slots):
            with TemporaryDirectory() as temp:
                source = Path(temp)
                (source / "terrain.json").write_text(json.dumps(terrain), encoding="utf-8")
                (source / "height.u16").write_bytes(bytes(16))
                (source / "zone.u32").write_bytes(bytes(32))
                (source / "scatter.bin").touch()
                (source / "material.u32").write_bytes(struct.pack("<8I", *(s << 26 for s in slots*2)))
                report = dict(build=25480438)
                ground(dict(build=25480438), source, source, settings, report)
                return report

        direct = project([16, 28, 16, 28])
        self.assertEqual(direct["terrain_blend"]["snow_layers"], [16, 28])
        self.assertEqual(direct["terrain_blend"]["source_displacement_textures"], 1)
        snow = direct["terrain_materials"]["28"]
        self.assertEqual(snow["material"], "0xc67989b95145d9ce")
        self.assertEqual(snow["original_material"], "0x9a5cb3ffb2771740")
        for field in ("albedo", "nar", "snow"):
            self.assertEqual(snow[field], direct["terrain_materials"]["16"][field])
        with self.assertLogs("terrain_shading", level="WARNING"):
            mixed = project([10, 11, 23, 28])
        self.assertEqual(mixed["unverified_layers"], [10, 11])
        self.assertEqual(mixed["unresolved_layers"], [23])
        self.assertFalse(mixed["terrain_blend"]["enabled"])

    @unittest.skipUnless(DATA.is_dir() and SETTINGS.is_file(), "Local static resources unavailable")
    def test_level_replacement_changes_terrain_payload(self):
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        if not ((Path(settings.get("game", "")) / "data").is_dir()
                and Path(settings.get("filediver", "")).is_file()):
            self.skipTest("Requires local game resources and Filediver")
        pairs = set(level_pairs(GenerationConfig(DATA)))
        keys = sorted({key for pair in pairs for key in pair})
        stamps = [dict(hash=f"0x{key:016x}", pose=np.eye(4).ravel().tolist()) for key in keys]
        patches = load_patches(stamps, settings)
        self.assertEqual((len(keys), len(patches)), (176, 176))
        terrain = dict(zip(keys, (patch.terrain for patch in patches), strict=True))
        self.assertEqual(sum(terrain[a].resource != terrain[b].resource for a, b in pairs), 95)
        self.assertEqual(sum(not np.array_equal(terrain[a].height, terrain[b].height) for a, b in pairs), 69)
        self.assertEqual(sum(not np.array_equal(terrain[a].material, terrain[b].material) for a, b in pairs), 76)
