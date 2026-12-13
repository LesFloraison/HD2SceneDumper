import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from generation_city_stamps import _choose, _order, city_stamps
from generation_city_walls import _elevation, city_walls, wall_stamps
from generation_config import DLRecord, GenerationConfig
from generation_locations import Random
from generation_math import F
from generation_passes import pass_seed
from generation_stamps import Stamp
from generation_voronoi import Diagram, Edge


DATA = Path(__file__).resolve().parents[1] / "build/independent-config"


def _config(*, endpoints=True):
    raw = bytearray(0x410)
    raw[0x170] = 2
    struct.pack_into("<I", raw, 0x230, 1)
    struct.pack_into("<QI", raw, 0x10, 0x338, 1)
    struct.pack_into("<QI", raw, 0x338, 0x3a8, 1)
    raw[0x338+0x24] = 2
    struct.pack_into("<Q", raw, 0x3a8+8, 5)
    struct.pack_into("<f", raw, 0x3a8+0x54, 1.)
    struct.pack_into("<H", raw, 0x3a8+0x60, 0x3fc | (2 if endpoints else 0))
    zones = [DLRecord(bytes(r), 0, 0, len(r)) for r in (raw, bytes(len(raw)))]
    settings = bytearray(0x64)
    settings[0x60] = 1
    stamp = bytearray(0x84)
    stamp[0x60] = 7
    struct.pack_into("<QI", stamp, 0, 0x70, 1)
    struct.pack_into("<3f", stamp, 0x70, 0., 0., 2.)
    records = dict(zone_data=zones, generation_settings=[DLRecord(settings, 0, 0, len(settings))])
    return SimpleNamespace(records=records.__getitem__, stamps={5: DLRecord(stamp, 0, 0, len(stamp))},
                           parameters=lambda _: dict(map_type=2, world=100., mission_fraction=1.))


def _factory():
    raw = bytearray(0x900)
    raw[0x170] = 2
    struct.pack_into("<QI", raw, 0x10, 0x400, 1)
    struct.pack_into("<QI", raw, 0x400, 0x500, 6)
    struct.pack_into("<H", raw, 0x424, 0x400)
    struct.pack_into("<ff", raw, 0x2c0, 16., 10.)
    struct.pack_into("<f", raw, 0x348, 8.)
    struct.pack_into("<If", raw, 0x35c, 1, 5.)
    template = _config().stamps[5]
    stamps = {}
    for i, (offset, length) in enumerate(((0x2c8, 10.), (0x2d8, 20.), (0x2e8, 6.),
                                          (0x308, 2.), (0x318, 2.), (0x328, 40.))):
        stamp_id = i+1
        stamps[stamp_id] = template
        struct.pack_into("<Q", raw, 0x508+i*104, stamp_id)
        struct.pack_into("<QI", raw, offset, 0x800+i*16, 1)
        struct.pack_into("<Qf", raw, 0x800+i*16, stamp_id, length)
    struct.pack_into("<QI", raw, 0x368, 0x880, 1)
    struct.pack_into("<ff", raw, 0x880, 40., 80.)
    zones = [DLRecord(data, 0, 0, len(data)) for data in (raw, bytes(len(raw)))]
    return SimpleNamespace(records={"zone_data": zones}.__getitem__, stamps=stamps)


