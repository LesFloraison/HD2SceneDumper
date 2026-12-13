from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from generate_layout import structured_routes
from generation_city_routes import _intersects, _outline_contacts, modify_city_routes
from generation_config import DLRecord, GenerationConfig
from generation_grid_heights import layout_routes
from generation_locations import Location
from generation_seed import derive_fields
from generation_voronoi import Edge


class CityRoutes(unittest.TestCase):
    def test_line_and_rounded_end_checks(self):
        a, b, c, d = np.array([(0, 0), (1, 0), (1, 1), (2, 0)], np.float32)
        self.assertTrue(_intersects(a, b, b, c))
        self.assertFalse(_intersects(a, b, b, d))
        self.assertFalse(_intersects(b, c, a, a))
        box = np.array([(0, 0), (0, 5), (5, 5), (5, 0)], np.float32)
        starts = np.array([(-1, -1), (-1, -1.1), (-1, 2), (2, 2)], np.float32)
        np.testing.assert_array_equal(_outline_contacts(box, starts, starts + [8, 0]),
                                      [True, False, True, True])

    def test_mission_overlap_and_zero_width_factory_boundary(self):
        raw = struct.pack("<QI4x16x3f8x", 32, 1, 0., 0., 2.)
        stamp = DLRecord(raw, 0, 0, len(raw))
        zones = [SimpleNamespace(f32=lambda _: 0.), SimpleNamespace(f32=lambda _: 12.)]
        config = SimpleNamespace(stamps={1: stamp}, records=lambda _: zones,
                                 parameters=lambda _: dict(map_type=2),
                                 region=lambda _: SimpleNamespace(u8=lambda _: 2))
        loc = Location(1, 0, 0, 0., 0., 7, 1, 2, 1, 0.)
        vertices = [(-20., 0.), (0., 0.), (20., 0.), (40., 0.)]
        routes = SimpleNamespace(vertices=vertices,
                                 edges=[Edge((a, b), cells, (vertices[a], vertices[b]))
                                        for a, b, cells in [(0, 1, (0, 1)), (2, 3, (0, 2)),
                                                            (2, 3, (0, -1))]])
        result = modify_city_routes(config, {}, routes, dict(cells=[1, 2, 1]), [loc],
                                    [0x104]*3, [12.]*3)
        self.assertEqual(result["flags"], [4, 0x104, 0x104])
        self.assertEqual(result["widths"], [0., 0., 12.])
        self.assertEqual(result["vertex_flags"], [6, 4, 6, 6])

    @unittest.skipUnless(Path("build/independent-config/mission_rules.json").is_file()
                         and Path("build/independent-config/inputs.json").is_file(),
                         "Requires local static mission and level data")
    def test_factory_input_produces_rebuildable_partial_graph(self):
        cfg = GenerationConfig("build/independent-config/data")
        fields = derive_fields(dict(planet_settings=3621417917, operation_seed=1, mission_index=1,
                                    difficulty=7, mission_id=0x4e931a5a, flag_c5=0, effect_ids=[]), config=cfg)
        row = structured_routes(cfg, fields)
        self.assertFalse(row["complete"])
        self.assertNotIn("convoy", row)
        graph = layout_routes(row, row["parameters"])
        self.assertEqual(len(graph.edges), len(row["road_widths"]))
        self.assertEqual(len(graph.vertices), len(row["vertex_flags"]))
        self.assertTrue({0., 12.}.issubset(row["road_widths"]))
        for i, path in row["road_segments"].items():
            self.assertEqual((path[0], path[-1]), graph.edges[i].points)
        self.assertEqual(len(graph.cells), len(row["height_sites"]))
        for sites, z in zip(row["height_sites"], row["height_values"], strict=True):
            self.assertEqual(len(sites), len(z))
            self.assertTrue(np.isfinite(z).all())


if __name__ == "__main__":
    unittest.main()
