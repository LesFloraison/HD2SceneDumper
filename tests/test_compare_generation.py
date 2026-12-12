import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from compare_generation import compare, RECORD


def item(asset, x, **fields):
    return dict(hash=hex(asset), pose=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 0, 1], **fields)


class CompareGenerationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b = Path(tmp.name) / "a", Path(tmp.name) / "b"
        self.scene = dict(build="25480438", terrain=True,
                          units=[item(1, 0, id=10, level=1), item(1, .0008, id=11, level=2),
                                 item(2, 50, id=12, level=0)])
        self.stamps = dict(level_count=2, captured=2, skipped=0,
                           levels=[item(3, 0, world_index=0), item(4, 1, world_index=1)])
        self.meta = dict(width=2, height=2, zone_width=2, zone_height=2, material_width=2, material_height=2,
                         height_scale_m=1000, height_offset_m=-500, extent_m=2048, row_zero="+Y",
                         radius_squared=1600, filter=3, density_tier=2, zone_palette=[1, 2], projectors=[],
                         levels_complete=True, scatter_count=4, procedural_count=3, static_tree_count=1,
                         scatter_complete=True, static_trees_complete=True, missing_species=0, invalid_instances=0,
                         species=[dict(id="0x99", count=3, saturated_cells=0)])
        self.scatter = np.zeros(4, RECORD)
        self.scatter["id"] = [0x99, 0x99, 0x99, 0x88]
        self.scatter["v"][:, 0] = [1, 1, 2, 3]
        self.scatter["v"][:, [3, 6, 8]] = 1
        self.write(self.a)

    def write(self, path):
        path.mkdir(exist_ok=True)
        for name, body in (("scene", self.scene), ("stamps", self.stamps), ("terrain", self.meta)):
            (path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
        for name, dtype in (("height.u16", "<u2"), ("material.u32", "<u4"), ("zone.u32", "<u4")):
            np.arange(4, dtype=dtype).tofile(path / name)
        self.scatter.tofile(path / "scatter.bin")

    def report(self):
        self.write(self.b)
        return compare(self.a, self.b)

    def test_order_ids_padding_and_level_zero(self):
        self.scene["units"].reverse()
        self.scene["units"][0]["pose"][12] += 10
        self.scene["units"][1].update(id=21, unit_id="0xff", level=1)
        self.scene["units"][2].update(id=22, level=2)
        self.stamps["levels"].reverse()
        for i, row in enumerate(self.stamps["levels"]):
            row["world_index"] = i
        self.scatter = self.scatter[[2, 1, 0, 3]]
        self.scatter["v"][:, [7, 11]] = np.nan  # Unused padding
        result = self.report()
        self.assertTrue(result["static_exact"])
        self.assertFalse(result["unassociated_units"]["within_tolerance"])
        self.assertFalse(result["same_directory"])
        self.assertTrue(compare(self.a, self.a)["same_directory"])
        json.dumps(result, allow_nan=False)

    def test_tolerance_requires_one_to_one_matching(self):
        # Pairing the two origins first would strand the second reference.
        self.scene["units"][1]["pose"][12] = -.0008
        self.stamps["levels"][0]["pose"][0] += .000009
        result = self.report()
        self.assertFalse(result["static_exact"])
        self.assertTrue(result["static_within_tolerance"])
        self.assertEqual(result["level_units"]["exact_matches"], 1)
        self.assertEqual(result["level_units"]["matches_within_tolerance"], 2)
        self.scene["units"][1]["pose"][13] = .0008  # Euclidean distance exceeds 1 mm
        self.stamps["levels"][0]["pose"][0] += .000009
        result = self.report()
        self.assertEqual(result["level_units"]["matches_within_tolerance"], 1)
        self.assertFalse(result["stamps"]["within_tolerance"])
        self.assertFalse(result["static_within_tolerance"])

    def test_resource_substitutions_and_duplicate_scatter(self):
        self.scene["units"][0]["hash"] = "0x12"
        self.stamps["levels"][0]["hash"] = "0x45"
        self.scatter[1] = self.scatter[2]
        self.scatter["v"][3, 10] += .001
        result = self.report()
        self.assertFalse(result["static_within_tolerance"])
        self.assertEqual(result["level_units"]["matches_within_tolerance"], 1)
        self.assertEqual(result["stamps"]["exact_matches"], 1)
        self.assertEqual(result["scatter"]["procedural"]["exact_matches"], 2)
        self.assertEqual(result["scatter"]["static_trees"]["exact_matches"], 0)

    def test_integer_raster_errors(self):
        self.write(self.b)
        np.array([65535, 1, 2, 3], "<u2").tofile(self.b / "height.u16")
        np.array([0, 1, 2, 2**31 + 3], "<u4").tofile(self.b / "zone.u32")
        result = compare(self.a, self.b)
        self.assertFalse(result["static_within_tolerance"])
        self.assertEqual(result["terrain"]["height"]["max_abs_m"], 1000.)
        self.assertEqual(result["terrain"]["height"]["mean_abs_m"], 250.)
        self.assertEqual(result["terrain"]["zone"]["different_samples"], 1)
        self.assertTrue(result["terrain"]["material"]["exact"])

    def test_time_of_day_is_separate_from_layout(self):
        self.assertEqual(self.report()["time_of_day"], {"reference": None, "generated": None})
        def snapshot(direction):
            return dict(components=dict(time_of_day_utility=[dict(values=dict(sun_light_direction=direction))]))
        with patch("compare_generation.resolve_environment",
                   side_effect=[snapshot([0, 0, -1]), snapshot([1, 0, 0])]):
            result = self.report()
        self.assertEqual(result["time_of_day"]["reference"]["elevation_degrees"], 90)
        self.assertEqual(result["time_of_day"]["generated"]["elevation_degrees"], 0)
        self.assertTrue(result["static_exact"])

    def test_missing_data_or_changed_interpretation_cannot_pass(self):
        self.meta["zone_palette"].reverse()
        self.assertFalse(self.report()["static_exact"])
        self.meta["zone_palette"].reverse()
        self.meta["scatter_complete"] = False
        self.assertFalse(self.report()["static_within_tolerance"])
        for name in ("scatter.bin", "height.u16"):
            self.write(self.b)
            (self.b / name).write_bytes(b"")
            with self.assertRaises(ValueError):
                compare(self.a, self.b)
        self.scene["units"][0]["pose"][1] = float("nan")
        with self.assertRaises(ValueError):
            self.report()
