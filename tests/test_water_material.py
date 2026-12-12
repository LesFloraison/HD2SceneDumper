import gzip
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import water_material as wm


PAIR = ["test_planet_generic_projector", "test_planet_specific_projector"]
SESSION = "deadbeef"


def packed_planets(entries):
    result = bytearray(struct.pack("<I", len(entries)))
    keys = bytearray()
    for loc, key, entity in entries:
        row = bytearray(0x290)
        struct.pack_into("<QI", row, 0, 0x270, loc)
        row[0x270:0x27c] = b"planet_test\0"
        struct.pack_into("<QQ", row, 0x20, *(int(wm._resource(wm._PROJECTORS+n), 16) for n in PAIR))
        struct.pack_into("<Q", row, 0x250, entity)
        result += struct.pack("<4s5I", b"LDLD", 1, wm._PLANET, len(row), 1, 0) + row
        keys += struct.pack("<Q", key << 32)
    return b"binary" + gzip.compress(result + keys)


def water_entity():
    def scalar(name, v, index=0):
        return dict(type="SettingType_F32", shader_name=name, shader_index=index, data=v)

    def tint(name, rgb):
        return dict(type="SettingType_Vector", shader_name=name, shader_index=0, data=rgb)

    data = {"0x8e63db56": dict(data=wm._COMPONENT + "\0"),
            "0xe2a48972": tint("water_deep_tint", [.01, .02, .03]),
            "0x9391d0f9": scalar("water_deep_tint", .6, 3),
            "0x160f7bf3": tint("water_shallow_tint", [.2, .3, .4]),
            "0x673a2278": scalar("water_shallow_tint", .5, 3),
            "0x45a8804a": scalar("water_murkyness", .1),
            "0x67a5f7c5": scalar("water_murkyness", .2, 1),
            "0xbc3f4e56": scalar("0x00000000", 1.),
            "0xc5317ddd": scalar("water_opacity", .5),
            "0x663e00dd": scalar("caustics_intensity", .4),
            "0x0f452338": scalar("ripple_res", 10),
            "0xbffd095a": scalar("ripple_speed", .5),
            "0x801b1cc6": scalar("ripple_displacement", .6),
            "0x5df9f437": scalar("water_enabled", 1)}
    component = dict(categories=["shading_environment", "water_surface"], data=data)
    return dict(infos=[dict(components=[component])])


class WaterMaterialTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fd = self.root / "filediver-test.bin"
        self.fd.write_bytes(packed_planets([(1, 2, 3), (4, 5, 6)]))
        self.log = self.root / "logs" / "sessions" / SESSION / "engine-logs" / "log.txt"
        self.log.parent.mkdir(parents=True)
        self.cfg = dict(game=self.root / "game", filediver=self.fd)
        self.terrain = self.root / "terrain.json"
        self.terrain.write_text(json.dumps(dict(projectors=PAIR)))
        self.doc = water_entity()
        self.fields = self.doc["infos"][0]["components"][0]["data"]

    def seed(self, loc, key, minimap=False):
        value = f"f3fb{'0'*8}{loc:08x}{'0'*6}{key:08x}{'0'*40}"
        prefix = "Setting up minimap generation using the " if minimap else "Setting up level generation with seed "
        with self.log.open("a") as file:
            file.write("17:00:00.000 [LevelGeneration] " + prefix + value + "\n")

    def resolve(self, wrong_name=False):
        def extract(game, fd, folder, kind, name):
            self.assertEqual(kind, "entity")
            target = "0x00000000000000ff" if wrong_name else name
            (folder / (target + ".entity.json")).write_text(json.dumps(self.doc))
        with patch.object(wm, "_run", extract):
            result = wm.resolve_water_material(dict(session=SESSION), self.root, self.cfg)
        json.dumps(result, allow_nan=False)
        return result

    def test_mission_key_and_live_projectors(self):
        self.seed(4, 5, minimap=True)
        self.seed(1, 2)
        result = self.resolve()
        self.assertEqual(result["entity"], "0x0000000000000003")
        self.assertEqual(result["water_deep_tint"], [.01, .02, .03, .6])
        self.assertEqual(result["water_shallow_tint"], [.2, .3, .4, .5])
        self.assertEqual(result["water_murkyness"], [.1, .2])
        self.assertEqual(result["ripple_speed"], .5)
        self.assertNotIn("water_enabled", result)
        self.assertEqual(self.resolve(wrong_name=True), {})

    def test_multiple_missions_cannot_mix_palettes(self):
        self.assertEqual(self.resolve(), {})
        self.seed(1, 2)
        self.seed(4, 5)
        self.assertEqual(self.resolve(), {})
        self.fd.write_bytes(packed_planets([(1, 2, 3), (4, 5, 3)]))
        self.assertEqual(self.resolve()["entity"], "0x0000000000000003")

    def test_unique_aliases_without_logs_and_missing_opacity(self):
        self.fd.write_bytes(packed_planets([(1, 2, 3), (4, 5, 3)]))
        del self.fields["0xc5317ddd"]
        result = self.resolve()
        self.assertEqual(result["selection"], "unique_projector_binding")
        self.assertNotIn("water_opacity", result)
        self.assertEqual(result["water_deep_tint"][3], .6)
        self.seed(1, 5)  # Loc and key belong to different rows.
        self.assertEqual(self.resolve(), {})

    def test_reject_ambiguous_projectors_and_bad_inputs(self):
        self.seed(1, 2)
        for projectors in [PAIR[:1], PAIR + ["other_planet_specific_projector"], [], [None]]:
            self.terrain.write_text(json.dumps(dict(projectors=projectors)))
            self.assertEqual(self.resolve(), {})
        self.fd.write_bytes(b"invalid")
        self.terrain.write_text(json.dumps(dict(projectors=PAIR)))
        self.assertEqual(self.resolve(), {})

    def test_shader_slot_must_match_including_index(self):
        self.seed(1, 2)
        field = self.fields["0x9391d0f9"]
        field["shader_index"] = 0
        self.assertEqual(self.resolve(), {})
        field["shader_index"] = 3
        self.fields["0xe2a48972"]["data"] = [float("inf"), 0., 0.]
        self.assertEqual(self.resolve(), {})
