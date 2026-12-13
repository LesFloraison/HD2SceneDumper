import hashlib
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from compare_layout import _compare, _predicted_stamp, _stamp, compare_levels
from generate_layout import attempts
from generation_border import _Cells
from generation_config import DLRecord, GenerationConfig
from generation_convoy import _intersections
from generation_locations import Location, Random, level_markers, rotation
from generation_math import HALF_PI
from generation_merge import _can_cross, crossing_locations, fix_unreachable, merge_subregions
from generation_seed import decode_seed, load_seed
from generation_spread import PlacementZone, Shape, _queue, clamp, ordered, zone_conflict
from generation_stamps import unconnected_stamps
from generation_voronoi import Diagram, Edge
from generation_voronoi_regions import route_path
from generation_zone_growth import _corridors, _expand, _smooth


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

    def test_colony_lattice_and_clearance(self):
        city = PlacementZone(32, 0., np.float32(64), True, frozenset({2}))
        a = Shape(None, 1, 1, 0, 1., 0., 2, city, np.float32(16))
        b = Shape(None, 1, 1, 0, 1., 0., 1)
        self.assertEqual(a.snap(1090.75, 831.99), (1104., 816.))
        self.assertEqual(b.snap(1090.75, 831.99), (1090.75, 831.99))
        self.assertTrue(zone_conflict(a, b, 10., 10., 100.))
        self.assertFalse(zone_conflict(a, b, 10., 0., 100.))
        self.assertFalse(zone_conflict(a, a, 10., 10., 1.))

    def test_queued_outposts_respect_capacity_and_exclusivity(self):
        from unittest.mock import patch
        settings = SimpleNamespace(f32=lambda _: 0.)
        stamp = SimpleNamespace(u8=lambda _: 6)
        shape = Shape(stamp, 1., 1., 0x80, 1., np.finfo(np.float32).max, 1)
        loc = Location(0, 0, 0, 0., 0., 3, 1, 0, 1, 0.)
        groups = [SimpleNamespace(radius=float(i), members=members, subregion=1, x=10.*i, y=20.)
                  for i, members in enumerate((list(range(24)), [24], [], []), 1)]
        result = [loc]*25
        with patch.object(Shape, "read", return_value=shape):
            _queue(None, ([loc, loc], ([], [], [], [])), result, groups, None,
                   np.array([[10., 20.]], np.float32), settings, 50., 80., {})
        self.assertEqual([t.x for t in result[25:]], [30., 40.])
        self.assertEqual([len(g.members) for g in groups], [24, 1, 1, 1])
        self.assertEqual([g.radius for g in groups], [1., 2., 4., 5.])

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
    @staticmethod
    def _chain(count):
        vertices = [(float(i), 1.) for i in range(count)]
        edges = [Edge((i, i+1), (i, i+1), tuple(vertices[i:i+2])) for i in range(count-1)]
        links = [[e for e in (i-1, i) if 0 <= e < len(edges)] for i in range(count)]
        return Diagram(vertices, vertices, edges, links, links)

    def test_faction_zone_circle_tangency(self):
        cells = _Cells(self._chain(3))
        self.assertEqual(cells.circle((.5, 2.), np.float32(1.)).tolist(), [False, False, False])
        self.assertEqual(cells.circle((.5, 2.), np.float32(1.01)).tolist(), [True, True, False])

    def test_colony_holes_consume_draws_before_protection(self):
        areas = dict(ids=[7, 24, 24, 24, 24], groups=list(range(5)), cells=[4, 5, 6, 7, 8])
        neighbors = [[1, 2, 3, 4], [0], [0], [0], [0]]
        rng = Random(7, "cellular_automata_colony_fix_holes")
        expected = Random(7, "cellular_automata_colony_fix_holes")
        _smooth(rng, areas, neighbors, {0}, fill=4, grow=1., shrink=0.)
        for _ in range(5):
            expected.draw()
        self.assertEqual(rng.state, expected.state)
        self.assertEqual(areas["ids"][0], 7)
        _smooth(rng, areas, neighbors, set(), fill=4, grow=1., shrink=0.)
        self.assertEqual([areas[k][0] for k in ("ids", "groups", "cells")], [24, 4, 8])

    def test_colony_corridors_copy_diagonal_and_respect_protection(self):
        sites = [(0., 0.), (1., 0.), (0., 1.), (1., 1.)]
        grid = SimpleNamespace(vertices=sites)
        areas = dict(ids=[24, 24, 24, 7], groups=list(range(4)), cells=[5, 6, 7, 8])
        neighbors = [[1, 2], [0, 3], [0, 3], [1, 2]]
        rng = SimpleNamespace(fraction=lambda: self.fail("Protected destination took a draw"))
        _corridors(rng, areas, neighbors, {3}, sites, grid, range(4))
        self.assertEqual(areas["ids"][3], 7)
        rng.fraction = lambda: .1
        _corridors(rng, areas, neighbors, set(), sites, grid, range(4))
        self.assertEqual([areas[k][3] for k in ("ids", "groups", "cells")], [24, 0, 5])

    def test_expansion_visits_each_candidate_once(self):
        areas = dict(ids=[35, 35, 7], groups=[1, 2, 3], cells=[39, 39, 5])
        neighbors = [[2], [2], [0, 1]]
        draws = iter([.4, .8])
        _expand(SimpleNamespace(fraction=lambda: next(draws)), areas, neighbors, {35: .5})
        self.assertEqual([areas[k][2] for k in ("ids", "groups", "cells")], [35, 1, 39])

    def test_unreachable_components_and_bridge(self):
        graph = self._chain(4)
        cfg = SimpleNamespace(parameters=lambda _: dict(world=8., mission_fraction=2.))
        areas = dict(ids=[7, 7, 1, 9], groups=[8, 8, 2, 10], cells=[9, 9, 3, 11], owners={0: 0, 3: 1})
        self.assertTrue(fix_unreachable(cfg, {}, graph, areas))
        # A second unoccupied cell on the small island can start a bridge.
        graph = self._chain(5)
        areas = dict(ids=[7, 7, 1, 9, 9], groups=[8, 8, 2, 10, 10], cells=[9, 9, 3, 11, 11],
                     owners={0: 0, 4: 1})
        self.assertFalse(fix_unreachable(cfg, {}, graph, areas))
        self.assertEqual([areas[k][2] for k in ("ids", "groups", "cells")], [9, 10, 11])

    def test_merge_draws_when_crossing_chance_is_zero(self):
        from unittest.mock import patch
        region = bytearray(0x238 + 68*2)
        struct.pack_into("<I16xf", region, 0x238, 7, 1.)
        cfg = SimpleNamespace(parameters=lambda _: dict(world=2., mission_fraction=2.),
                              records=lambda _: [SimpleNamespace(u8=lambda _: 0)],
                              region=lambda _: DLRecord(region, 0, 0, len(region)))
        graph = self._chain(2)
        areas = dict(ids=[7, 7], cells=[1, 1])
        rng = Random(3, "merge_subregions")
        for _ in range(4):
            rng.draw()
        with patch("generation_merge._crossings", return_value=True):
            merged = merge_subregions(cfg, {}, 3, graph, areas, [3], [0])
        self.assertEqual(merged["flags"], [2])
        self.assertEqual(merged["end_state"], rng.state)

    def test_crossing_excludes_short_edges_shared_ends_and_boundaries(self):
        graph = self._chain(3)
        flags, ids = [0, 0], [1, 1, 7]
        chances = {1: (1., 2.), 7: (.5, 0.)}
        for length in (30., 31.):
            graph.edges[0] = Edge((0, 1), (0, 1), ((0., 1.), (length, 1.)))
            self.assertEqual(_can_cross(graph, 0, flags, ids, chances), length > 30)
        self.assertFalse(_can_cross(graph, 0, flags, [1, 1, 1], chances))
        self.assertFalse(_can_cross(graph, 0, [0, 32], ids, chances))
        graph.edges[1] = Edge((1, 2), (1, -1), ((31., 1.), (50., 1.)))
        self.assertFalse(_can_cross(graph, 0, flags, ids, chances))

    def test_priority_crossing_resizes_edge_to_entry_points(self):
        from unittest.mock import patch
        region = bytearray(0x238 + 68*2)
        struct.pack_into("<I16x2f", region, 0x238, 1, 1., 2.)
        stamp = bytearray(160)
        struct.pack_into("<QI4xQI", stamp, 32, 64, 2, 88, 1)
        stamp[64+12+10] = 1
        struct.pack_into("<QI", stamp, 88+8, 120, 2)
        struct.pack_into("<4f", stamp, 120, 0., -5., 0., 5.)
        cfg = SimpleNamespace(parameters=lambda _: dict(world=100., mission_fraction=1.),
                              records=lambda _: [SimpleNamespace(u8=lambda _: 0)],
                              region=lambda _: DLRecord(region, 0, 0, len(region)),
                              stamps={6: DLRecord(stamp, 0, 0, len(stamp))})
        graph = self._chain(2)
        graph.edges[0] = Edge((0, 1), (0, 1), ((50., 25.), (50., 75.)))
        areas = dict(ids=[1, 1], cells=[1, 1])
        with patch("generation_merge._crossing_choices", side_effect=lambda *_: iter([(0, 3, 1, 6, 1.)])):
            merge = merge_subregions(cfg, {}, 4, graph, areas, [3], [8])
            self.assertEqual(merge["flags"], [8 | 2 | 32])
            locations, state = crossing_locations(cfg, {}, 4, graph, merge)
        rng = Random(4, "generate_crossing_locations")
        self.assertEqual(state, rng.draw())
        loc, = locations
        self.assertEqual((loc.x, loc.y, loc.angle, loc.variant, loc.stamp_id), (50., 50., HALF_PI, 3, 6))
        self.assertEqual(graph.edges[0].points, ((50., 45.), (50., 55.)))
        self.assertEqual(merge["crossing_vertices"], [(0, 50., 45.), (1, 50., 55.)])

    @unittest.skipUnless((DATA / "mission_rules.json").is_file() and
                         (DATA / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_regular_map_locations(self):
        # Hash native location resources and float32 poses in order. Ignore
        # the sign of zero, as in the level comparator.
        cfg = GenerationConfig(DATA / "data")
        for name, count, retries, digest in (
                ("20261212_172732_520", 47, 0, "d50d855b6b78f92ea4749434dc4e1ce430fe2150296f635a8a1de56255706272"),
                ("20261212_193633_479", 35, 0, "8121f0d4ca04425c9b49c4ac0909b5e7d1fbb99ddac922fe39bd85f20e9cd519"),
                ("20261212_212823_395", 52, 0, "2448d9807678de823a0a538d3bdf0fa224ca8a5f1de28952a5f11a5fd578ced6"),
                ("20261212_232744_197", 37, 0, "5f0a5440be11dda46c87f38f519d890099a9708b69b2c462b670fbf69b758603"),
                ("20261213_015401_222", 41, 1, "9ff2fcd51c4c712ac4512cb8790be4eb2fdb98f1307efa4e17fa836f84003344")):
            with self.subTest(name=name):
                fields = decode_seed(load_seed(ROOT / "examples/seeds" / (name+".json"), config=cfg))
                runs = list(attempts(cfg, fields, 4))
                self.assertEqual([r["convoy"].get("reason") for r in runs[:-1]], ["unreachable"] * retries)
                rows = runs[-1]["location_stamps"]
                self.assertEqual(len(rows), count)
                blob = b"".join(struct.pack("<Q16f", int(l["stamp_id"], 16), *(v or 0. for v in l["pose"]))
                                for l in rows)
                self.assertEqual(hashlib.sha256(blob).hexdigest(), digest)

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
