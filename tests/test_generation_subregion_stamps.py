from types import SimpleNamespace
import unittest

import numpy as np

from generation_config import DLRecord
from generation_locations import Random
from generation_merge import merge_subregions, route_stamps
from generation_passes import pass_seed
from generation_footprints import _Rectangle, _box_contact, _clipped_depth, _project, _rect_contact, _road_contact
from generation_subregion_stamps import (_Body, _CornerField, _Paths, _collision, _facing, _frontage,
                                          _grid_group, _overlaps, _points)
from generation_voronoi import Diagram, Edge


F = np.float32


class SubregionTests(unittest.TestCase):
    def test_flush_boxes_and_first_clipped_contact(self):
        corners = tuple((F(x), F(y)) for x, y in ((-16, -16), (-16, 16), (16, 16), (16, -16)))
        a = _Rectangle(corners, F(1200), F(912), F(-np.pi))
        b = _Rectangle(corners, F(1200), F(944), F(0))
        self.assertEqual(_box_contact(a, b)[0], 0)
        c = _Rectangle(corners, F(1200), F(940), F(0))
        self.assertAlmostEqual(_box_contact(a, c)[0], 4, places=4)
        self.assertEqual(_clipped_depth((0, 0), (4, 0), (0, -1), (4, -3), 0, 1), 1)
        self.assertIsNone(_clipped_depth((0, 0), (4, 0), (6, -1), (7, -2), 0, 1))

    def test_cardinal_rotation_preserves_exact_layer_tolerance(self):
        def rect(w, h, y, yaw):
            corners = ((-w, -h), (-w, h), (w, h), (w, -h))
            return _Rectangle(tuple((F(x), F(y)) for x, y in corners), F(1300), F(y), F(yaw))
        left = rect(16, 8, 1008, np.pi/2)
        right = rect(8, 17, 1040, 0)
        self.assertEqual(_box_contact(left, right)[0], 1)

    def test_fixed_road_clearance_and_rounded_ends(self):
        corners = tuple((F(x), F(y)) for x, y in ((-1, -2), (-1, 2), (1, 2), (1, -2)))
        box = _Rectangle(corners, F(20), F(20), F(0))
        self.assertIsNone(_road_contact(box, *map(F, (21.9, 22.9, 25, 25, 1))))
        body = _Body((), (box,), (19, 18, 21, 22), 0)
        paths = _Paths({0: [(21., 12.), (21., 30.)]}, SimpleNamespace(edges=[]), [0], [2])
        np.testing.assert_allclose(paths.collision(body), (1., 0.))
        self.assertIsNone(paths.collision(body, fixed=True))

    def test_layer_interval_override_and_minimum(self):
        rule = SimpleNamespace(u8=lambda i: 1, f32={4: 1., 8: .25}.__getitem__)
        group = SimpleNamespace(u8=lambda i: 2, f32={40: 2., 44: 0.}.__getitem__,
                                array=lambda off, stride: (rule,))
        tol = _overlaps(group)
        a = _Body(((F(0), F(0), F(1)),), (), (-1, -1, 1, 1), 2)
        def collide(x, layer):
            return _collision(a, [_Body(((F(x), F(0), F(1)),), (), (x-1, -1, x+1, 1), layer)], tol)
        self.assertIsNone(collide(.5, 2))
        self.assertIsNone(collide(1., 1))
        np.testing.assert_allclose(collide(1.875, 1), (.135, 0.))
        np.testing.assert_allclose(collide(.5, 1), (.875, 0.))
        np.testing.assert_allclose(collide(.5, 0), (1.5, 0.))

    def test_colony_corner_and_cardinal_rotation(self):
        points = [(0, 0), (64, 0), (64, 64), (0, 64)]
        edges = [Edge((i, (i+1)%4), (0, i+1), (p, points[(i+1)%4])) for i, p in enumerate(points)]
        graph = Diagram([], points, edges, [[0, 1, 2, 3]], [[3, 0], [0, 1], [1, 2], [2, 3]])
        cell = SimpleNamespace(routes=graph, index=0, x=32., y=32.)
        edge = _frontage(cell, [1, 2, 1, 1, 2], 16., 16., 32., False)
        self.assertEqual(edge, (3, -16, -16))
        self.assertEqual(_facing(*edge), F(np.pi/2))
        side = _frontage(cell, [1, 2, 1, 1, 2], 48., 16., 32., False)
        self.assertEqual(side[0], 1)
        self.assertEqual(_facing(*side), F(np.pi/2))

    def test_rotating_stamp_tries_two_turns_from_one_draw(self):
        group = SimpleNamespace(u8=lambda i: 0, f32={16: 32., 24: 0., 28: 1., 40: 0.,
                                76: 0., 80: 0., 84: 100.}.__getitem__)
        cell = SimpleNamespace(box=tuple(map(F, (48, 48, 80, 80))), x=F(64), y=F(64), map_type=1)
        angles = []
        def body(x, y, angle, layer):
            angles.append(angle)
            return _Body((), (), (x, y, x, y), layer)
        shape = SimpleNamespace(stamp=SimpleNamespace(u8=lambda i: 7), radius=1., body=body)
        roads = SimpleNamespace(collision=lambda body, fixed: (F(1), F(0)))
        rng, expected = (Random(7, "place_all_subregion_stamps") for _ in range(2))
        self.assertEqual(list(_grid_group(cell, group, [(shape, F(1))], rng, F(64), F(16),
                                          [], [], roads, None, [], False)), [])
        self.assertEqual(len(angles), 16)
        self.assertAlmostEqual(float(angles[8]-angles[0]), 2*np.pi, places=5)
        for _ in range(8):  # two (chance, jitter X/Y) triples, choice and initial yaw
            expected.draw()
        self.assertEqual(rng.state, expected.state)

    def test_grid_enumeration_includes_extra_jitter_draws(self):
        rng = Random(7, "place_all_subregion_stamps")
        expected = Random(7, "place_all_subregion_stamps")
        group = SimpleNamespace(f32={16: 10., 24: 0., 28: 1.}.__getitem__)
        cell = SimpleNamespace(box=tuple(map(F, (0, 0, 24, 14))), x=F(20), y=F(20), map_type=0)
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
            return SimpleNamespace(box=(x-2, 14., x+2, 18.), circles=[(F(x), F(16), F(2))], boxes=[])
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
        body = SimpleNamespace(box=(36., 36., 164., 164.), circles=[(F(100), F(100), F(64))], boxes=[])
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
