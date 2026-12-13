from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from compare_layout import _compare, _predicted_stamp, _stamp, compare_levels
from generate_layout import attempts
from generation_config import DLRecord, GenerationConfig
from generation_convoy import _intersections
from generation_locations import Location, Random, level_markers, rotation
from generation_math import HALF_PI
from generation_seed import decode_seed, load_seed
from generation_spread import clamp, ordered
from generation_stamps import unconnected_stamps
from generation_voronoi import Diagram, Edge
from generation_voronoi_regions import route_path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "build/independent-config"


class SelectionTests(unittest.TestCase):
    def test_level_comparison(self):
        pose = np.eye(4).ravel().tolist()
        record = dict(world_index=1, hash="0xabcd", pose=pose)
        levels = dict(level_count=1, levels=[record])
        def check(**kwargs):
            return compare_levels(levels, dict(level_count=1, levels=[dict(record, **kwargs)]))["verified"]
        self.assertTrue(check(pose=[1., -0., *pose[2:]]))
        self.assertFalse(check(world_index=0))
        self.assertFalse(check(hash="0x4321"))
        self.assertFalse(check(pose=[1.0000001, *pose[1:]]))
        with self.assertRaises(ValueError):
            check(pose=pose[:12])
        with self.assertRaises(ValueError):
            compare_levels(levels, dict(level_count=2, levels=[record]))

    def test_marker_layer_ranges(self):
        data = bytearray(0x200)
        struct.pack_into("<2I", data, 0, 0x014a1a7f, 2)
        struct.pack_into("<I", data, 0x84, 0x1d0)
        struct.pack_into("<Q", data, 0xf0, 123)
        struct.pack_into("<Q", data, 0x170, 456)
        struct.pack_into("<7I", data, 0x1d0, 2, 99, 0, 1, 100, 1, 2)
        self.assertEqual(list(level_markers(data, 123, {456: 33})), [(33, 100)])
        for wrong, short in ((124, data), (123, data[:0x1dc]), (123, data[:4])):
            with self.assertRaises(ValueError):
                list(level_markers(short, wrong, {456: 33}))
        struct.pack_into("<I", data, 0x1d0, 1)
        with self.assertRaisesRegex(ValueError, "owning layer"):
            list(level_markers(data, 123, {456: 33}))

    def test_cardinal_consumes_increment_and_fixed_consumes_nothing(self):
        rng = Random(1, "spread_locations_1")
        rng.state = (1 << 64)-1
        stamp = DLRecord(bytes(96) + bytes([2]), 0, 0, 97)
        self.assertEqual(rotation(stamp, rng), 0.)
        self.assertEqual(rotation(stamp, rng), -HALF_PI)
        self.assertEqual(rng.state, 1)
        self.assertEqual(rotation(DLRecord(bytes(96)+bytes([5]), 0, 0, 97), rng), HALF_PI)
        self.assertEqual(rng.state, 1)

    def test_weight_boundaries_and_equal_partition(self):
        rng = Random(17, "place_the_objective_missions")
        rng.fraction = lambda: .5
        self.assertEqual(rng.weighted([3, 2, 1], float), 3)
        with self.assertRaises(ValueError):
            rng.weighted([], float)
        # The first partition reverses all four, then each half is reversed.
        self.assertEqual(ordered([1, 2, 3, 4], key=lambda _: 0), [3, 4, 1, 2])

    def test_interior_and_exterior_clamp(self):
        settings = SimpleNamespace(f32=lambda _: 0.)
        shape = SimpleNamespace(extent=10., margin=np.finfo(np.float32).max)
        self.assertEqual(clamp(settings, shape, (220., 100.), 100., 80.), (170., 100.))
        shape.margin = 20.
        self.assertEqual(clamp(settings, shape, (110., 100.), 100., 80.), (210., 100.))

    def test_orientation_and_stamp_validation(self):
        data = struct.pack("<QI4x16x3f8x", 32, 1, 0., 0., 10.)
        config = SimpleNamespace(stamps={6: DLRecord(data, 0, 0, len(data))})
        locations = [Location(0, 0, 0, 3., 4., 7, 1, flags, resource, float(HALF_PI))
                     for flags, resource in ((1, 6), (2, 6), (8, 0))]
        stamps = unconnected_stamps(config, locations)
        self.assertEqual([s.yaw for s in stamps], [0., HALF_PI])
        reference = ["0000000000000006", 3., 4., 0., -7., -6., 13., 14., 0.]
        pred = [stamps[0].record(2048)]
        self.assertTrue(_compare(pred, [reference], _predicted_stamp, _stamp)["verified"])
        reference[-1] = 1.e-12
        self.assertFalse(_compare(pred, [reference], _predicted_stamp, _stamp)["verified"])
        self.assertFalse(_compare(pred, [], _predicted_stamp, _stamp)["verified"])


class RouteTests(unittest.TestCase):
    def test_roots_on_segment(self):
        start = np.asarray([[-3, 0], [-1, 0], [0, 0], [0, 2], [3, 0]], np.float32)
        end = np.asarray([[3, 0], [1, 0], [3, 0], [4, 2], [4, 0]], np.float32)
        actual = _intersections(start, end, np.zeros((1, 2), np.float32), np.array([2.], np.float32))
        self.assertEqual(actual.tolist(), [True, False, True, True, False])

    def test_terminal_vertex_precedes_filter(self):
        points = [(0., 0.), (1., 0.), (2., 0.)]
        edges = [Edge((i, i+1), (0, 1), tuple(points[i:i+2])) for i in range(2)]
        graph = Diagram([], points, edges, [], [[0], [0, 1], [1]])
        self.assertEqual(route_path(graph, 0, 2, allowed={0}), [1, 0])
        self.assertEqual(route_path(graph, 0, 2, allowed={1}), [])
        self.assertEqual(route_path(graph, 0, 0), [])

    @unittest.skipUnless((DATA / "inputs.json").exists(), "Unpacked static game resources unavailable")
    def test_durgen_from_recipe_only(self):
        fields = decode_seed(load_seed(ROOT / "examples/seeds/20261213_020622_348.json"))
        runs = list(attempts(GenerationConfig(DATA / "data"), fields, 4))
        self.assertEqual([r["seed"] for r in runs], [0x2392a894, 0x5ef27d97, 0xa587eaa0])
        self.assertEqual([r["convoy"]["vertices"] for r in runs], [[None, 396], [67, None], [689, 415]])
        self.assertEqual([len(r["location_stamps"]) for r in runs], [54, 52, 53])
        last = runs[-1]
        self.assertEqual(sum(map(len, last["height_sites"])), 11932)
        self.assertEqual(last["convoy"]["path"], [
            1065, 1064, 1063, 1062, 1018, 1017, 996, 1039, 1038, 1076, 1075, 1079, 1078, 1087,
            1086, 1085, 1052, 1009, 960, 1002, 1001, 943, 944, 907, 905, 845, 894, 893, 892,
            902, 901, 856, 817, 786, 725, 724, 683, 694, 693, 687])
