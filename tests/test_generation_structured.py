import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generate_layout import attempts
from generation_border import _zone_rule
from generation_city_placement import _footprint, _overlap, RoadsideLots, spread_cities
from generation_config import DLRecord, GenerationConfig, _structured_distance
from generation_finalize_routes import finalize_structured
from generation_locations import Location
from generation_seed import derive_fields
from generation_passes import pass_seed
from generation_structured import _pattern, _trim_neighbors, initial_layout, placement_layout, rebuild_nature
from generation_voronoi import Diagram, Edge, build_diagram


DATA = Path(__file__).resolve().parents[1] / "build/independent-config"


class StructuredTests(unittest.TestCase):
    def test_pattern_uses_axis_reflections_then_translation(self):
        raw = bytearray(0x1c0)
        struct.pack_into("<QI", raw, 0x160, 0x1a0, 1)
        struct.pack_into("<QI", raw, 0x1a8, 0x1b8, 1)
        struct.pack_into("<2f", raw, 0x1b8, 1034., 1044.)
        settings = DLRecord(raw, 0, 0, len(raw))
        region = SimpleNamespace(u8=lambda _: 2, f32=lambda _: 1.)
        draws = iter([0, 0x7fffffff, 0x80000000])
        fractions = iter([0., .75, .25])
        rng = SimpleNamespace(draw=draws.__next__, fraction=fractions.__next__)
        self.assertEqual(_pattern(settings, region, 1, rng, (0., 2048., 1024.)),
                         (0, [(1084., 954.)]))
        with self.assertRaisesRegex(ValueError, "Missing structured route"):
            _pattern(settings, region, 2, rng, (0., 2048., 1024.))

    def test_distance_rejects_inconsistent_difficulty_projection(self):
        region = SimpleNamespace(u8=lambda _: 2)
        row = SimpleNamespace(f32=lambda _: .75)
        self.assertAlmostEqual(_structured_distance(region, row, 3), .8)
        with self.assertRaisesRegex(ValueError, "matching build"):
            _structured_distance(region, row, 1)

    def test_extended_pattern_distance_scales_the_last_triplet(self):
        raw = bytearray(0x10c)
        struct.pack_into("<4f", raw, 0xf0, 2, 2, 1.7, 2)
        row = DLRecord(raw, 0, 0, len(raw))
        for kind, expected in enumerate((1.7, 1.7, 1.8)):
            region = SimpleNamespace(u8=lambda _: kind)
            self.assertAlmostEqual(_structured_distance(region, row, 11), expected)
        struct.pack_into("<f", raw, 0xf4, 1)
        with self.assertRaisesRegex(ValueError, "extended difficulty"):
            _structured_distance(region, row, 11)

    def test_static_pattern_projection_fingerprint(self):
        from generation_mission_rules import structured_distances
        raw = struct.pack("<30f", .65, .65, .7, .7, .7, .75, .75, .75, .8, .8, .8, .85,
                          *([.85, .85, .9]*6))
        rows = structured_distances(raw)
        self.assertEqual(len(rows), 10)
        self.assertAlmostEqual(rows[2][2], .8)
        with self.assertRaisesRegex(ValueError, "distance table"):
            structured_distances(raw[:-1])

    def test_rebuild_removes_new_neighbors_exposed_by_previous_removals(self):
        donors = {(x, 30.): 0 for x in (10., 20., 30., 40., 50.)}
        fixed = {(10., 30.), (50., 30.)}
        result = _trim_neighbors((0., 60., 30.), donors, fixed, {(10., 30.)})
        self.assertEqual(set(result.sites), fixed)

    def test_pattern_only_does_not_schedule_rebuild(self):
        config = SimpleNamespace(region=lambda _: SimpleNamespace(u64=lambda _: 0x9924738af17b9252))
        routes, forced = object(), object()
        self.assertEqual(rebuild_nature(config, {}, 17, routes, forced), (routes, forced, None))

    @staticmethod
    def _stamp():
        raw = struct.pack("<QI4x16x3f8x", 32, 1, 0., 0., 2.)
        return DLRecord(raw, 0, 0, len(raw))

    def test_city_spacing_uses_oriented_bounds_after_radius_check(self):
        stamp = self._stamp()
        first = _footprint(stamp, (0., 0., 0.))
        self.assertTrue(_overlap(first, _footprint(stamp, (3., 0., 0.))))
        self.assertFalse(_overlap(first, _footprint(stamp, (4., 0., 0.))))

    def test_faction_override_skips_conditional_campaign_rule(self):
        raw = bytearray(0x1400)
        for i, key in enumerate((11, 12, 13)):
            struct.pack_into("<I", raw, 0x238+68*i, key)
        for i, (replacement, condition) in enumerate(((12, 9), (13, 14))):
            struct.pack_into("<7I", raw, 0x123c+28*i, replacement, 0, 11, 0, 1, condition, i)
        region = DLRecord(raw, 0, 0, len(raw))
        self.assertEqual(_zone_rule(region, 11, 2).u32(0), 13)
        self.assertEqual(_zone_rule(region, 11, 3).u32(0), 11)

    def test_roadside_lot_reserves_existing_and_insets_by_half_size_plus_two(self):
        graph = build_diagram([(25., 50.), (75., 50.)], (0., 100.), routes=True)
        lots = RoadsideLots(graph, [SimpleNamespace(x=25., y=50.)], 50., 50.)
        self.assertEqual(lots.used, {0})
        cell, (x, y, _) = lots.find((53., 50.), 1, self._stamp())
        self.assertEqual((cell, x, y), (1, 54., 50.))
        lots.used.add(cell)
        self.assertIsNone(lots.find((53., 50.), 1, self._stamp()))

    def test_city_spread_reserves_frozen_then_relaxes_preferred_zone(self):
        raw = bytearray(0x254)
        raw[0] = 1
        rules = DLRecord(raw, 0, 0, len(raw))
        config = SimpleNamespace(stamps={1: self._stamp()},
                                 parameters=lambda _: dict(map_type=2, world=100, mission_fraction=1),
                                 region=lambda _: SimpleNamespace(inline=lambda *_: rules))
        template = SimpleNamespace(u32=lambda _: 7, u16=lambda _: 0)
        graph = build_diagram([(30., 50.), (70., 50.)], (0., 100.), routes=True)
        locations = [Location(1, 0, 0, 30., 50., 7, 1, mask, 1, 0.) for mask in (0, 2)]
        with patch("generation_city_placement.variant", return_value=template):
            result, assigned = spread_cities(config, {}, graph, {"ids": [7, 8]}, locations)
        self.assertEqual(assigned, {0: 1, 1: 0})
        self.assertEqual((result[0].x, result[0].y, result[0].flags), (70., 50., 2))
        self.assertEqual(locations[0].flags, 0)
        self.assertIs(result[1], locations[1])

    def test_city_merge_keeps_edge_slots_and_excludes_collapsed_cell_links(self):
        pts = [(20., 10.), (23., 10.), (33., 10.)]
        edges = [Edge((i, i+1), (0, 1), (pts[i], pts[i+1])) for i in range(2)]
        before = Diagram([(20., 20.), (20., 0.)], pts, edges, [[0, 1], [0, 1]], [[0], [0, 1], [1]])
        after, collapsed = finalize_structured(before, 2048.)
        self.assertEqual(collapsed, [0])
        self.assertEqual(after.vertices, [(21.5, 10.), (33., 10.)])
        self.assertEqual(after.edges[0].vertices, (0, 0))
        self.assertEqual(after.vertex_edges, [[0, 1], [1]])
        self.assertEqual(after.cells, [[1], [1]])
        self.assertEqual(before.cells, [[0, 1], [0, 1]])

    @unittest.skipUnless((DATA / "mission_rules.json").is_file() and
                         (DATA / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_factory_blitz_uses_map_maximum_on_retries(self):
        from generation_mission_rules import MISSION_MODIFIERS_SHA256, STRUCTURED_DISTANCES_SHA256
        config = GenerationConfig(DATA / "data")
        recipe = json.loads((DATA.parents[1] / "examples/structured/cyberstan_blitz.json").read_bytes())
        fields = derive_fields(recipe, config=config)
        self.assertEqual(fields["mission_kind"], 6)
        for retry in (0, 1, 5, 10, 11):
            params = config.parameters(fields, restarts=retry)
            self.assertAlmostEqual(params["mission_fraction"], .38 * .90 * .85)
            self.assertEqual(params["mission_modifiers_sha256"],
                             MISSION_MODIFIERS_SHA256 if config.mission_modifiers else None)
            self.assertEqual(params["structured_distances_sha256"],
                             STRUCTURED_DISTANCES_SHA256 if config.structured_distances else None)
        legacy = GenerationConfig(DATA / "data")
        legacy.mission_modifiers = legacy.structured_distances = None
        self.assertEqual(legacy.parameters(fields, restarts=10)["mission_fraction"], params["mission_fraction"])

    @unittest.skipUnless((DATA / "mission_rules.json").is_file() and
                         (DATA / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_static_city_and_factory_inputs_stop_before_final_placement(self):
        # Consistency checks on pre-placement inputs, without a native reference.
        config = GenerationConfig(DATA / "data")
        for planet, mid, region, count in (
                (897386910, 0x3428204C, 3, 96),
                (897386910, 0x01C642AD, 3, 96),
                (897386910, 0x82C43222, 3, 96),
                (3621417917, 0x4E931A5A, 5, 89),
                (3621417917, 0x3BC712DA, 5, 80)):
            with self.subTest(mid=hex(mid)):
                fields = derive_fields(dict(planet_settings=planet, difficulty=7, operation_seed=1,
                                            mission_index=1, mission_id=mid, flag_c5=0, effect_ids=[]),
                                       config=config)
                result = initial_layout(config, fields)
                self.assertEqual(result["stage"], "structured_initial")
                self.assertEqual(len(result["route_sites"]), count)
                self.assertFalse(result["routes"]["finalized"])
                self.assertEqual({loc["subregion"] for loc in result["initial"]}, {region})
                members = [i for g in result["clusters"] for i in g["members"]]
                self.assertEqual(sorted(members), list(range(len(result["initial"]))))
                forced = result["forced_zones"]
                state = pass_seed(fields["mission_seed"], "revoronoi")
                if region == 3:
                    self.assertIsNone(forced)
                    self.assertEqual(result["placement_sites"], result["route_sites"])
                    self.assertEqual(result["revoronoi_state"], state)
                else:
                    self.assertEqual(len(forced["ids"]), count)
                    expected = {8} if fields["mission_kind"] == 6 else {7, 8, 9, 10}
                    self.assertEqual(set(forced["ids"]), expected)
                    if fields["mission_kind"] == 6:
                        self.assertEqual(result["placement_sites"], result["route_sites"])
                        self.assertEqual(result["revoronoi_state"], state)
                    else:
                        self.assertNotEqual(result["revoronoi_state"], state)
                        self._check_factory_rebuild(result)
                with self.assertRaisesRegex(ValueError, "Structured maps"):
                    next(attempts(config, fields))

    def _check_factory_rebuild(self, result):
        bounds = result["routes"]["bounds"]
        old = build_diagram(result["route_sites"], bounds, routes=True)
        new = build_diagram(result["placement_sites"], bounds, routes=True)
        self.assertEqual(len(new.sites), 208)
        fixed = {i for i, z in enumerate(result["forced_zones"]["ids"]) if z != 10}
        ring = {j for i in fixed for j in old.neighbors(i)}
        preserved = {old.sites[i] for i in fixed | ring}
        self.assertEqual(set(old.sites) & set(new.sites), preserved)
        for i in fixed:
            k = new.sites.index(old.sites[i])
            self.assertTrue(all(new.sites[j] in preserved for j in new.neighbors(k)))
        for key in ("ids", "groups", "cells"):
            values = dict(zip(old.sites, result["forced_zones"][key], strict=True))
            natural, = {v for i, v in enumerate(result["forced_zones"][key]) if i not in fixed}
            self.assertEqual(result["placement_zones"][key], [values.get(p, natural) for p in new.sites])

    @unittest.skipUnless((DATA / "mission_rules.json").is_file() and
                         (DATA / "inputs.json").is_file(), "Unpacked mission rules unavailable")
    def test_city_objective_without_default_extraction(self):
        config = GenerationConfig(DATA / "data")
        fields = derive_fields(dict(planet_settings=0x221bb955, difficulty=6, operation_seed=1,
                                    mission_index=0, mission_id=0x5100f5ba, flag_c5=0, effect_ids=[]),
                               config=config)
        result = initial_layout(config, fields)
        self.assertEqual(len(result["initial"]), 1)
        self.assertEqual(len(result["clusters"]), 1)
        self.assertEqual(len(result["placement_sites"]), 104)
        placed = placement_layout(config, fields)
        self.assertEqual(placed["stage"], "structured_placement")
        self.assertEqual(len(placed["secondary"]), 2)
        self.assertEqual(len(placed["locations"]), 10)
        self.assertTrue(all(p["flags"] & 0x102 == 0x102 for p in placed["locations"][2:]))
        self.assertEqual(len(placed["linked_cells"]), 10)
        self.assertEqual(len(placed["collapsed_edges"]), 12)
        self.assertEqual(len(placed["final_zones"]["cells"]), 104)
        json.dumps(placed, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
