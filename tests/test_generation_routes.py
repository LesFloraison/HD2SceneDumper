import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from generation_routes import predict_routes, verify_route_trace, verify_routes


def sample():
    return dict(seed=0, map_type=0, progress=6, finalized=False, world=16, spacing=6,
                fraction=.75, mission_fraction=.5, margin=2, inner_fraction=.75,
                bounds=[1, 15, 7], end_state=402646577402899785,
                sites=[[2.15301132, 7.09917927], [8.46231651, 5.22541571], [6.11592150, 12.4272175]])


class TestGenerationRoutes(unittest.TestCase):
    def test_durgen_native_route_sites(self):
        # Digests of all sampled op 7 XY pairs as little-endian float32,
        # sorted by their packed bytes since the Voronoi pass reorders them.
        for seed, count, state, digest in (
            (0x2392a894, 433, 0xbb37557e2a70fc34,
             "ff931e795747adf8367508ccbf7a3e581b88261c52878dea0271847c6cd3597b"),
            (0x5ef27d97, 423, 0x50d8f829ba788fa5,
             "c44fd0c8309fd7ea85fa8ffcb4e1d161119d79d8987783fd70d46b12356fc306"),
            (0xa587eaa0, 411, 0xeb587e64286b7ffb,
             "6682f75024f1b8e6f747f52a423b134629a44fa294223242da4240462a5f9267"),
        ):
            result = predict_routes(seed, mission_fraction=.38, margin=174)
            self.assertEqual(result["end_state"], state)
            self.assertEqual(len(result["sites"]), count)
            packed = sorted(struct.pack("<ff", *point) for point in result["sites"])
            self.assertEqual(hashlib.sha256(b"".join(packed)).hexdigest(), digest)

    def test_route_multiset_and_random_state_must_both_match(self):
        self.assertTrue(verify_routes(sample())["verified"])
        for field, value in (("seed", 1), ("end_state", 0), ("sites", []),
                             ("inner_fraction", .8), ("margin", 4)):
            data = sample()
            data[field] = value
            self.assertFalse(verify_routes(data)["verified"])
        data = sample()
        data["sites"][0][0] += 1e-6
        report = verify_routes(data)
        self.assertFalse(report["verified"])
        self.assertEqual(report["matching_sites"], 2)

    def test_city_grid_is_clipped_before_random_thinning(self):
        from generation_grid import predict_grid
        from generation_passes import pass_seed
        settings = dict(world=128, spacing=16, fraction=.75, map_type=1, margin=2)
        bounds, sites = predict_grid(128, 16, .75)
        full = predict_routes(11, mission_fraction=.75, **settings)
        self.assertEqual(full["sites"], sites)
        self.assertEqual(full["bounds"], bounds)
        self.assertEqual(full["draws"], 0)
        self.assertEqual(full["end_state"], pass_seed(11, "generate_routes"))
        thin = predict_routes(11, mission_fraction=.4, **settings)
        self.assertLess(set(thin["sites"]), set(sites))
        self.assertGreater(thin["draws"], 0)

    def test_unknown_map_or_unavailable_data(self):
        for field, value in (("map_type", 4), ("finalized", True), ("spacing", 0),
                             ("seed", True), ("margin", -1), ("mission_fraction", float("nan"))):
            data = sample()
            data[field] = value
            with self.assertRaises(ValueError):
                verify_routes(data)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "route_trace.jsonl"
            self.assertFalse(verify_route_trace(path)["verified"])
            path.write_text("null\n", encoding="utf-8")
            self.assertFalse(verify_route_trace(path)["verified"])
