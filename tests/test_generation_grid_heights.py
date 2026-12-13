import struct
from types import SimpleNamespace
import unittest

import numpy as np

from generation_config import DLRecord
from generation_grid_heights import _reference_cells, corner_fields, layout_routes
from generation_terrain import _terrain_region
from generation_voronoi import Diagram, Edge
from generation_voronoi_heights import _multipliers


class GridHeightTests(unittest.TestCase):
    def test_final_site_diagram(self):
        params = dict(world=2048, fraction=680/1024)
        sites = [[600, 600], [700, 600], [700, 700], [900, 850]]
        diagram = layout_routes(dict(route_sites=sites), params)
        self.assertCountEqual(diagram.sites, list(map(tuple, sites)))
        k = diagram.edges[0].vertices[0]
        row = dict(route_sites=sites, crossing_vertices=[[k, 550., 590.]])
        patched = layout_routes(row, params)
        self.assertEqual(patched.vertices[k], (550., 590.))
        self.assertEqual(patched.edges[0].points[0], patched.vertices[k])

    def test_reference_order(self):
        for groups, seed, expected, primary in (
                ([2, 1, 2, 3, 1], None, [1, 4], True),
                ([3, 2, 2, 3, 4], None, [1, 2], False),
                ([3, 4, 3, 3, 4], 0, [2], False),
                ([3, 4, 3, 3, 4], 1, [0], False)):
            cells, low = _reference_cells(np.asarray(groups), seed)
            np.testing.assert_array_equal(cells, expected)
            self.assertIs(low, primary)
        with self.assertRaisesRegex(ValueError, "seed"):
            _reference_cells(np.asarray([3, 4]), None)

    def test_no_low_cell(self):
        # One 32 m route square, with a grid sample at its centre.
        xy = [(0, 0), (32, 0), (32, 32), (0, 32)]
        edges = [Edge((i, j), (0, -1), (xy[i], xy[j]))
                 for i, j in ((0, 1), (1, 2), (2, 3), (3, 0))]
        routes = Diagram([(16, 16)], xy, edges, [[0, 1, 2, 3]], [])
        grid = SimpleNamespace(vertices=[(16, 16)])
        data = bytearray(0x44)
        struct.pack_into("<f", data, 0x24, 24)
        struct.pack_into("<3f", data, 0x38, 32, 32, 4)
        stamp = struct.pack("<QIIQQ4fI", 32, 1, 0, 0, 0, 0, 0, 4, 1, 1)
        config = SimpleNamespace(parameters=lambda _: dict(world=2048, map_type=0),
                                 region=lambda _: DLRecord(data, 0, 0, len(data)),
                                 stamps={1: DLRecord(stamp, 0, 0, 32)})
        row = dict(seed=42, final_height_groups=[2], route_owners=[0], location_stamps=[], locations=[])

        def sample():
            heights, _ = corner_fields(config, {}, row, grid=grid, routes=routes)
            return heights[0]

        # The group 2 reference uses all 16 m to the edge, without a 4 m margin.
        self.assertEqual(sample(), 12)
        row["locations"] = [dict(x=16, y=16, stamp_id="01")]
        self.assertAlmostEqual(sample(), -12, delta=.03)
        row["final_height_groups"] = [3]
        self.assertAlmostEqual(sample(), 12, delta=.001)
        row["final_height_groups"] = [1]
        self.assertEqual(sample(), 0)

    def test_region_bindings(self):
        data = bytearray(0x123c+28*16)
        struct.pack_into("<IIf", data, 0x238, 7, 51, 1.)
        struct.pack_into("<IIf", data, 0x238 + 68, 4, 50, .5)
        struct.pack_into("<7I", data, 0x123c, 4, 0, 7, 50, 2, 14, 0)
        variant = SimpleNamespace(text=lambda _: "alternate", u32=lambda _: 63, u8=lambda _: 0)
        region = DLRecord(data, 0, 0, len(data))
        zone = SimpleNamespace(u8=lambda _: 0)
        mode = SimpleNamespace(u8=lambda _: 0)
        config = SimpleNamespace(selection=lambda _: (variant, region, mode), records=lambda _: [zone]*51)
        fields = dict(race=2)
        row = dict(convoy=dict(retry=False), final_cell_types=[51, 50], final_subregion_ids=[7, 4],
                   parameters=dict(world=2048, map_type=0, region_name="alternate", region_id=63))
        self.assertIs(_terrain_region(config, fields, row, [51, 50]), region)
        changed = dict(row, final_cell_types=[50, 50])
        self.assertIs(_terrain_region(config, dict(race=3), changed, [50]), region)
        self.assertEqual(_multipliers(region, dict(race=3), dict(ids=[7, 4])), {7: .5, 4: .5})
        self.assertEqual(_multipliers(region, fields, dict(ids=[7, 4])), {7: 1., 4: .5})
        with self.assertRaisesRegex(ValueError, "palette"):
            _terrain_region(config, fields, row, [53])
        with self.assertRaisesRegex(ValueError, "binding"):
            _terrain_region(config, fields, changed, [50])
        zone.u8 = lambda _: 2
        with self.assertRaisesRegex(ValueError, "City zone"):
            _terrain_region(config, fields, row, [50, 51])
        zone.u8 = lambda _: 0
        variant.u8 = lambda _: 1
        with self.assertRaisesRegex(ValueError, "Water replacement"):
            _terrain_region(config, fields, row, [50, 51])
        variant.u8 = lambda _: 0
        data[0x678] = 2
        with self.assertRaisesRegex(ValueError, "levelling"):
            _terrain_region(config, fields, row, [50, 51])
