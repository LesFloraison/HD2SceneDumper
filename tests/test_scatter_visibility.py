import json
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from scatter_visibility import _profile, bind_scatter_visibility
from stingray_hash import id_string64


def header(distances=(8, 18, 25, 30, 60), *, flags=1, cell=16, scatter=1):
    data = bytearray(120)
    struct.pack_into("<I6f4xIII", data, 0, flags, *distances, cell, scatter, 1, 120)
    return bytes(data)


class ScatterVisibilityTest(unittest.TestCase):
    def test_invalid_and_static_headers(self):
        self.assertIsNone(_profile(header((16, 83, 125, 166, 512), flags=131, cell=-1, scatter=0)))
        for data in (header()[:28], header(scatter=0), header(cell=-1), header(flags=131),
                     header((0, 10, 20, 20, 40)), header((1, 10, 5, 25, 50)),
                     header((0, 10, 20, 25, 52)), header((8, 18, 25, float("inf"), float("inf"))),
                     header((8, 18, float("nan"), 30, 60))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                _profile(data)

    @patch("scatter_visibility._run")
    def test_batched_real_paths_hashes_and_static_exclusion(self, run):
        name = "content/env_shared_forest/assets/speedtrees/grasslands/scatter_grassland_red_grass_01"
        resource = f"{id_string64(name):016x}"
        grass = dict(key="SM_speedtree_" + resource, instances="all.transforms")
        stones = dict(key="SM_speedtree_d074fb24993acce0")
        static = dict(key="SM_speedtree_009d288bcc13e386")
        unit = dict(key="SM_unit_" + resource)
        job = dict(assets=[grass, stones, static, unit])

        def extract(game, tool, folder, kind, pattern, *args):
            self.assertEqual(kind, "speedtree")
            self.assertIn("0x" + resource, pattern)
            path = folder / (name + ".speedtree.main")
            path.parent.mkdir(parents=True)
            path.write_bytes(header())
            (folder / "0xd074fb24993acce0.speedtree.main").write_bytes(header((15, 40, 50, 64, 128), flags=3))
            (folder / "0x009d288bcc13e386.speedtree.main").write_bytes(header(cell=-1, scatter=0))

        run.side_effect = extract
        report = {}
        bind_scatter_visibility(job, dict(game=Path("game"), filediver=Path("tool")), report)
        run.assert_called_once()
        self.assertEqual(grass["scatter_cull"], dict(start_cm=2500, end_cm=3000))
        self.assertEqual(stones["scatter_cull"], dict(start_cm=5000, end_cm=6400))
        self.assertEqual(grass["instances"], "all.transforms")
        self.assertNotIn("scatter_cull", static)
        self.assertNotIn("scatter_cull", unit)
        stats = report["scatter_visibility"]
        self.assertEqual((stats["bound_resources"], stats["static_resources"]), (2, 1))
        self.assertEqual(stats["profiles"]["0x" + resource]["distances_m"], [8, 18, 25, 30, 60])
        self.assertEqual(stats["missing"], [])
        self.assertTrue(stats["approximate"])
        self.assertFalse(stats["far_scatter_baked"])
        json.dumps((job, report), allow_nan=False)

    @patch("scatter_visibility._headers")
    def test_partial_extraction_and_default_distance(self, read):
        resources = [f"0x{i:016x}" for i in (1, 2, 3)]
        items = [dict(key="SM_speedtree_" + key[2:]) for key in resources]
        read.return_value = [(resources[0], b""), (resources[1], header((0, 10, 20, 25, 50)))]
        report = {}
        bind_scatter_visibility(dict(assets=items), {}, report)
        self.assertNotIn("scatter_cull", items[0])
        self.assertEqual(items[1]["scatter_cull"], dict(start_cm=2000, end_cm=2500))
        self.assertNotIn("scatter_cull", items[2])
        stats = report["scatter_visibility"]
        self.assertIn(resources[0], stats["invalid"])
        self.assertEqual(stats["missing"], resources[2:])
        self.assertEqual(stats["distance_multiplier"], 1.)
        self.assertEqual(stats["multiplier_source"], "engine_default")

    @patch("scatter_visibility._headers")
    def test_no_speedtrees_and_missing_filediver(self, read):
        report = {}
        bind_scatter_visibility(dict(assets=[dict(key="SM_unit_0000000000000001")]), {}, report)
        read.assert_not_called()
        self.assertEqual(report, {})
        read.side_effect = FileNotFoundError("Filediver")
        item = dict(key="SM_speedtree_0000000000000001")
        with self.assertLogs(level="WARNING"):
            bind_scatter_visibility(dict(assets=[item]), {}, report)
        self.assertNotIn("scatter_cull", item)
        self.assertEqual(report["scatter_visibility"]["missing"], ["0x0000000000000001"])


if __name__ == "__main__":
    unittest.main()
