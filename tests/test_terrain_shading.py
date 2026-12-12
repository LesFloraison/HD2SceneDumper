import struct
import unittest

import terrain_materials as tm
from terrain_shading import apply_shading


def _material():
    data = bytearray(136)
    struct.pack_into("<Q", data, 24, 0xfb8c5ec0882a9c43)
    struct.pack_into("<I", data, 64, 2)
    data.extend(struct.pack("<2I2Q", 0xdc88db85, 0x09bdff27, 1, 0xdcff5379542c0f24))
    keys = [0x51764e98, 0x8499a8cd, 0x160acf12, 0xe954a6e2, 0x7ed050fb]
    struct.pack_into("<I", data, 104, len(keys))
    for i, key in enumerate(keys):
        data.extend(struct.pack("<5I", 0, 1, key, 4 * i, 4))
    data.extend(struct.pack("<5f", 1, 3, 1, 22, 0.8))
    return data


class TerrainShadingTest(unittest.TestCase):
    def test_shader_constants_after_material_index(self):
        data = _material()
        result = tm._material(data)
        self.assertEqual(result["material_index"], 1)
        shading = result["shading"]
        self.assertEqual(shading["base_material"], "0xfb8c5ec0882a9c43")
        self.assertEqual(shading["displacement"], "0xdcff5379542c0f24")
        self.assertEqual(shading["grading_group_id"], 3)
        self.assertEqual(shading["grading_group_id_secondary_color"], 1)
        self.assertEqual(shading["grading_group_id_masked_details"], 22)
        self.assertAlmostEqual(shading["subsurface_int"], .8)
        with self.assertRaises(ValueError):
            tm._material(data[:-1])
        struct.pack_into("<f", data, len(data) - 4, float("nan"))
        with self.assertRaises(ValueError):
            tm._material(data)

    def test_confirmed_program_and_unchanged_albedo(self):
        layer = dict(slot=1, tiling=.25, albedo="prepared.png", nar="prepared-nar.png")
        item = dict(tm._material(_material()), tiling=.25, verified=True, minimap=False)
        report = dict(build=25480438, terrain_materials={"1": dict(item)})
        for _ in range(2):
            apply_shading(layer, item, {}, None, report)
            self.assertEqual(item["projector_tiling"], .25)
            for obj in (layer, item, report["terrain_materials"]["1"]):
                self.assertEqual(obj["tiling"] * 2048, 384)
                self.assertTrue(obj["flip_v"] and obj["nar_roughness"] and obj["tiling_verified"])
        self.assertEqual(layer["albedo"], "prepared.png")
        self.assertEqual(layer["nar"], "prepared-nar.png")
        self.assertFalse(report["terrain_shading"]["asset_color_grading_applied"])
        self.assertFalse(report["terrain_shading"]["warnings"])

    def test_unverified_shader_keeps_supplied_settings(self):
        for build, overrides in [
            ("24826606", {}),
            ("25480438", {"shading": {"base_material": "0xdeadbeef"}}),
            ("25480438", {"shading": None}),
            ("25480438", {"verified": False}),
            ("25480438", {"minimap": True}),
        ]:
            with self.subTest(build=build, overrides=overrides):
                item = dict(tm._material(_material()), tiling=.25, verified=True)
                item.update(overrides)
                report = dict(build=build)
                layer = dict(slot=1, tiling=.25)
                with self.assertLogs("terrain_shading", "WARNING"):
                    apply_shading(layer, item, {}, None, report)
                self.assertEqual(layer, dict(slot=1, tiling=.25))
                self.assertFalse(item["tiling_verified"])
                self.assertIn("1", report["terrain_shading"]["warnings"])
