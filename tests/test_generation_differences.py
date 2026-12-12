import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from check_capture import RECORD
from generation_differences import analyze, _scatter_diff


def pose(x):
    return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 0, 1]


class GenerationDifferencesTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def capture(self, name, x=0, slot=7):
        folder = self.root/name
        folder.mkdir()
        scene = dict(build="25480438", terrain=True, camera=pose(1),
                     units=[dict(hash="0x12", meshes=3, level=1, pose=pose(x))])
        stamps = dict(level_count=1, captured=1, skipped=0,
                      levels=[dict(hash="0x34", world_index=0, pose=pose(0))])
        terrain = dict(width=3, height=2, material_width=3, material_height=2, zone_width=3, zone_height=2,
                       row_zero="+Y", extent_m=4, levels_complete=True, scatter_complete=True,
                       static_trees_complete=True, missing_species=0, invalid_instances=0, species=[],
                       procedural_count=0, static_tree_count=0, scatter_count=0)
        for file, data in (("scene", scene), ("stamps", stamps), ("terrain", terrain)):
            (folder/(file+".json")).write_text(json.dumps(data), encoding="utf-8")
        (folder/"height.u16").write_bytes(bytes(12))
        (folder/"zone.u32").write_bytes(bytes(24))
        (folder/"scatter.bin").write_bytes(b"")
        np.array([slot << 26, 0, 0, 0, 0, slot << 26], "<u4").tofile(folder/"material.u32")
        return folder

    def test_world_endpoints_camera_distances_and_control(self):
        a, b, c = self.capture("history"), self.capture("first", .5, 1), self.capture("second", .5001, 1)
        result = analyze(a, b, c)
        json.dumps(result, allow_nan=False)
        change = result["comparisons"]["history_to_generated"]
        material = change["terrain"]["material.u32"]
        self.assertEqual(material["bounds_xy_m"], [[-2, -2], [2, 2]])
        self.assertAlmostEqual(material["max_camera_xy_m"], 13**.5)
        self.assertEqual(material["examples"][0]["xy_m"], [-2, 2])
        self.assertEqual(material["positive_weight_samples_by_slot"]["7"]["before"], 2)
        self.assertEqual(material["positive_weight_samples_by_slot"]["7"]["after"], 0)
        resource, = change["level_units"]["by_resource"]
        self.assertEqual(resource["meshes"], 3)
        self.assertEqual(resource["max_mutual_nearest_xyz_m"], .5)
        self.assertEqual(resource["missing"]["outside_tolerance"], 1)
        repeat = result["comparisons"]["generated_to_control"]
        self.assertEqual(repeat["terrain"]["material.u32"]["count"], 0)
        self.assertEqual(repeat["level_units"]["missing_nonexact"], 1)
        self.assertEqual(repeat["level_units"]["missing_outside_tolerance"], 0)

    def test_scatter_preserves_multiplicity_and_ignores_padding(self):
        a = np.zeros(3, RECORD)
        a["id"] = [1, 1, 2]
        a["v"][:, 3] = 1
        a["v"][2, :2] = [3, -4]
        b = a[[2, 0, 2]]
        b["v"][:, 7] = np.nan
        diff = _scatter_diff(a, b, [0, 0])
        self.assertEqual(diff["missing"]["count"], 1)
        self.assertEqual(diff["extra"]["count"], 1)
        self.assertEqual(diff["extra"]["bounds_xy_m"], [[3, -4], [3, -4]])
        self.assertEqual(diff["extra"]["examples"][0]["camera_xy_m"], 5)
        self.assertEqual(_scatter_diff(a, b[:2], [0, 0])["extra"]["count"], 0)

    def test_incompatible_grids_rejected(self):
        a, b = self.capture("history"), self.capture("first")
        path = b/"terrain.json"
        terrain = json.loads(path.read_text(encoding="utf-8"))
        terrain["row_zero"] = "-Y"
        path.write_text(json.dumps(terrain), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "aligned"):
            analyze(a, b)
