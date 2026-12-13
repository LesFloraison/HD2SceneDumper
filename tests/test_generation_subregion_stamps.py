from types import SimpleNamespace
import unittest

import numpy as np

from generation_config import DLRecord
from generation_locations import Random
from generation_merge import merge_subregions, route_stamps
from generation_passes import pass_seed
from generation_subregion_stamps import (_CornerField, _Paths, _Rectangle, _points,
                                          _project, _rect_contact)
from generation_voronoi import Diagram, Edge


F = np.float32


class SubregionTests(unittest.TestCase):
    def test_grid_enumeration_includes_extra_jitter_draws(self):
        rng = Random(7, "place_all_subregion_stamps")
        expected = Random(7, "place_all_subregion_stamps")
        group = SimpleNamespace(f32={16: 10., 24: 0., 28: 1.}.__getitem__)
        cell = SimpleNamespace(box=tuple(map(F, (0, 0, 24, 14))), x=F(20), y=F(20))
        self.assertEqual(list(_points(cell, group, rng)),
                         [(10, 15), (10, 25), (10, 35), (20, 15), (20, 25), (20, 35)])
        for _ in range(3*7):
            expected.draw()
        self.assertEqual(rng.state, expected.state)

    def test_circle_and_rectangle(self):
        corners = tuple((F(x), F(y)) for x, y in ((-1, -2), (-1, 2), (1, 2), (1, -2)))
        box = _Rectangle(corners, F(0), F(0), F(0))
        self.assertEqual(_rect_contact((F(2), F(0), F(3)), box), (2, -1, 0))
        self.assertEqual(_rect_contact((F(.5), F(0), F(3)), box), (3.5, -1, 0))
        self.assertEqual(_project(*map(F, (2, 3, 0, 0, 4, 0))), (0, -3))

    def test_convoy_checks_intersections_with_circumference(self):
        graph = SimpleNamespace(edges=[SimpleNamespace(points=((-2., 0.), (2., 0.)))])
        paths = _Paths({}, graph, [16], [10])
        self.assertTrue(paths.cuts_convoy(0, 0, 1))
        self.assertTrue(paths.cuts_convoy(0, 1, 1))
        self.assertFalse(paths.cuts_convoy(0, 0, 3))
        self.assertFalse(_Paths({}, graph, [0], [10]).cuts_convoy(0, 0, 1))

    def test_wider_road_preserves_original_registration(self):
        graph = SimpleNamespace(edges=[SimpleNamespace(points=((35., 16.), (36., 16.)))])
        roads = _Paths({0: graph.edges[0].points}, graph, [16], [10], [2])
        def body(x):
            return SimpleNamespace(box=(x-2, 14., x+2, 18.), circles=[(F(x), F(16), F(2))])
        # The original radius of 1 puts both endpoints in bin 1 only.
        # A query reaching x=32 uses the new radius of 5 for contact.
        self.assertIsNone(roads.collision(body(29.5)))
        self.assertEqual(roads.collision(body(30.)), (2., 0.))

    def test_rounded_tangent_does_not_mask_second_road(self):
        dx, dy = F(48.57861328125), F(43.18701171875)
        self.assertLess(dx*dx+dy*dy, 65**2)
        self.assertEqual(np.sqrt(dx*dx+dy*dy), 65)
        paths = {0: [(F(100)-dx, F(100)-dy), (F(50), F(55))],
                 1: [(F(40), F(100)), (F(39), F(100))]}
        roads = _Paths(paths, SimpleNamespace(edges=[]), [0, 0], [2, 2])
        body = SimpleNamespace(box=(36., 36., 164., 164.), circles=[(F(100), F(100), F(64))])
        np.testing.assert_allclose(roads.collision(body), (-5., 0.))

    def test_corner_samples_count_duplicates_and_exclude_index_zero(self):
        points = [(100., 100.), (104., 100.), (108., 100.), (112., 100.)]
        edges = [Edge((i, i+1), (0, 1), tuple(points[i:i+2])) for i in range(3)]
        grid = Diagram([], points, edges, [], [[0], [0, 1], [1, 2], [2]])
        field = _CornerField(grid, [0., 1., 2., 5.], 2048.)
        self.assertEqual(field.downhill.tolist(), [-1, 0, 1, 2])
        template = SimpleNamespace(stamp=SimpleNamespace(array=lambda *args: []),
                                   circles=[(F(0), F(0), F(6)), (F(4), F(0), F(1))])
        self.assertEqual(field.offset(template, F(108), F(100)), 4/512)
        template.circles = []
        self.assertEqual(field.offset(template, F(104), F(100)), 0)
        self.assertEqual(field.offset(template, F(108), F(100)), 2/512)

    def test_merge_discovery_order_and_non_consuming_route_pass(self):
        graph = SimpleNamespace(cells=[[0, 1], [0, 2], [1, 3], [2], [3]],
                                edges=[SimpleNamespace(cells=pair)
                                       for pair in ((0, 1), (0, 2), (1, 3), (2, 4))])
        raw = bytearray(0x300)
        for off in range(0x160, 0x238, 24):
            raw[off:off+8] = b"\xff" * 8
        region = DLRecord(bytes(raw), 0, 0, len(raw))
        config = SimpleNamespace(locations={}, region=lambda _: region)
        result = merge_subregions(config, {}, 1, graph, {"ids": [1]*5}, [0]*4, [1]*4)
        self.assertEqual(result["order"], [0, 1, 2, 4, 3])
        self.assertEqual(result["merged"], [(0, 5)]*5)
        self.assertEqual(result["flags"], [2]*4)
        self.assertEqual(result["active"], [])
        self.assertEqual(route_stamps(config, {}, 1), ([], pass_seed(1, "generate_on_route_stamps")))
        with self.assertRaises(ValueError):
            merge_subregions(config, {}, 1, graph, {"ids": [1]*4}, [0]*4, [1]*4)
