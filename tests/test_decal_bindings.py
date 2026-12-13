"""Synthetic Filediver raw levels for deterministic, offline binding tests."""

from copy import deepcopy
import json
import math
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import decal_bindings as decals


LEVEL = "0xdedcbaf001234567"
MATERIAL = "0x0011223344556677"
PREFAB = "0x1011223344556677"
PARENT = (1, 2, 0, 0, 0, 0, 1, 1, 1, 1)


def level_bytes(count=1, slot=0x130f2a92):
    # One non-decal, followed by one or more decals at the same transform.
    base = 0x100 + 96*(1 + count)
    end = base + 4 + 20*count
    data = bytearray(end)
    struct.pack_into("<II", data, 0, 0x014a1a7f, 1 + count)
    struct.pack_into("<II", data, 0xb4, base, end)
    struct.pack_into("<Q", data, 0xf0, int(LEVEL, 16))
    struct.pack_into("<I", data, base, count)
    for i in range(count):
        off = 0x100 + 96*(1 + i)
        struct.pack_into("<Q", data, off + 16, 0x1b798f4f99a0b8c8)
        half = math.sqrt(.5)
        struct.pack_into("<10f", data, off + 32, 3, 5, .5, 0, 0, half, half, 2, 3, 4)
        struct.pack_into("<IIIQ", data, base + 4 + 20*i, i + 1, 1, slot, int(MATERIAL, 16))
    return bytes(data)


def decal_prefab(key=PREFAB, embedded=False):
    data = bytearray(208)
    struct.pack_into("<IIQI", data, 0, 0x401b, int(embedded), int(key, 16), 56)
    struct.pack_into("<I", data, 44, 176)
    struct.pack_into("<II", data, 56, 1, 8)
    struct.pack_into("<Q", data, 72, int(decals.DECAL_HASH, 16))
    half = math.sqrt(.5)
    struct.pack_into("<10f", data, 96, 2, 3, .5, 0, 0, half, half, 2, 3, 4)
    struct.pack_into("<IIIIIIQ", data, 176, 1, 8, 0, 1, decals.SLOT, 0, int(MATERIAL, 16))
    return bytes(data)


def prefab_link(target=PREFAB):
    data = bytearray(136)
    struct.pack_into("<IIQ", data, 0, 0x401b, 1, int(LEVEL, 16))
    struct.pack_into("<I", data, 24, 56)
    struct.pack_into("<IIQQ10f", data, 56, 1, 8, 0, int(target, 16), 0, 0, 0, 0, 0, 0, 1, 1, 1, 1)
    return bytes(data)


def prefab_level(*embedded):
    data = bytearray(level_bytes(count=0))
    start, count = len(data), len(embedded)
    if not count:
        struct.pack_into("<II", data, 0x6c, 1, start)
        data += struct.pack("<QQ10f16x", 0, int(PREFAB, 16), *PARENT)
        return bytes(data)
    poses = start + 72*count
    table = poses + 4*count
    data.extend(bytes(84*count))
    struct.pack_into("<III", data, 0x6c, 0, start, count)
    for i, payload in enumerate(embedded):
        pos = start + 72*i
        struct.pack_into("<10f", data, pos + 8, *PARENT)
        struct.pack_into("<I", data, poses + 4*i, pos)
        struct.pack_into("<II", data, table + 8*i, len(data), len(payload))
        data.extend(payload)
    struct.pack_into("<III", data, 0x7c, poses, table, len(data))
    return bytes(data)


