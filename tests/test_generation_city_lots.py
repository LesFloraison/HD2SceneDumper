"""Independent tests for op 167, the layout handoff and op 183."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from numpy import float32 as F

from generate_layout import level_origins
from generation_city_lots import (_angles, _box, _build, _draw, _obstacles,
                                  _overlaps, _remove_collisions, _spiral)
from generation_factory_routes import _strip, factory_draws
from generation_routes import _Stream
from generation_voronoi import Edge


class CityLots(unittest.TestCase):
    def test_spirals_cover_every_cell_once(self):
        for w, h in ((1, 1), (1, 8), (7, 1), (8, 6), (9, 11), (64, 2), (64, 64)):
            for outward in (False, True):
                points = np.rint(_spiral(w, h, outward)*(w, h)).astype(int)
                self.assertEqual(len(points), w*h)
                self.assertEqual(tuple(points[0]), (w//2, h//2) if outward else (0, 0))
                self.assertEqual(set(map(tuple, points)), {(x, y) for x in range(w) for y in range(h)})
        for size in ((0, 1), (2, 65)):
            with self.assertRaises(ValueError):
                _spiral(*size, False)

    def test_touch_and_overlap(self):
        reference = _box(np.zeros(2, F), F(0), (4, 2))
        tests = [_box(np.array(xy, F), F(yaw), (4, 2)) for xy, yaw in
                 (((4, 0), 0), ((0, 2), 0), ((3.9, 0), 0), ((3.9, 0), 1.57), ((0, 0), .8))]
        axes, boxes = (np.array(rows, F) for rows in zip(*tests))
        np.testing.assert_array_equal(_overlaps(axes, boxes, reference), [0, 0, 1, 0, 1])

    def test_vectorized_rejection_matches_scalar_projection(self):
        rng = np.random.default_rng(113)
        trials = [_box(np.array((x, y), F), F(a), (2, 4))
                  for x, y, a in rng.uniform(-6, 6, size=(127, 3))]
        axes, boxes = (np.array(rows, F) for rows in zip(*trials))
        other = _box(np.array([-.6, 2], F), F(.73), (4, 2))
        keep = np.arange(len(trials)) % 5 != 0
        expected = keep.copy()
        for i, (basis, quad) in enumerate(trials):
            for axis in (*basis, *other[0]):
                a, b = quad@axis, other[1]@axis
                if a.max() <= b.min() or b.max() <= a.min():
                    break
            else:
                expected[i] = False
        _remove_collisions(keep, axes, boxes, boxes.min(1), boxes.max(1), other)
        np.testing.assert_array_equal(keep, expected)

    def test_door_and_building_dimensions(self):
        entry = SimpleNamespace(u8=lambda _: 0)
        point = SimpleNamespace(f32=lambda off: 6 if off == 0 else 1)
        path = SimpleNamespace(array=lambda *_: [point])
        stamp = SimpleNamespace(array=lambda off, _: [entry] if off == 32 else [path])
        cfg = SimpleNamespace(stamps={1: stamp})
        with patch("generation_city_lots.bounds", return_value=(-4, -8, 4, 8)):
            body, door = _obstacles(cfg, [dict(stamp_id="01", x=13, y=8, yaw=0)])
        np.testing.assert_allclose(np.ptp(body[1], axis=0), [8, 16])
        np.testing.assert_allclose(np.ptp(door[1], axis=0), [8, 8])
        np.testing.assert_allclose(door[1].mean(0), [14, 2], atol=.001)

    def test_weight_before_entrance(self):
        choices = [(F(.25), 7, (F(9),)), (F(.75), 8, (F(4), F(5)))]
        rng = _Stream(17)
        actual = [_draw(rng, choices, F(1)) for _ in range(100)]
        reference = _Stream(17)
        expected = [(7, 9) if reference.fraction() <= F(.25) else (8, 4+reference.draw()%2)
                    for _ in range(100)]
        self.assertEqual(expected, actual)
        self.assertEqual((reference.state, reference.draws), (rng.state, rng.draws))

    def test_quota_restores_prefix_and_uses_correct_local_axes(self):
        poly = np.array([(0, 0), (0, 20), (30, 20), (30, 0)], F)
        rec = SimpleNamespace(u64=lambda _: 1)
        group = SimpleNamespace(f32=lambda k: {16: 8, 20: 4, 28: .1, 84: 100}[k])
        zone = SimpleNamespace(u32=lambda k: 3 if k == 0x1a8 else 1)
        config = SimpleNamespace(stamps={1: None})
        points = np.array([[0, 0], [10, 10], [22, 10]], F)
        np.testing.assert_array_equal(_angles(poly, points, True), 0)
        rng, occupied = _Stream(22), []
        choices = [(F(1), rec, (F(0), F(0)))]
        with (patch("generation_city_lots._choices", return_value=(choices, F(1))),
              patch("generation_city_lots._sites", return_value=points),
              patch("generation_city_lots.bounds", return_value=(8, 6, 12, 14))):
            rows = list(_build(poly, F(600), zone, group, F(0), rng, config, occupied, F(10), F(100)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0].x, 10)
        np.testing.assert_array_equal(np.ptp(occupied[0][1], axis=0), [4, 8])
        ref = _Stream(22)
        for _ in range(4):
            ref.draw()
        self.assertEqual((ref.state, ref.draws), (rng.state, rng.draws))

    def test_structured_levels_require_accepted_layout(self):
        cfg = SimpleNamespace(resource_overrides=lambda _: {"level": {3: 300}},
                              selection=lambda _: (SimpleNamespace(u64=lambda _: 6), None, None))
        def stamp(i):
            return dict(stamp_id=f"{i:016x}", pose=[i])
        row = dict(convoy=dict(retry=False), location_stamps=[stamp(1)], road_stamps=[stamp(2)],
                   city_lots=[stamp(3)], wall_stamps=[stamp(4)], terrain_stamps=[],
                   stage="structured_roads", experimental_structured=True)
        with self.assertRaises(ValueError):
            level_origins(cfg, {}, row)
        row["stage"] = "structured_layout"
        levels = level_origins(cfg, {}, row)["levels"]
        self.assertEqual([int(v["hash"], 16) for v in levels], [1, 2, 300, 4, 6])
        self.assertEqual(int(levels[2]["source_hash"], 16), 3)
        row["convoy"]["retry"] = True
        with self.assertRaises(ValueError):
            level_origins(cfg, {}, row)


class FactoryRoutes(unittest.TestCase):
    def test_strip_fades_at_ends_and_skips_boundary(self):
        a, b = np.array([[50, 50], [100, 50]], F)
        surface = np.full((1024, 1024), 7, F)
        edge = Edge((0, 1), (0, 1), (a, b))
        outside = Edge((0, 1), (0, -1), (a, b))
        routes = SimpleNamespace(edges=[edge, edge, outside])
        result, = factory_draws(routes, [12, 0, 12], surface)
        self.assertEqual(result.shape, (9*14, 3, 4))
        np.testing.assert_allclose(result[:, :, 2], 7, atol=1e-6)
        self.assertEqual(result[0, 0, 3], 0)
        self.assertEqual(result[4*14, 0, 3], 1)
        self.assertEqual(result[-1, -1, 3], 0)
        self.assertIsNone(_strip(a, a+F(2), 12, surface))

    def test_strip_minimum_and_shoulder_weights(self):
        a, b = np.array([[50, 50], [100, 50]], F)
        with patch("generation_factory_routes._midpoints", side_effect=[
                np.full(10, value, F) for value in (9, 8, 10)]):
            section = _strip(a, b, 12, None)[4*14:5*14]
        np.testing.assert_array_equal(section[0, :, 2:], [[8, 1]]*3)
        np.testing.assert_array_equal(section[2, 0, 2:], [9, 1])
        np.testing.assert_array_equal(section[4, 0, 2:], [9, .75])
        self.assertEqual(section[6, 0, 3], 0)
