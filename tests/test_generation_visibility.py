import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np

from check_capture import compare_units
from export_scene import positions
from generation_config import DLRecord, dl_hash
from generation_sky import _DOMES
from generation_visibility import (Visibility, annotate_visibility, damage_visibility,
                                   destruction_settings, hidden_rows, initial_hidden, parse_geleta,
                                   partition)
from stingray_hash import id_string64


RESOURCE = "0x0000000000000123"
KEY = "SM_unit_" + RESOURCE[2:]
NAMES = ["0x01010101", "0x02020202", "0x03030303"]


def geleta():
    rows = [(2, 4), (5, 2), (9, 3), (2, 2)]
    return (struct.pack("<II", 7, len(rows))
            + b"".join(struct.pack("<HH64x", *row) for row in rows)
            + struct.pack("<I32xQII16x", 1, 0xabc, 0, 3)
            + struct.pack("<I32xQII8x", 1, 0xdef, 3, 1)
            + struct.pack("<IQ8x", 1, int(RESOURCE, 16)))


def entry(uid, index=2, **options):
    return dict(id=uid, hash=RESOURCE, meshes=3, source_index=index,
                pose=np.eye(4).ravel().tolist(), **options)


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.stamps = [dict(hash="0xabc", world_index=3)]
        data = bytearray(0x100)
        struct.pack_into("<I", data, 0x28, 2)
        struct.pack_into("<I", data, 0x50, 0x80)
        struct.pack_into("<I", data, 0x60, 0xc0)
        struct.pack_into("<9I", data, 0x80, 2, 0x42f29da2, 0xe76094db, 28, 1, 32, 1, 1, 2)
        struct.pack_into("<II", data, 0xc0, 3, 4)
        names = [int(n, 16) for n in NAMES]
        meshes = [SimpleNamespace(key=k, node=i, slots=(9,)) for i, k in enumerate(names)]
        self.resource = SimpleNamespace(main=data, key=RESOURCE, names=names, meshes=meshes)
        self.parts = NAMES + [NAMES[0]]
        doc = dict(scenes=[dict(nodes=[0])], nodes=[dict(extras=dict(hash=RESOURCE+".unit"))]
                   + [dict(mesh=i, name=n) for i, n in enumerate(NAMES)])
        self.model = SimpleNamespace(doc=doc, parts=lambda kind: [
            (n, dict(extras=dict(slot="0x00000009")), None) for n in self.parts])
        self.entries = [entry(11), entry(7), entry(26)]
        self.rules = Visibility({7}, {26})

    def test_source_index_namespaces_and_spawned_resource_lookup(self):
        units = [entry(1, level=4), entry(2, 5, level=4), entry(3, 9, level=4),
                 entry(4, 15, level=4), entry(5, level=0, prefab_hash="0xdef", prefab_offset=0),
                 entry(6, level=0), entry(7, sky_slot=2), entry(8, sky_slot=1, sky_active=True),
                 entry(9, 8, level=0, prefab_hash="0xabc", prefab_offset=320, prefab_namespace="0xdef"),
                 entry(10, 3, level=0, prefab_hash="0xabc", prefab_offset=320,
                       prefab_namespace="0xdef", prefab_authored_index=2)]
        rules = parse_geleta(geleta(), self.stamps, units)
        self.assertEqual(rules.destructibles, {2, 3, 5, 6, 10})
        self.assertEqual(rules.markers, {1, 7})
        for data in [geleta()[:-1], bytes(4), geleta()[:52]]:
            with self.assertRaises(ValueError):
                parse_geleta(data, self.stamps, units)

    def test_per_mesh_bit_order_and_bounds(self):
        r = self.resource
        r.meshes = [None]*35
        struct.pack_into("<III", r.main, 0xc0, 35, 0x80000080, 0x05)
        self.assertEqual(initial_hidden(r), {7, 31, 32, 34})
        struct.pack_into("<I", r.main, 0xc0, 36)
        with self.assertRaises(ValueError):
            initial_hidden(r)

    def test_trigger_areas_require_component_and_entity_registration(self):
        body = bytearray(0x300)
        for i in range(8):
            struct.pack_into("<QQ", body, 16*i, int(RESOURCE, 16)+i, i)
        key = dl_hash("TriggerAreaLogicComponentData")
        header = struct.pack("<I4s5I", key, b"LDLD", 1, key, len(body), 1, 0)
        units = [entry(1, 9, level=4), entry(2, 5, level=4), entry(3, 9, level=4)]
        units[-1]["hash"] = "0x0000000000000999"
        config = SimpleNamespace(records=lambda _: ())
        weather = dict(time_resolved=False, steps=[])
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"generated_entities.dl_bin"
            file.write_bytes(header + body)
            annotate_visibility(config, weather, units, file)
            self.assertTrue(units[0]["trigger_area"])
            self.assertTrue(units[1]["trigger_area"])
            self.assertNotIn("trigger_area", units[2])
            self.assertEqual(parse_geleta(geleta(), self.stamps, units).markers, {1})
            struct.pack_into("<Q", body, 8, 9)
            for data in (header + body, header + body[:-1]):
                file.write_bytes(data)
                with self.assertRaises(ValueError):
                    annotate_visibility(config, weather, units, file)

    def test_dome_weather_thresholds_and_unresolved_time(self):
        def row(key, low, high):
            data = bytearray(0x128)
            struct.pack_into("<Q", data, 0, key)
            struct.pack_into("<f", data, 0xec, low)
            struct.pack_into("<f", data, 0x124, high)
            return DLRecord(data, 0, 0, len(data))
        config = SimpleNamespace(records=lambda _: (row(1, .2, 0), row(2, .4, .1), row(3, .1, 0)))
        weather = dict(steps=[dict(index=0, day="0x1", night="0x3"),
                              dict(index=2, day="0x2", night="0x3")], time_resolved=False)
        def evaluate():
            units = [dict(entry(i+1), hash=hex(key)) for i, key in enumerate(_DOMES)]
            annotate_visibility(config, weather, units, None)
            return [u.get("sky_dome_active") for u in units], parse_geleta(geleta(), [], units).markers
        self.assertEqual(evaluate(), ([True, None], set()))
        weather["steps"][1]["day"] = "0x3"
        self.assertEqual(evaluate(), ([True, False], {2}))
        weather["steps"][1]["day"] = "0x2"
        weather.update(time_resolved=True, step_index=0, next_step_index=2, transition_amount=0.)
        self.assertEqual(evaluate(), ([True, False], {2}))
        weather["transition_amount"] = .75
        self.assertEqual(evaluate(), ([True, True], set()))
        weather["night_amount"] = .5
        self.assertEqual(evaluate(), ([True, True], set()))
        weather["night_amount"] = 1.
        self.assertEqual(evaluate(), ([True, False], {2}))

    def test_light_hides_only_gizmo_group(self):
        struct.pack_into("<I", self.resource.main, 0x84, id_string64("gizmo") >> 32)
        rules = Visibility(set(), set())
        self.assertEqual(hidden_rows(self.resource, self.entries[:1], rules), {2: [0]})
        self.resource.key = f"0x{id_string64('core/units/light_source'):016x}"
        self.assertEqual(hidden_rows(self.resource, self.entries[:1], rules), {1: [0], 2: [0]})

    def test_damage_settings_trailer_and_per_instance_swaps(self):
        def record(name, body):
            return struct.pack("<4s5I", b"LDLD", 1, dl_hash(name), len(body), 1, 0) + body

        body = bytearray(0xa8 + 4*0x60)
        struct.pack_into("<QI", body, 0, 0xa8, 1)
        struct.pack_into("<QI", body, 0x30, 0x108, 2)
        struct.pack_into("<QI", body, 0x60, 0x1c8, 1)
        for i, tag in enumerate((8, 7, 16, 6)):
            struct.pack_into("<I", body, 0xa8 + i*0x60 + 0x50, dl_hash("DestructionEffect") + tag)
        struct.pack_into("<II", body, 0x168, 0xebb58e75, 1)
        struct.pack_into("<I", body, 0x1c8+0x2c, 0x1234)
        trailer = struct.pack("<QIIQII", 16, 1, 0, int(RESOURCE, 16), 0, 0)
        data = (struct.pack("<I", 1) + record("DestructionSettings", body)
                + record("DestructionTemplates", bytes(16)) + record("DestructionHashMap", trailer))
        with TemporaryDirectory() as folder:
            path = Path(folder)/"generated_destruction_settings.dl_bin"
            path.write_bytes(data)
            settings = destruction_settings(folder)[int(RESOURCE, 16)]
            for bad in (data[:-24], data[:-8]+struct.pack("<II", 1, 0)):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    destruction_settings(folder)
        with self.assertRaises(ValueError):
            damage_visibility(settings, 0)
        ops = damage_visibility(settings, 1)
        self.assertEqual(ops, [(0xebb58e75, False), (0x42f29da2, True)])
        self.assertEqual(damage_visibility(settings, 2), [(0, False), (0xebb58e75, True)])
        self.assertEqual(damage_visibility(settings, 3), [(0x1234, True), (0xebb58e75, False)])
        struct.pack_into("<9I", self.resource.main, 0x80, 2, 0x42f29da2, 0xebb58e75, 28, 1, 32, 1, 1, 0)
        units = [entry(1), entry(2, damage_visibility=ops)]
        _, masks, _ = partition(self.model, self.resource, units, KEY, Visibility({1, 2}, set()))
        self.assertEqual(masks, dict(zip(NAMES, [[1], [0], [0, 1]])))

    def test_per_instance_masks_and_shared_lod(self):
        def masks():
            return partition(self.model, self.resource, self.entries, KEY, self.rules)[1]
        self.assertEqual(masks(), dict(zip(NAMES, [[2], [1, 2], [0, 1, 2]])))
        self.resource.meshes[1].slots = (15,)
        self.assertNotIn(NAMES[1], masks())
        self.resource.meshes[1].slots = (9,)
        struct.pack_into("<I", self.resource.main, 0x80 + 28, 99)
        with self.assertRaises(ValueError):
            masks()
        struct.pack_into("<I", self.resource.main, 0x28, 1)
        self.assertEqual(masks(), {n: [2] for n in NAMES})

    def test_audit_retains_groups_but_never_treats_predictions_as_capture(self):
        batches, masks, info = partition(self.model, self.resource, self.entries, KEY, self.rules)
        job = dict(generated_visibility={KEY: info}, assets=[])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for asset, members, poses in batches:
                path = root / (asset + ".transforms")
                positions(poses).tofile(path)
                parts = [n for n in self.parts if n in members]
                job["assets"].append(dict(key=asset, instances=str(path), parts=parts,
                                          masked_rows=list(masks[parts[0]])))
            scene = root / "scene.json"
            scene.write_text(json.dumps(dict(units=self.entries)))
            with self.assertRaises(ValueError):
                compare_units(root, root, job, [])
            scene.write_text(json.dumps(dict(source="independent_generation", units=self.entries)))
            issues = []
            result = compare_units(root, root, job, issues)
            self.assertFalse(issues)
            self.assertEqual(result["masked_placements"], 6)
            job["assets"][0]["masked_rows"] = []
            compare_units(root, root, job, issues)
            self.assertTrue(issues)
