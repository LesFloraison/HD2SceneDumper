import json
from pathlib import Path
import tempfile
import unittest

from generation_grid import predict_grid, verify_grid, verify_grid_trace


def sample():
    return dict(seed=123, progress=6, finalized=False, world=16, spacing=4,
                fraction=0.5, bounds=[3, 13, 5], sites=[[6, 6], [6, 10], [10, 6], [10, 10]])


class TestGenerationGrid(unittest.TestCase):
    def test_normal_map(self):
        bounds, sites = predict_grid()
        self.assertEqual(bounds, (343, 1705, 681))
        self.assertEqual(len(sites), 5680)
        # Independent set construction from all 128x128 world cells.
        axis = range(8, 2048, 16)
        self.assertEqual(set(sites), {(x, y) for x in axis for y in axis
                                      if (x-1024)**2 + (y-1024)**2 <= 681**2})

    def test_odd_count_tail_swap_and_world_clamp(self):
        self.assertEqual(predict_grid(16, 4, .5)[1], [(6, 6), (10, 6), (10, 10), (6, 10)])
        self.assertEqual(predict_grid(16, 4, 1)[0], (0, 16, 9))

    def test_strict_multiset(self):
        data = sample()
        self.assertTrue(verify_grid(data)["verified"])
        data["sites"][0] = [10, 10]
        result = verify_grid(data)
        self.assertFalse(result["verified"])
        self.assertEqual(result["matching_sites"], 3)
        data = sample()
        data["bounds"][0] += 1
        self.assertFalse(verify_grid(data)["verified"])

    def test_all_samples_must_match(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "grid_trace.jsonl"
            path.write_text("", encoding="utf-8")
            self.assertFalse(verify_grid_trace(path)["verified"])
            path.write_text(json.dumps(sample()) + "\n", encoding="utf-8")
            self.assertTrue(verify_grid_trace(path)["verified"])
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(dict(sample(), seed=321, finalized=True, sites=[])) + "\n")
            self.assertFalse(verify_grid_trace(path)["verified"])
            path.write_text("{}", encoding="utf-8")
            self.assertIn("issue", verify_grid_trace(path))

    def test_malformed(self):
        for field, value in (("spacing", 0), ("world", float("nan")), ("fraction", -1),
                             ("spacing", 1e-12), ("sites", [[6]]), ("bounds", 5)):
            data = sample()
            data[field] = value
            with self.assertRaises(ValueError):
                verify_grid(data)
