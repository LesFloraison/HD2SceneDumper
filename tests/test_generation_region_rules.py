import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from generation_finalize_routes import finalize_routes
from generation_mission_rules import MissionRules
from generation_routes import predict_routes
from generation_subregion_stamps import _in_boundary_band
from generation_voronoi import Edge, build_diagram
from generation_voronoi_priority import _traversal_costs
from generation_voronoi_regions import _spread, distance_groups
from generation_voronoi_segments import route_segments
from prepare_mission_rules import project


class RegionRulesTests(unittest.TestCase):
    def test_reject_wrong_source_before_selecting_a_mission(self):
        with self.assertRaisesRegex(ValueError, "25480438"):
            project(b"", b"", b"")
        with self.assertRaisesRegex(ValueError, "Unexpected mission rules"):
            MissionRules(b'{"build":25480438}')

    def test_zero_width_paints_first_bank_without_recursion(self):
        points = ((100., 100.), (103., 104.))
        graph = SimpleNamespace(edges=[Edge((0, 1), (0, 1), points), Edge((1, 2), (1, 2), points)],
                                cells=[[0], [0, 1], [1]], vertex_edges=[[0], [0, 1], [1]])
        for width, expected in ((0, [7, 7, -1]), (1, [7, 7, -1]), (2, [7, 7, 7])):
            result = [-1, -1, -1]
            _spread(graph, set(), result, 7, [0], 5., width)
            self.assertEqual(result, expected)

    def test_rebuilt_route_donors_and_fringe(self):
        zones = [SimpleNamespace(u8=lambda _: 1, f32=lambda _: 32.),
                 SimpleNamespace(u8=lambda _: 0, f32=lambda _: 24.)]
        config = SimpleNamespace(records=lambda table: zones)
        pools = [np.array([[256., 256.]], np.float32),
                 np.array([[260., 256.], [160., 256.], [256., 150.], [350., 256.], [256., 360.]], np.float32)]
        boxes = [(0., 0., 512., 512.)]*2
        painted = dict(cells=[1, 2], groups=[10, 20], ids=[11, 22])
        params = dict(world=512., fraction=.8, mission_fraction=.75, margin=0.)
        with patch("generation_finalize_routes._candidates", side_effect=pools):
            graph, result, _ = finalize_routes(config, params, 5, boxes, painted)
        self.assertNotIn((260., 256.), graph.sites)
        center = graph.sites.index((256., 256.))
        self.assertEqual(result["cells"][center], 1)
        neighbors = graph.neighbors(center)
        self.assertEqual({graph.sites[i] for i in neighbors},
                         {(224., 256.), (288., 256.), (256., 224.), (256., 288.)})
        self.assertTrue(all(result["ids"][i] == 22 for i in neighbors))
        self.assertEqual(result["flags"], [0]*len(graph.edges))

        pools[0][0] = (450., 256.)
        with patch("generation_finalize_routes._candidates", side_effect=pools):
            graph, result, _ = finalize_routes(config, params, 5, boxes, painted)
        self.assertIn((450., 256.), graph.sites)
        self.assertIn((418., 256.), graph.sites)
        self.assertNotIn((482., 256.), graph.sites)
        self.assertEqual(len(graph.sites), len(result["cells"]))

    def test_distance_groups_use_the_original_low_cells(self):
        values = {12: 1., 16: 1., 20: 1., 0x3c: 120.}
        region = SimpleNamespace(f32=values.__getitem__)
        groups = [1, 2, 2, 2, 2]
        sites = [(x, 0) for x in (0, 40, 79, 110, 145)]
        self.assertEqual(distance_groups(region, sites, groups, 40), [1, 2, 3, 3, 4])
        self.assertEqual(groups, [1, 2, 2, 2, 2])

    def test_boundary_band_corrects_squared_distance_for_width(self):
        samples = np.array([[0., 0., 9.], [120., 42., 1.]], np.float32)
        self.assertTrue(_in_boundary_band(3., 4., samples, 4., 4.))
        self.assertFalse(_in_boundary_band(3., 4., samples, 4.1, 8.))
        self.assertFalse(_in_boundary_band(20., 4., samples, 4., 8.))

    def test_route_priority_and_geometry_depend_on_both_neighbours(self):
        vertices = [(100., 100.), (160., 100.)]
        routes = SimpleNamespace(vertices=vertices, cells=[[], []],
                                 edges=[Edge((0, 1), (0, 1), tuple(vertices))])
        ordinary, one, both = [route_segments(routes, [0], subregions=ids)[0]
                               for ids in ([7, 9], [7, 1], [6, 1])]
        self.assertNotEqual(ordinary, one)
        self.assertEqual(one, both)
        for ids, factor in (([7, 9], 1), ([7, 1], 10), ([6, 1], 25)):
            self.assertEqual(_traversal_costs(routes, ids)[0], factor * 60)
        city = route_segments(routes, [0], subregions=[7, 1], map_type=1)[0]
        self.assertTrue(all(y == 100 for x, y in city))
        self.assertEqual(len(city), len(ordinary))

    def test_city_lattice_loses_point_only_diagonals(self):
        r = predict_routes(0x0819638d, map_type=1, mission_fraction=.38, margin=174)
        d = build_diagram(r["sites"], r["bounds"], routes=True)
        self.assertEqual(len(d.vertices) + len(d.cells) - len(d.edges), 1)
        center = min(range(len(d.sites)), key=lambda k: sum((q-1024)**2 for q in d.sites[k]))
        self.assertEqual(len(d.neighbors(center)), 4)


if __name__ == "__main__":
    unittest.main()