class DecalBindingsTests(unittest.TestCase):
    def setUp(self):
        # Two +90 degree rotations and nonuniform scale, placed on elevated terrain.
        self.stamps = dict(levels=[dict(world_index=4, hash=LEVEL,
                                       pose=[0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 20, 50, 0, 1])])
        self.box = dict(id=24, unit_id="0xff", hash=decals.DECAL_HASH, level=5,
                        pose=[-2, 0, 0, 0, 0, -3, 0, 0, 0, 0, 4, 0, 15, 53, 21.5, 1])
        self.scene = dict(build="25480438", units=[
            self.box, dict(self.box, id=25, level=0), dict(self.box, id=26, hash="0xabcd")])

    def bind(self, raw=None):
        return decals.bind_decals(self.scene, self.stamps, {LEVEL: raw if raw is not None else level_bytes()})

    def test_link_normalizes_authored_quaternion_and_preserves_scale(self):
        raw = bytearray(prefab_level())
        pos, = struct.unpack_from("<I", raw, 0x70)
        struct.pack_into("<7f", raw, pos+28, 0, 0, .5, .5, 2, -3, 4)
        (at, pose, key), = decals._roots(LEVEL, raw)
        self.assertEqual((at, key), (pos, PREFAB))
        self.assertEqual(pose.tolist(), [[0, 2, 0, 0], [3, 0, 0, 0], [0, 0, 4, 0], [1, 2, 0, 1]])
        struct.pack_into("<4f", raw, pos+28, 0, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "quaternion"):
            decals._roots(LEVEL, raw)

    def test_direct_match_preserves_live_pose_and_evidence(self):
        report = json.loads(json.dumps(self.bind(), allow_nan=False))
        self.assertEqual((report["total"], report["level_zero"], report["matched"]), (2, 1, 1))
        self.assertFalse(report["runtime_material_verified"])
        self.assertEqual(report["material_counts"], {MATERIAL: 1})
        self.assertEqual(report["unresolved_reasons"], {"no_captured_level": 1})
        self.assertEqual(len(report["level_sha256"][LEVEL]), 64)
        row = report["bindings"][0]
        self.assertEqual(row["pose"], self.box["pose"])
        self.assertEqual((row["id"], row["level"], row["level_unit_index"]), (24, 5, 1))
        self.assertEqual(row["z_adjustment_m"], 21)
        self.assertLess(row["basis_error"], 1e-6)
        self.assertEqual(row["xy_error_m"], 0)
        self.assertEqual(struct.unpack_from("<Q", level_bytes(), row["material_offset"])[0], int(MATERIAL, 16))

    def test_transform_and_slot_must_match(self):
        for index in (12, 13, 0, 1, 10):
            with self.subTest(index=index):
                self.box["pose"][index] += .01
                self.assertEqual(self.bind()["unresolved_reasons"]["no_transform_match"], 1)
                self.box["pose"][index] -= .01
        self.assertEqual(self.bind(level_bytes(slot=123))["unresolved_reasons"]["no_slot_override"], 1)

    def test_reject_ambiguous_mapping_in_both_directions(self):
        self.assertEqual(self.bind(level_bytes(count=2))["unresolved_reasons"]["ambiguous_transform"], 1)
        self.scene["units"].append(dict(self.box, id=34))
        result = self.bind()
        self.assertEqual(result["unresolved_reasons"]["ambiguous_transform"], 2)
        self.assertFalse(result["bindings"])

    def test_stacked_units_need_one_exact_namespaced_record_each(self):
        raw = bytearray(level_bytes(count=2))
        for index, key in [(1, 11), (2, 22)]:
            struct.pack_into("<Q", raw, 0x100 + 96*index, key)
        self.box["unit_id"] = f"0x{int(LEVEL, 16) ^ 22:016x}"
        other = dict(self.box, id=25, unit_id=f"0x{int(LEVEL, 16) ^ 11:016x}")
        self.scene["units"] = [self.box, other]
        rows = self.bind(bytes(raw))["bindings"]
        self.assertEqual([b["level_unit_index"] for b in rows], [2, 1])
        self.assertTrue(all(b["confidence"] == "level_unit_id_xy_and_basis_match" for b in rows))
        other["unit_id"] = self.box["unit_id"]
        self.assertEqual(self.bind(bytes(raw))["matched"], 0)

    def test_generated_embedded_prefab_uses_selected_record_even_when_stacked(self):
        raw = prefab_level(decal_prefab(LEVEL, True))
        base, = struct.unpack_from("<I", raw, struct.unpack_from("<I", raw, 0x80)[0])
        box = dict(self.box, level=0, prefab_hash=LEVEL, prefab_offset=base, stamp_index=4, source_index=0)
        self.scene.update(source="independent_generation", units=[box, dict(box, id=51)])
        report = self.bind(raw)
        self.assertEqual(report["material_counts"], {MATERIAL: 2})
        self.assertEqual(report["bindings"][0]["confidence"], "generated_prefab_index")
        box["source_index"] = 1
        with self.assertRaisesRegex(ValueError, "decal index"):
            self.bind(raw)

    def test_generated_external_prefab_uses_original_material_table(self):
        self.scene.update(source="independent_generation", units=[
            dict(self.box, level=0, stamp_index=4, source_index=0, prefab_hash=PREFAB, prefab_offset=0)])
        report = decals.bind_decals(self.scene, self.stamps, {LEVEL: prefab_level()},
                                    prefab_loader=lambda keys: {PREFAB: decal_prefab()})
        self.assertEqual(report["material_counts"], {MATERIAL: 1})
        self.assertEqual(len(report["prefab_sha256"][PREFAB]), 64)

    def test_grouped_record_index_differs_from_authored_material_index(self):
        # The decal is the first physical record but the second authored unit.
        data = bytearray(decal_prefab(LEVEL, True))
        data[64:64] = bytes(4)
        data[180:180] = bytes(112)
        struct.pack_into("<III", data, 56, 2, 12, 124)
        struct.pack_into("<I", data, 68 + 0x58, 1)
        struct.pack_into("<I", data, 44, 292)
        struct.pack_into("<I", data, 300, 1)
        raw = prefab_level(bytes(data))
        row, = self.bind(raw)["bindings"]
        self.assertEqual((row["prefab_unit_index"], row["material"]), (0, MATERIAL))
        self.assertEqual(row["material_offset"], row["prefab_offset"] + 316)
        box = dict(self.box, level=0, prefab_hash=LEVEL, prefab_offset=row["prefab_offset"],
                   stamp_index=4, source_index=0)
        self.scene.update(source="independent_generation", units=[box])
        generated, = self.bind(raw)["bindings"]
        self.assertEqual(generated["material"], MATERIAL)
        struct.pack_into("<I", data, 300, 0)
        self.assertEqual(self.bind(prefab_level(bytes(data)))["matched"], 0)
        struct.pack_into("<I", data, 68 + 0x58, 2)
        with self.assertRaisesRegex(ValueError, "authored prefab decal index"):
            self.bind(prefab_level(bytes(data)))

    def test_tilted_prefab_keeps_live_pose_and_requires_id_scale_and_xy(self):
        payload = bytearray(decal_prefab())
        struct.pack_into("<Q", payload, 64, 17)
        unit = self.scene["units"][1]
        self.scene["units"] = [unit]
        unit["pose"] = [-2, 0, 0, 0, 0, 0, -3, 0, 0, -4, 0, 0, 15, 53, 19, 1]

        def bind():
            return decals.bind_decals(self.scene, self.stamps, {LEVEL: prefab_level()},
                                       prefab_loader=lambda keys: {PREFAB: bytes(payload)})

        self.assertEqual(bind()["matched"], 0)
        unit["unit_id"] = f"0x{int(PREFAB, 16) ^ 17:016x}"
        row, = bind()["bindings"]
        self.assertEqual(row["confidence"], "unit_id_and_box_xy")
        self.assertEqual(row["pose"], unit["pose"])
        # The same tilt applied around the prefab pivot (18, 51) also
        # rotates the center's offset (-3, 2, .5) into (-3, -.5, 2).
        unit["pose"][13] = 50.5
        row, = bind()["bindings"]
        self.assertEqual(row["confidence"], "unit_id_and_prefab_pivot_xy")
        self.assertLess(row["alignment_xy_error_m"], 1e-5)
        for i, bad in [(13, 50.51), (0, 2), (0, -2.1), (1, .1), (0, 0)]:
            with self.subTest(index=i, bad=bad):
                old = unit["pose"][i]
                unit["pose"][i] = bad
                self.assertEqual(bind()["matched"], 0)
                unit["pose"][i] = old
        self.scene["units"].append(dict(unit, id=77))
        self.assertEqual(bind()["matched"], 0)

    def test_embedded_namespace_uses_link_id_and_parent_key(self):
        self.assertEqual(decals._embedded_namespace(0x3bb989b7d4ec4bba, 0xba00fd068cec5146),
                         0xd6e1129e4a1070e9)
        payload = bytearray(decal_prefab(LEVEL, True))
        struct.pack_into("<Q", payload, 64, 17)
        raw = bytearray(prefab_level(bytes(payload)))
        start, = struct.unpack_from("<I", raw, 0x70)
        struct.pack_into("<Q", raw, start, 101)
        namespace = decals._embedded_namespace(int(LEVEL, 16), 101)
        (_, _, prefab), = decals._roots(LEVEL, bytes(raw))
        self.assertEqual(prefab.namespace, namespace)
        self.assertEqual(prefab.records[0][3], 17 ^ namespace)
        unit = self.scene["units"][1]
        self.scene["units"] = [unit]
        unit["pose"] = [-2, 0, 0, 0, 0, 0, -3, 0, 0, -4, 0, 0, 15, 53, 19, 1]
        self.assertEqual(self.bind(bytes(raw))["matched"], 0)
        unit["unit_id"] = f"0x{17 ^ namespace:016x}"
        self.assertEqual(self.bind(bytes(raw))["matched"], 1)

    def test_reused_resource_is_scoped_to_each_world_index(self):
        self.stamps["levels"].append(dict(self.stamps["levels"][0], world_index=6))
        self.scene["units"].append(dict(self.box, id=34, level=7))
        result = self.bind()
        self.assertEqual([b["level"] for b in result["bindings"]], [5, 7])
        self.assertEqual(len(result["level_sha256"]), 1)

    def test_reject_mismatched_or_invalid_raw_payload(self):
        valid = level_bytes()
        for raw in (valid[:-1], valid[:0x90], bytes(len(valid))):
            with self.assertRaises(ValueError):
                self.bind(raw)
        for offset, fmt, value in ((0xf0, "<Q", 0), (4, "<I", 0xfffffff0), (-20, "<I", 2),
                                   (-16, "<I", 0xffff), (0x100 + 96 + 32, "<f", math.nan)):
            data = bytearray(valid)
            struct.pack_into(fmt, data, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.bind(data)

    def test_filediver_uses_raw_level_and_embedded_id(self):
        def extract(command, **kwargs):
            self.assertEqual(command[command.index("--level-format") + 1], "raw")
            self.assertEqual(command[command.index("-i") + 1], LEVEL)
            out = Path(command[command.index("-o") + 1])
            (out / "named.level.main").write_bytes(level_bytes())
            return subprocess.CompletedProcess(command, 0, stdout="")

        with TemporaryDirectory() as tmp, patch("decal_bindings.subprocess.run", side_effect=extract) as run:
            cfg = dict(game="game", filediver="filediver")
            result = decals.resolve_decals(self.scene, tmp, cfg)
            self.assertEqual(result["unresolved_reasons"]["missing_stamp"], 1)
            run.assert_not_called()
            (Path(tmp) / "stamps.json").write_text(json.dumps(self.stamps), encoding="utf8")
            result = decals.resolve_decals(self.scene, tmp, cfg)
            self.assertEqual(result["matched"], 1)
            run.assert_called_once()
            old = deepcopy(self.scene)
            old["build"] = "24826606"
            self.assertEqual(decals.resolve_decals(old, tmp, cfg)["unresolved_reasons"]["unsupported_build"], 1)
            run.assert_called_once()

    def test_inline_prefab_uses_level_offsets_and_preserves_live_pose(self):
        raw = prefab_level(decal_prefab(LEVEL, True))
        result = self.bind(raw)
        self.assertEqual(result["matched"], 1)
        row = result["bindings"][0]
        self.assertEqual((row["level"], row["stamp_level"]), (0, 5))
        self.assertEqual((row["prefab_hash"], row["prefab_unit_index"]), (LEVEL, 0))
        self.assertEqual(row["material_offset"], row["prefab_offset"] + 200)
        self.assertEqual(struct.unpack_from("<Q", raw, row["material_offset"])[0], int(MATERIAL, 16))
        self.assertEqual(row["pose"], self.box["pose"])
        self.assertEqual(row["z_adjustment_m"], 21)
        self.assertEqual(row["confidence"], "unique_prefab_xy_and_basis_match")
        self.scene["units"][1]["pose"] = self.box["pose"].copy()
        self.scene["units"][1]["pose"][1] = .002
        self.assertEqual(self.bind(raw)["matched"], 0)

    def test_resolve_zero_level_from_explicit_reference_only(self):
        self.scene["units"] = [self.scene["units"][1]]
        self.assertEqual(self.bind(prefab_level())["matched"], 0)

        def extract(command, **kwargs):
            kind = command[command.index("-T") + 1]
            self.assertEqual(command[command.index("--" + kind + "-format") + 1], "raw")
            self.assertEqual(command[command.index("-i") + 1], {"level": LEVEL, "prefab": PREFAB}[kind])
            out = Path(command[command.index("-o") + 1])
            data = prefab_level() if kind == "level" else decal_prefab()
            (out / f"named.{kind}.main").write_bytes(data)
            return subprocess.CompletedProcess(command, 0, stdout="")

        with TemporaryDirectory() as tmp, patch("decal_bindings.subprocess.run", side_effect=extract) as run:
            (Path(tmp) / "stamps.json").write_text(json.dumps(self.stamps), encoding="utf8")
            result = decals.resolve_decals(self.scene, tmp, dict(game="game", filediver="filediver"))
            self.assertEqual(run.call_count, 2)
            self.assertEqual(result["matched"], 1)
            self.assertEqual(len(result["prefab_sha256"][PREFAB]), 64)
            row = result["bindings"][0]
            self.assertEqual(row["prefab_hash"], PREFAB)
            self.assertEqual(row["material_offset"], 200)
            self.assertEqual(row["reference_paths"], [[len(level_bytes(count=0))]])

    def test_repeated_routes_must_resolve_to_the_exact_same_resource_and_slot(self):
        def bind(*inline):
            return decals.bind_decals(self.scene, self.stamps, {LEVEL: prefab_level(*inline)},
                                       prefab_loader=lambda keys: {k: decal_prefab(k) for k in keys})

        result = bind(prefab_link(), prefab_link())
        self.assertEqual(result["matched"], 1)
        row = result["bindings"][0]
        self.assertEqual(row["confidence"], "same_prefab_slot_xy_and_basis_match")
        self.assertEqual(len(row["reference_paths"]), 2)
        self.assertEqual(row["material"], MATERIAL)
        # Same material hash in two different prefabs is still ambiguous.
        self.assertEqual(bind(prefab_link(), prefab_link("0x1111111111111111"))["matched"], 0)
        self.scene["units"].append(dict(self.scene["units"][1], id=81))
        self.assertEqual(bind(prefab_link())["matched"], 0)
        self.scene["units"].pop()
        self.stamps["levels"].append(dict(self.stamps["levels"][0], world_index=8))
        self.assertEqual(bind(prefab_link())["matched"], 0)

    def test_invalid_prefab_tables_and_reference_headers_are_rejected(self):
        payload = decal_prefab(LEVEL, True)
        for offset, fmt, value in ((0, "<I", 0), (8, "<Q", 0), (56, "<I", 0xffffffff),
                                   (60, "<I", 0), (96, "<f", math.nan), (184, "<I", 1)):
            data = bytearray(payload)
            struct.pack_into(fmt, data, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.bind(prefab_level(data))
        with self.assertRaises(ValueError):
            self.bind(prefab_level(payload)[:-1])
