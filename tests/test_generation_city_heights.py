from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from numpy import float32 as F

from generation_city_heights import (_curve, _junctions, _ring, city_draws, city_heights,
                                     fan_height, flatten_passes, location_targets, lot_polygon,
                                     render_city, road_draws, stamp_triangles)
from generation_config import DLRecord
from generation_voronoi import Diagram, Edge


GPU = Path("build/generation_height_zone_gpu.exe")


def region(key=0x91cbd389d8da645d):
    data = bytearray(0x680)
    struct.pack_into("<Q", data, 0, key)
    if key == 0x035dca4e7ccd7b95:
        struct.pack_into("<I", data, 0x678, 2)
    return DLRecord(data, 0, 0, len(data))


def square():
    xy = [(100, 100), (116, 100), (116, 116), (100, 116)]
    edges = [Edge((a, b), (0, -1), (xy[a], xy[b]))
             for a, b in ((0, 1), (2, 1), (2, 3), (3, 0))]
    return Diagram([(108, 108)], xy, edges, [[0, 2, 3, 1]], [[3, 0], [0, 1], [1, 2], [2, 3]])


class CityHeightTests(unittest.TestCase):
    def test_pass_order(self):
        self.assertEqual(flatten_passes(region()), (169, 170, 168))
        self.assertEqual(flatten_passes(region(0x035dca4e7ccd7b95)), (170,))
        self.assertEqual(flatten_passes(region(0x9924738af17b9252)), ())
        with self.assertRaises(ValueError):
            flatten_passes(region(0))

    def test_relief_curve(self):
        data = bytearray(struct.pack("<6f", 2, -1, 4, 3, 10, 6))
        zone = DLRecord(data, 0, 0, len(data))
        self.assertEqual([_curve(zone, 0, F(x)) for x in (0, 3, 4, 6, 12)], [0, 1, 3, 4, 6])
        struct.pack_into("<f", data, 0, 4)
        self.assertEqual(_curve(zone, 0, F(0)), 3)

    def test_junctions(self):
        xy = [(100+x, 100) for x in (0, 2, 4, 6, 11, 13, 15)]
        cells = [(0, 1), (0, 2), (0, 2), (0, 2), (0, 2), (0, -1)]
        edges = [Edge((i, i+1), pair, (xy[i], xy[i+1])) for i, pair in enumerate(cells)]
        incident = [[j for j, e in enumerate(edges) if i in e.vertices] for i in range(len(xy))]
        routes = Diagram([], xy, edges, [], incident)
        # The first two endpoints touch group 1. The next two short roads
        # share the previous average, followed by long, closed and outer edges.
        samples = np.array([5, 6, 4, 8, 9, 1, 2], F)
        with patch("generation_city_heights._midpoints", return_value=samples):
            z = _junctions(routes, [2, 1, 2], [0, 1, 1, 1, 0, 1], None, 5)
        np.testing.assert_array_equal(z, [0, 2, 5, 5, 9, 1, 2])

    def test_ring_winding_and_connections(self):
        routes = square()
        np.testing.assert_array_equal(_ring(routes, 0), [[0, 3], [3, 2], [2, 1], [1, 0]])
        routes.cells[0] = [0, 2]
        with self.assertRaisesRegex(ValueError, "Disconnected"):
            _ring(routes, 0)

    def test_lot_polygon(self):
        poly, area = lot_polygon(square(), 0, [0, 2, 2, 2], 1)
        # The south edge has no road. The other sides each lose two metres.
        self.assertEqual(area, 12*14)
        original = np.array([[102, 100], [102, 114], [114, 114], [114, 100]], F)
        center = np.array([108, 107], F)
        np.testing.assert_array_equal(poly, (original-center)*F(1.00001)+center)
        self.assertEqual(poly.dtype, F)
        blocked, area = lot_polygon(square(), 0, [16]*4, 1)
        self.assertEqual((blocked.shape, area), ((0, 2), 0))

    def test_fan_interpolation(self):
        center = (100, 100, 2, 0)
        a, b = (110, 100, 4, 1), (100, 110, 6, 1)
        fan = np.array([(center, a, a), (center, a, b)], F)
        self.assertEqual(fan_height(fan, (105, 102.5)), 4)
        self.assertEqual(fan_height(fan, (105, 105)), 5)
        self.assertEqual(fan_height(fan, (109, 109)), 2)

    def test_grid_to_draws(self):
        data = bytearray(0x200)
        data[0x170], data[0x1a4], data[0x1a5] = 2, 3, 1
        for i, value in enumerate((2, 4, 6)):
            struct.pack_into("<6f", data, 0x1b8+24*i, 0, value, 1, 1, 2, 0)
        zones = [DLRecord(data, 0, 0, len(data))]
        config = SimpleNamespace(records=lambda k: zones if k == "zone_data" else [],
                                 region=lambda _: region(), stamps={1: None})
        routes = square()
        lot = dict(stamp_id="01", x=108, y=108, yaw=0, city_weight=.75, city_size=[6, 8])
        row = dict(parameters=dict(map_type=2, world=2048), final_cell_types=[1],
                   final_height_groups=[2], route_owners=[0]*4, road_widths=[0]*4, vertex_flags=[6]*4,
                   route_bounds=[(100, 100, 116, 116)], road_segments={},
                   city_lots=[lot, dict(lot, city_weight=0)], terrain_stamps=[{}],
                   location_stamps=[], locations=[])
        quarter = np.full((1024, 1024), 4, F)
        h = city_heights(config, {}, row, routes, routes, quarter)
        np.testing.assert_array_equal(h.parameters[0], [2, 4, 6])
        fan, footprint = city_draws(config, {}, row, routes, h, quarter)
        self.assertEqual(fan.shape, (4, 3, 4))
        np.testing.assert_array_equal(fan[:, :, 2:], np.tile([4, 1], (4, 3, 1)))
        self.assertEqual(footprint.shape, (22, 3, 4))
        self.assertEqual(footprint[..., 0].max(), 116)
        config.region = lambda _: region(0x035dca4e7ccd7b95)
        only, = city_draws(config, {}, row, routes, h, quarter)
        np.testing.assert_array_equal(only, footprint)
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            city_heights(config, {}, dict(row, road_widths=[]), routes, routes, quarter)

    def test_road_surfaces(self):
        xy = [(100, 100), (120, 100)]
        routes = Diagram([(110, 110), (110, 90)], xy, [Edge((0, 1), (0, 1), tuple(xy))],
                         [[0], [0]], [[0], [0]])
        data = bytearray(0x2a8)
        data[0x170] = 2
        for offset, value in ((0x1a0, 30), (0x228, 2), (0x2a4, -.25)):
            struct.pack_into("<f", data, offset, value)
        config = SimpleNamespace(records=lambda _: [DLRecord(data, 0, 0, len(data))])
        h = SimpleNamespace(corners=SimpleNamespace(_nearest=lambda *p: 0), labels=[1],
                            junctions=np.array([2, 6], F), parameters=np.array([[1], [2]], F))
        row = dict(road_widths=[6], vertex_flags=[6, 6])
        first, last, road = road_draws(config, row, routes, h)
        self.assertEqual((len(first), len(last), len(road)), (60, 60, 10))
        np.testing.assert_array_equal(first[0, 0], [100, 100, 4, 1])
        np.testing.assert_array_equal(first[0, 1], [104, 100, 4, 1])
        np.testing.assert_array_equal(first[1, 1], [108, 100, 4, 0])
        np.testing.assert_array_equal(road[0], [[103, 103, 4, 1], [117, 103, 4, 1], [103, 97, 4, 1]])
        np.testing.assert_array_equal(road[2, 0], [103, 104, 4.25, 1])
        np.testing.assert_array_equal(road[6, 0], [103, 105, 4.25, 0])
        np.testing.assert_array_equal(road[8, 2], [103, 94, 4.25, 0])
        blocked = dict(row, vertex_flags=[6, 4])
        remaining, = road_draws(config, blocked, routes, h)
        self.assertEqual(remaining[0, 0, 2], 1)
        merged = dict(row, road_widths=[20])
        self.assertEqual(len(list(road_draws(config, merged, routes, h))), 2)
        self.assertEqual(list(road_draws(config, dict(row, road_widths=[0]), routes, h)), [])

    def test_location_assignment(self):
        routes = square()
        routes.sites *= 2
        routes.cells *= 2
        def fan(z):
            return np.array([[(108, 108, z, 1), (100, 100, z, 1), (116, 100, z, 1)]], F)
        h = SimpleNamespace(regions={0: fan(3), 1: fan(5)})
        row = dict(road_segments={}, route_bounds=[(100, 100, 116, 116)]*2,
                   location_stamps=[dict(x=108, y=108), dict(x=130, y=110)])
        quarter = np.full((16, 16), 8, F)
        config = SimpleNamespace(region=lambda _: region())
        self.assertEqual(location_targets(config, {}, row, routes, h, quarter), {0: 5})
        config.region = lambda _: region(0x035dca4e7ccd7b95)
        self.assertEqual(location_targets(config, {}, row, routes, h, quarter), {0: 8})

    def test_rounded_stamp(self):
        pose = dict(x=0, y=0, yaw=0, city_size=[6, 8])
        tri = stamp_triangles(pose, None, 10, .75, 2, 3)
        self.assertEqual(tri.shape, (22, 3, 4))
        np.testing.assert_array_equal(tri[:, :, 2], 10)
        np.testing.assert_array_equal(tri[:2, :, 3], .75)
        np.testing.assert_array_equal(tri[10, 0, :2], [-4, -3])
        # One third along the chord, projected to the radius of two.
        np.testing.assert_allclose(tri[10, 2, :2], [-4, -3]+np.array([-4, -2])/np.sqrt(5))
        np.testing.assert_array_equal(tri[10, 2], tri[11, 1])
        np.testing.assert_array_equal(tri[10:, :, 3], np.tile([.75, 0, 0], (12, 1)))
        plain = stamp_triangles(pose, None, 10, .75, 0, 3)
        np.testing.assert_array_equal(plain, tri[:2])
        with patch("generation_city_heights.bounds", return_value=(-3, -4, 5, 2)) as fallback:
            default = stamp_triangles(dict(pose, city_size=[0, 99]), None, 10, .75, 2, 3)
            fallback.assert_called_once_with(None, 0, 0, 0)
            np.testing.assert_array_equal(default, tri)

    def test_render_inputs(self):
        base = np.zeros((4, 4), F)
        self.assertFalse(np.shares_memory(render_city(base, [], None), base))
        with self.assertRaisesRegex(ValueError, "base surface"):
            render_city(base[:2], [], None)
        for invalid in (np.zeros((1, 3, 3), F), np.full((1, 3, 4), np.nan, F)):
            with self.assertRaisesRegex(ValueError, "draw geometry"):
                render_city(base, [invalid], None)

    @unittest.skipUnless(GPU.is_file(), "Optional D3D11 helper")
    def test_city_blending(self):
        base = np.full((64, 64), 2, F)
        pose = dict(x=1024, y=1024, yaw=0, city_size=[128, 256])
        top = stamp_triangles(pose, None, 10, .75, 8, 20)
        lower = stamp_triangles(pose, None, 10, .25, 8, 20)
        first = render_city(base, [top], GPU)
        second = render_city(base, [lower], GPU)
        self.assertEqual(np.count_nonzero(first != base), 32)
        self.assertEqual(first[32, 32], 8.75)
        self.assertEqual(second[32, 32], 3.25)
        lower[:, :, 2] = 2
        both = render_city(base, [top, lower], GPU)
        self.assertEqual(both[32, 32], 8.75*.84375 + 2*.15625)