class CityStampsTests(unittest.TestCase):
    def test_shuffle_consumes_final_draw_and_uses_full_u32(self):
        draws = iter((0xffffffff00000000, 0x8000000000000000, 0))
        rng = SimpleNamespace(index=lambda n: n-1, draw=draws.__next__)
        self.assertEqual(_order(rng, 3), [2, 0, 1])
        self.assertIsNone(next(draws, None))

    def test_strict_draw_skips_zero_weight_and_retries_upper_bound(self):
        options = [SimpleNamespace(weight=F(i)) for i in (0, 1, 1)]
        rng = SimpleNamespace(fraction=iter([0., .5, 1.]).__next__)
        self.assertIs(_choose(rng, options), options[1])
        self.assertIs(_choose(rng, options), options[2])
        self.assertIsNone(_choose(rng, options))

    @staticmethod
    def _street(width=4., *, endpoints=True, sides=(1, 1), occupied=()):
        points = [(20., 50.), (80., 50.)]
        routes = Diagram([(50., 25.), (50., 75.)], points,
                         [Edge((0, 1), (0, 1), tuple(points))], [[0], [0]], [[0], [0]])
        return city_stamps(_config(endpoints=endpoints), dict(difficulty=6), 7, routes,
                           dict(cells=sides), dict(widths=[width]), occupied=occupied)

    def test_narrow_or_mixed_edges_consume_no_street_draws(self):
        initial = pass_seed(7, "place_city_road_stamps")
        self.assertEqual(self._street(1.), ([], initial))
        self.assertEqual(self._street(sides=(1, 2)), ([], initial))
        self.assertEqual(self._street(sides=(2, 1)), ([], initial))

    def test_endpoint_retry_and_occupied_road(self):
        rng = Random(7, "place_city_road_stamps")
        for _ in range(12):  # one count, one shuffle and ten failed endpoint choices
            rng.draw()
        self.assertEqual(self._street(endpoints=False), ([], rng.state))
        stamps, state = self._street()
        self.assertEqual(len(stamps), 1)
        self.assertEqual(stamps[0].stamp_id, 5)
        self.assertEqual(stamps[0].y, 50.)
        self.assertTrue(20 <= stamps[0].x <= 80)
        rng = Random(7, "place_city_road_stamps")
        for _ in range(5):
            rng.draw()
        self.assertEqual(state, rng.state)
        blocked = [Stamp(5, x, 50., 0., (x-2, 48., x+2, 52.)) for x in range(20, 81, 4)]
        self.assertEqual(self._street(occupied=blocked)[0], [])

    def test_wall_boundaries_need_an_active_mixed_edge(self):
        vertices = [(50., 10.), (50., 50.), (50., 90.)]
        edges = [Edge((a, b), sides, (vertices[a], vertices[b]))
                 for a, b, sides in ((0, 1, (0, 1)), (1, 2, (1, 0)), (2, 0, (1, -1)),
                                     (0, 1, (0, -1)), (1, 2, (0, 1)))]
        graph = Diagram([(25., 50.), (75., 50.)], vertices, edges, [[], []], [[], [], []])
        roads = dict(flags=[0, 0, 0, 0, 3], widths=[0., 0., 0., 12., 12.])
        result = city_walls(_config(), dict(mission_kind=1), graph, dict(cells=[1, 2]), roads)
        self.assertEqual(result["classes"], [1, 1, 3, 2, 0])
        self.assertEqual(result["junctions"], [dict(first=1, second=0, vertex=1)])
        self.assertFalse(result["complete"])
        json.dumps(result, allow_nan=False)
        for kind, cells in ((1, [1, 1]), (2, [1, 2])):
            result = city_walls(_config(), dict(mission_kind=kind), graph, dict(cells=cells), roads)
            self.assertTrue(result["complete"])
            self.assertEqual(result["boundaries"], [])

    @staticmethod
    def _walls(width, *, occupied=(), kind=1, quarter=None):
        vertices = [(1024., 900.), (1024., 1024.), (1024., 1148.)]
        edges = [Edge((i, i+1), (0, 1), (vertices[i], vertices[i+1])) for i in (0, 1)]
        edges.append(Edge((2, 0), (0, -1), (vertices[2], vertices[0])))
        graph = Diagram([(900., 1024.), (1148., 1024.)], vertices, edges, [[0, 1, 2], [0, 1]],
                        [[0, 2], [0, 1], [1, 2]])
        parameters = dict(world=2048., mission_fraction=.5, margin=40.)
        if quarter is None:
            quarter = np.full((1024, 1024), 8., F)
        return wall_stamps(_factory(), dict(mission_kind=kind), graph, dict(cells=[1, 2]),
                           dict(flags=[0, 0, 0], widths=[width, width, 0.]), parameters=parameters,
                           quarter=quarter, occupied=occupied)

    def test_walls_register_posts_once_and_use_four_height_mixes(self):
        stamps, plan = self._walls(4.)
        self.assertTrue(plan["complete"])
        self.assertEqual(plan["counts"]["posts"], 3)
        self.assertEqual(plan["counts"]["gates"], 0)
        self.assertEqual({s.offset for s in stamps if s.stamp_id == 3}, {8.})
        self.assertEqual({s.offset for s in stamps if s.stamp_id != 3}, {7.5})
        self.assertEqual(len(stamps), sum(plan["counts"].values()))
        self.assertEqual(self._walls(12., kind=2)[0], [])
        json.dumps([plan, [s.record(2048) for s in stamps]], allow_nan=False)

    def test_supplemental_gate_requires_wide_mixed_edge_and_two_posts(self):
        stamps, plan = self._walls(5.)
        self.assertEqual(plan["counts"]["gates"], 1)
        self.assertEqual(plan["gate_candidates"], [])
        self.assertEqual(len(plan["supplemental_gates"]), 1)
        self.assertEqual(plan["counts"]["posts"], 5)
        gate, = [s for s in stamps if s.stamp_id == 2]
        self.assertEqual(gate.offset, 8.)
        distances = sorted(np.hypot(s.x-gate.x, s.y-gate.y) for s in stamps if s.stamp_id == 3)
        np.testing.assert_allclose(distances[:2], [13., 13.], atol=.0001)
        self.assertEqual(len(stamps), sum(plan["counts"].values()))

    def test_occupied_stamps_disallow_attachments_but_keep_wall(self):
        stamps, plan = self._walls(4.)
        self.assertGreater(plan["counts"]["attachments"], 0)
        occupied = [dict(stamp_id="0000000000000001", x=1024., y=y, yaw=0.) for y in range(900, 1149, 2)]
        rerun, blocked = self._walls(4., occupied=occupied)
        self.assertEqual(blocked["counts"]["attachments"], 0)
        self.assertEqual(blocked["counts"]["posts"], plan["counts"]["posts"])
        self.assertGreater(len(rerun), len(stamps))

    def test_slopes_add_posts_before_section_layout(self):
        quarter = np.broadcast_to(np.arange(1024, dtype=F)[:, None], (1024, 1024))
        stamps, plan = self._walls(4., quarter=quarter)
        self.assertGreater(plan["counts"]["posts"], 3)
        self.assertTrue(all(np.isfinite(s.offset) for s in stamps))

    def test_wall_height_ignores_samples_outside_map(self):
        quarter = np.full((1024, 1024), 8., F)
        self.assertEqual(_elevation(quarter, (0., 0.)), 8.)
        self.assertEqual(_elevation(quarter, (2047., 2047.)), 8.)
        self.assertEqual(_elevation(quarter, (-1., 1.)), 0.)

    @unittest.skipUnless((DATA / "mission_rules.json").is_file() and
                         (DATA / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_static_factory_wall_ids_are_configured_templates(self):
        from generate_layout import structured_attempt
        from generation_seed import derive_fields
        config = GenerationConfig(DATA / "data")
        fields = derive_fields(dict(planet_settings=3621417917, difficulty=7, operation_seed=1,
                                    mission_index=1, mission_id=0x4e931a5a, flag_c5=0, effect_ids=[]),
                               config=config)
        row, _, graph, areas, _, _ = structured_attempt(config, fields)
        roads = dict(flags=row["road_flags"], widths=row["road_widths"])
        stamps, plan = wall_stamps(config, fields, graph, areas, roads, parameters=row["parameters"],
                                   quarter=np.full((1024, 1024), 8., F),
                                   occupied=row["location_stamps"]+row["road_stamps"])
        self.assertTrue(plan["complete"])
        self.assertEqual(len(plan["boundaries"]), 19)
        self.assertEqual(len(plan["junctions"]), 18)
        self.assertEqual(plan["counts"]["gates"], 3)
        self.assertEqual(len(stamps), sum(plan["counts"].values()))
        self.assertTrue(all(s.stamp_id in config.stamps for s in stamps))
        json.dumps([plan, [s.record(2048) for s in stamps]], allow_nan=False)


if __name__ == "__main__":
    unittest.main()
