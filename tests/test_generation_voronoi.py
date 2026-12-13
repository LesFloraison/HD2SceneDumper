import hashlib
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from generation_config import DLRecord
from generation_grid import predict_grid
from generation_routes import _Stream, predict_routes
from generation_voronoi import build_diagram
from generation_voronoi_check import compare, fingerprint, rows, verify
from generation_voronoi_heights import _incident_vertices, boundary_distance, cell_heights, segment_distance
from generation_voronoi_priority import priority_routes, route_widths
from generation_voronoi_mesh import fine_mesh
from generation_voronoi_regions import _queue_index, _stamp_overlaps, basic_heights, paint_corners
from generation_voronoi_segments import FixedGrid, height_sites, height_spacing, route_segments


class TestVoronoi(unittest.TestCase):
    def test_attachment_requires_a_clipped_contact(self):
        rect = DLRecord(struct.pack("<7f", 0, 0, 4, 4, 0, 0, 0), 0, 0, 28)
        stamp = SimpleNamespace(array=lambda off, size: [rect] if off == 16 else [])
        loc = SimpleNamespace(x=100, y=100, angle=np.pi / 4)
        a = np.array([(105, 90), (106, 90), (107, 90)], np.float32)
        b = a + np.array([0, 20], np.float32)
        # The first line intersects the diamond, but the side reference
        # yields no clipped points. The second hits its rounded corner.
        np.testing.assert_array_equal(_stamp_overlaps(stamp, loc, a, b, np.float32(1)),
                                      [False, True, False])

    def assert_consistent(self, graph):
        self.assertEqual(len(graph.vertices) - len(graph.edges) + len(graph.cells), 1)
        self.assertEqual(len(graph.cells), len(graph.sites))
        self.assertEqual(len(graph.vertex_edges), len(graph.vertices))
        for i, edge in enumerate(graph.edges):
            self.assertNotEqual(*edge.vertices)
            self.assertNotEqual(*edge.cells)
            for cell in edge.cells:
                if cell != -1:
                    self.assertIn(i, graph.cells[cell])
            for v in edge.vertices:
                self.assertIn(i, graph.vertex_edges[v])
        for i, links in enumerate(graph.cells):
            self.assertEqual(len(set(links)), len(links))
            for edge in links:
                self.assertIn(i, graph.edges[edge].cells)
            for j in graph.neighbors(i):
                self.assertIn(i, graph.neighbors(j))

    def test_square_has_no_diagonals_and_shared_center(self):
        sites = [(2, 2), (8, 2), (2, 8), (8, 8)]
        diagram = build_diagram(reversed(sites), (0, 10))
        self.assertEqual(diagram.sites, sites)
        self.assertEqual(diagram.neighbors(0), [1, 2])
        self.assertEqual(len(diagram.edges), 12)
        self.assertEqual(len(diagram.vertex_edges[diagram.vertices.index((5, 5))]), 4)
        self.assert_consistent(diagram)

    def test_bisector_winding_and_route_sort(self):
        diagram = build_diagram([(2, 3), (8, 3)], (0, 10, 5), routes=True)
        self.assertEqual(diagram.edges[0].points, ((5, 0), (5, 10)))
        self.assertEqual(diagram.cells[0], [3, 0, 1, 2])
        self.assertEqual(diagram.neighbors(1), [0])
        self.assert_consistent(diagram)

    def test_invalid_sites(self):
        for sites in ([], [(1, 2), (1, 2)], [(11, 3)], [(float("inf"), 2)]):
            with self.assertRaises(ValueError):
                build_diagram(sites, (0, 10))

    def test_normal_grid(self):
        bounds, sites = predict_grid()
        graph = build_diagram(sites, bounds)
        self.assertEqual((len(graph.sites), len(graph.vertices), len(graph.edges)), (5680, 5849, 11528))
        self.assertEqual(graph.sites[:4], [(1000, 344), (1016, 344), (1000, 360), (984, 360)])
        self.assertEqual(fingerprint(rows(graph)), "e0461c53ed060e8a4244f93f0ca61917d301b3d094672742419d79cde8a5dabb")
        self.assert_consistent(graph)

    def test_native_route_fingerprints(self):
        # The last two cover an isolated one-metre edge and a bisector that
        # rounds differently if evaluated with double precision.
        for seed, digest in (
                (0x2392a894, "2661a6475c3d8253dbe862d7f24f953a778db03fb4e4db9a98941fbd8faa31d9"),
                (0x5ef27d97, "89b8d235582f2f54a699aff0f846c4808962790f54cf039890a330fc6f96fcf6"),
                (0xa587eaa0, "e143b32fe881dfd4accea229f7b6b3c78afdf6e4b42df777171884a880511153"),
                (0xee05357e, "f83f4b658936826c1e17483f4619ec8c298220bd1d3d68a1b47e11e7b4b6eafe"),
                (0x65fe85cc, "471b700793e049a856076f28bf90c6239bbde253132abe6dfd4626857a32abbf")):
            with self.subTest(seed=seed):
                p = predict_routes(seed, mission_fraction=.38, margin=174)
                graph = build_diagram(p["sites"], p["bounds"], routes=True)
                self.assertEqual(fingerprint(rows(graph)), digest)
                self.assert_consistent(graph)

    def test_native_corner_and_height_fingerprints(self):
        # Only the six relevant numeric source settings. Expected digests
        # come from native rows captured at progress 11..12 and 23..25.
        settings = bytearray(0x688)
        struct.pack_into("<6f", settings, 12, 0, 0, 2, 1, 2, .25)
        region = DLRecord(bytes(settings), 0, 0, len(settings))
        bounds, sites = predict_grid()
        grid = build_diagram(sites, bounds)
        for seed, draws, digest in (
                (0x2392a894, 536, "db1745201adb1f526db68ba10dae5577210490a35fa3cbedc003955c795ced0c"),
                (0x5ef27d97, 534, "d83be09c4438d9725be1b609bb9c09dd844566a067fd98ffa77302653de99fa6"),
                (0xa587eaa0, 518, "9bbea875d9bf71e1d5fe24c0c7647173f32c255c8e2a9297b40a01e4dba688f7")):
            with self.subTest(seed=seed):
                p = predict_routes(seed, mission_fraction=.38, margin=174)
                routes = build_diagram(p["sites"], p["bounds"], routes=True)
                boxes, owners = paint_corners(grid, routes)
                heights = basic_heights(seed, grid, routes, region)
                self.assertEqual(heights["draws"], draws)
                sha = hashlib.sha256()
                for data, dtype in ((boxes, "<f4"), (owners, "<u2"),
                                    (heights["noise"], "<f4"), (heights["groups"], "<i4")):
                    sha.update(np.asarray(data, dtype=dtype).tobytes())
                self.assertEqual(sha.hexdigest(), digest)

    def test_path_queue_uses_last_midpoint(self):
        queue = [(10., 1), (7., 2), (4., 3), (1., 4)]
        self.assertEqual([_queue_index(queue, c) for c in (11., 8., 6., 4., 0.)],
                         [0, 0, 1, 2, 3])

    def test_boundary_width_and_unknown_mask(self):
        distances = boundary_distance([(3, 4), (0, 1)], [(0, 0)], [3])
        np.testing.assert_array_equal(distances, [4, 0])
        settings = bytearray(0x688)
        struct.pack_into("<6f", settings, 12, 0, 0, 2, 1, 2, .25)
        struct.pack_into("<4f", settings, 0x28, .1, 10, 0, 1)
        region = DLRecord(bytes(settings), 0, 0, len(settings))
        xy = [(x, 1024) for x in range(1000, 1250, 10)]
        args = (0x2392a894, region, xy, [1, 1], [(1100, 1060)], [2])
        self.assertTrue(np.any(np.isnan(cell_heights(*args))))
        np.testing.assert_array_equal(cell_heights(*args, mask=1), np.ones(len(xy)))

    def test_structured_segment_projection(self):
        segments = [((1000, 1024), (1100, 1024))]
        xy = [(1050, 1040), (1000, 1024), (1103, 1028)]
        np.testing.assert_array_equal(segment_distance(xy, segments), [16, 0, 5])
        settings = bytearray(0x688)
        struct.pack_into("<6f", settings, 12, 0, 0, 2, 1, 2, .25)
        region = DLRecord(bytes(settings), 0, 0, len(settings))
        # Structured distances are square-rooted a second time. The
        # width argument is ignored, even at a point inside the road.
        heights = cell_heights(1, region, xy, [0, 64], segments, [12],
                               mask=1, structured=True)
        np.testing.assert_array_equal(heights, np.sqrt(np.array([16, 0, 5], np.float32)))

    def test_urban_route_ranges_and_rng(self):
        def zone(flag, low, high):
            data = bytearray(0x1a0)
            data[0x170] = flag
            struct.pack_into("<ff", data, 0x198, low, high)
            return DLRecord(bytes(data), 0, 0, len(data))
        zones = [zone(32, 1, 8), zone(32, 3, 5), zone(34, 12, 12), zone(34, 14, 18)]
        edges = [SimpleNamespace(cells=pair) for pair in ((0, 1), (0, 2), (2, 3), (1, -1))]
        stream = _Stream(443, "adjust_routes_for_zones")
        a, _, c, d = (stream.fraction() for _ in edges)
        areas = dict(cells=[1, 2, 3, 4], ids=[7, 8, 9, 10], flags=[0, 1, 2, 3])
        config = SimpleNamespace(parameters=lambda _: dict(map_type=2), records=lambda _: zones)
        routes = SimpleNamespace(edges=edges, cells=areas["cells"])
        result = priority_routes(config, {}, 443, None, routes, [], areas, [])
        self.assertEqual(result["types"], [1]*4)
        self.assertEqual(result["flags"], [0x104, 0x105, 0x106, 0x107])
        self.assertIsNone(result["end_state"])
        self.assertEqual(result["width_state"], stream.state)
        np.testing.assert_array_equal(result["widths"], [1+7*a, 12, 14+4*c, 3+2*d])
        widths, state = route_widths(zones, areas["cells"], edges, [3]*4, 443)
        self.assertEqual(widths, [2]*4)
        self.assertEqual(state, _Stream(443, "adjust_routes_for_zones").state)

    def test_first_southern_polygon(self):
        # This isolated polygon and its merged boundary have no mission
        # locations or priority roads. Its 32 heights are mask-independent.
        settings = bytearray(0x688)
        struct.pack_into("<6f", settings, 12, 0, 0, 2, 1, 2, .25)
        struct.pack_into("<4f", settings, 0x28, .1, 10, 0, 1)
        region = DLRecord(bytes(settings), 0, 0, len(settings))
        seed = 0xa587eaa0
        p = predict_routes(seed, mission_fraction=.38, margin=174)
        routes = build_diagram(p["sites"], p["bounds"], routes=True)
        groups = basic_heights(seed, routes, routes, region)["groups"]
        paths = route_segments(routes, [i for i in routes.cells[0] if -1 in routes.edges[i].cells
                                        or any(groups[j] != groups[0] for j in routes.edges[i].cells)])
        sites, = height_sites(seed, routes, paths, [10])
        self.assertEqual(len(sites), 32)
        points = [p for path in paths.values() for p in path]
        heights = cell_heights(seed, region, sites, [0] + [-.5] * 18, points, 2.)
        digest = hashlib.sha256(heights.astype("<f4").tobytes()).hexdigest()
        self.assertEqual(digest, "43a887c8ba0c2d4996a8db80ccb97e1464c2f52c9514fe1aa34705f5294981b8")
        graph = fine_mesh(routes, paths, [sites])
        self.assertEqual((len(graph.vertices), len(graph.edges)), (67, 98))
        sha = hashlib.sha256(np.asarray(graph.vertices, "<f4").tobytes())
        for links in graph.cells:
            sha.update(struct.pack("<I", len(links)))
            for idx in links:
                edge = graph.edges[idx]
                sha.update(struct.pack("<II4f", *edge.vertices, *edge.points[0], *edge.points[1]))
        self.assertEqual(sha.hexdigest(), "854fe88818382fa10d2eb3fb45349f36db0de3bea5bcce0e74172d6ea747574e")

    def test_zone_height_grid(self):
        def zone(flags, interval):
            data = bytearray(0x190)
            data[0x170] = flags
            struct.pack_into("<f", data, 0x18c, interval)
            return DLRecord(data, 0, 0, len(data))

        config = SimpleNamespace(records=lambda _: [zone(0x20, 40), zone(0x29, 64)])
        spacing = height_spacing(config, {"cells": [2, 1]})
        self.assertEqual(spacing, [FixedGrid(32), 10])
        stats = {}
        routes = build_diagram([(48, 48)], (0, 96), routes=True)
        sites, = height_sites(123, routes, {}, spacing[:1], stats=stats)
        # A three-column grid starts at +32. Points on the upper/right
        # boundaries are removed by swapping the final point into the gap.
        self.assertEqual(sites, [(32, 32), (64, 32), (64, 64), (32, 64)])
        self.assertEqual(stats["draws"], 0)
        routes = build_diagram([(56, 56)], (0, 112), routes=True)
        sites, = height_sites(123, routes, {}, spacing[:1])
        self.assertEqual(sites, [(x, y) for y in range(8, 112, 32) for x in range(8, 112, 32)])

    def test_first_in_range_incident_cell_claims_each_vertex(self):
        graph = build_diagram([(2, 3), (8, 3)], (0, 10), routes=True)
        sites = [[point] for point in graph.sites]
        left, right = _incident_vertices(sites, graph, [True, True])
        self.assertEqual((len(left), len(right)), (4, 2))
        left, right = _incident_vertices(sites, graph, [False, True])
        self.assertEqual((len(left), len(right)), (0, 4))
        self.assertTrue(all(graph.vertices[i][0] >= 5 for i in right))

    def test_diagnostic_detects_different_geometry_and_link_order(self):
        graph = build_diagram([(2, 2), (8, 3), (3, 7), (9, 8), (5, 9)], (0, 10), routes=True)
        native = rows(graph)
        self.assertTrue(compare(graph, native)["verified"])
        native["cells"][0][2:] = reversed(native["cells"][0][2:])
        native["edges"][0][4] += 1e-5
        native["vertices"].pop()
        result = compare(graph, native)
        self.assertFalse(result["verified"])
        for key in ("cells", "edges", "vertices"):
            self.assertEqual(result[key]["matching"], result[key]["expected"] - 1)

    def test_trace_requires_both_graphs_and_predicted_seed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            args = dict(seed=0, world=64, fraction=.75, attempts=1, mission_fraction=.4,
                        margin=5, grid_spacing=8, route_spacing=15)
            grid = predict_grid(64, 8, .75)
            route = predict_routes(0, world=64, fraction=.75, spacing=15, mission_fraction=.4, margin=5)
            a = rows(build_diagram(grid[1], grid[0]))
            b = rows(build_diagram(route["sites"], route["bounds"], routes=True))
            for name, obj in (("grid", a), ("route", b)):
                (root / (name + "_voronoi.jsonl")).write_text(
                    json.dumps(dict(obj, seed=0, progress=8)) + "\n", encoding="utf-8")
            self.assertTrue(verify(root, **args)["verified"])
            args["seed"] = 1
            self.assertFalse(verify(root, **args)["verified"])
            args["seed"] = 0
            (root / "route_voronoi.jsonl").write_text("", encoding="utf-8")
            self.assertFalse(verify(root, **args)["verified"])
