import gzip
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import water_surface as water


def archive(zone_level=-501.):
    """Two regions sharing one vista, with one stamp common to both."""
    def blocks(schema, records):
        return struct.pack("<I", len(records)) + b"".join(
            struct.pack("<4s5I", b"LDLD", 1, schema, len(row), 1, 0) + row for row in records)

    bank = bytearray(0x100)
    struct.pack_into("<QQ", bank, 0x30, 0x40, 1)
    struct.pack_into("<QQ", bank, 0x60, 0x70, 2)
    definitions, zones = [], []
    for i, (name, z, far, hashes) in enumerate([
            ("region_base", -39., water._NO_OVERRIDE, [1, 2]),
            ("region_coastside", -4.5, -4.5, [1, 3, 4])]):
        struct.pack_into("<QIIf4xQ", bank, 0x70 + 0x38*i, len(bank),
                         int(water._resource(name), 16) >> 32, i+1, 1., 0x101)
        bank.extend(name.encode() + b"\0")
        row = bytearray(0xcc8)
        struct.pack_into("<ff", row, 0x44, z, far)
        struct.pack_into("<I", row, 0x23c, i + 1)
        definitions.append(row)
        zone = bytearray(0x90 + len(hashes) * 0x68)
        struct.pack_into("<QQ", zone, 0x10, 0x28, 1)
        struct.pack_into("<QQ", zone, 0x28, 0x90, len(hashes))
        for j, res in enumerate(hashes):
            struct.pack_into("<Q", zone, 0x98 + j * 0x68, res)
        struct.pack_into("<f", zone, 0xe4, zone_level)
        zones.append(zone)
    return (b"other" + gzip.compress(blocks(water._REGION, definitions) + blocks(water._BANK, [bank]))
            + b"data" + gzip.compress(struct.pack("<I", 3) + blocks(water._ZONE, zones)))


class WaterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fd = self.root / "tables.bin"
        self.fd.write_bytes(archive())
        self.cfg = {"filediver": self.fd}
        self.save("terrain", dict(width=7, height=7, height_scale_m=1000, height_offset_m=-500))
        self.grid = np.full((7, 7), 32000, dtype="<u2")
        self.grid[1:-1, 1:-1] = 33000
        self.stamps(1, 3, 3, 4)

    def stamps(self, *values):
        self.save("stamps", dict(levels=[dict(hash=hex(k)) for k in (0x101, *values)]))

    def save(self, file, payload):
        (self.root / (file + ".json")).write_text(json.dumps(payload), encoding="utf-8")

    def resolve(self):
        self.grid.tofile(self.root / "height.u16")
        result = water.resolve_water({}, self.root, self.cfg)
        json.dumps(result, allow_nan=False)
        return result

    def test_old_capture_inferred_from_stamps_only(self):
        result = self.resolve()
        self.assertIsNone(result["enabled"])
        self.assertEqual(result["level_m"], -4.5)
        self.assertEqual(result["vista_m"], -4.5)
        self.assertTrue(result["preview_recommended"])
        self.assertEqual(result["connectivity"]["boundary_connected_samples"], 24)
        evidence = result["evidence"]["archive"]
        self.assertEqual(evidence["regions"], ["region_coastside"])
        self.assertEqual(evidence["stamp_instances"], 4)
        self.assertEqual(evidence["distinguishing_stamps"]["0x0000000000000003"], 2)

    def test_ambiguous_shared_view_and_incompatible_stamps(self):
        for hashes in [(1,), (1, 2, 3), (99,)]:
            self.stamps(*hashes)
            self.assertIsNone(self.resolve()["level_m"])
        self.stamps(1, 2)
        self.assertIsNone(self.resolve()["vista_m"])
        self.stamps(1, 3, 3)
        self.assertFalse(self.resolve()["preview_recommended"])

    def test_possible_zone_overrides_prevent_flat_plane(self):
        self.fd.write_bytes(archive(-0.25))
        result = self.resolve()
        self.assertEqual(result["level_m"], -4.5)
        self.assertFalse(result["preview_recommended"])
        self.assertEqual(result["evidence"]["archive"]["matched_zone_levels_m"], {"2": -0.25})

    def dry_zone(self):
        self.fd.write_bytes(archive(-10.))
        self.save("water", dict(version=1, status="ok", water_level_m=-4.5, cached_water_z_m=-4.5,
                                runtime_status="ok", runtime_water_z_m=-4.5, water_enabled=True))
        self.save("terrain", dict(width=65, height=65, height_scale_m=1000, height_offset_m=-500,
                                  material_width=65, material_height=65, zone_width=65, zone_height=65,
                                  extent_m=2048, row_zero="+Y", zone_palette=[30, 71]))
        self.save("stamps", dict(levels=[{"hash": "0x101"}, {"hash": "0x3", "pose": [0]*16},
                                         {"hash": "0x4", "pose": [0]*12 + [64, -64, 0, 1]}]))
        self.grid = np.full((65, 65), 32000, dtype="<u2")
        self.grid[12:-12, 12:-12] = 33000
        self.zones = np.full(self.grid.shape, 0x1f07f, dtype="<u4")
        self.zones[3:-3, 3:-3] |= 1 << 27
        self.zones[27:38, 27:38] = 0x1f07f
        self.zones.tofile(self.root / "zone.u32")
        np.full(self.grid.shape, 0x4000000, dtype="<u4").tofile(self.root / "material.u32")

    def test_verified_lower_zone_is_dry_even_with_margin(self):
        self.dry_zone()
        result = self.resolve()
        self.assertTrue(result["preview_recommended"])
        proof = result["evidence"]["dry_zone_overrides"]
        self.assertEqual(proof["clear_border_pixels"], 3)
        self.assertEqual(proof["checked"][0]["samples"], 121)
        self.assertEqual(proof["checked"][0]["runtime_zone"], 30)
        self.grid[32, :25] = 32000  # Connected ocean encroaches into the guard region.
        self.assertFalse(self.resolve()["preview_recommended"])

    def test_dry_zone_evidence_rejects_ambiguous_or_wet_region(self):
        self.dry_zone()
        self.zones[34, 34] |= 1 << 27  # Conflicting zone at the second stamp.
        self.zones.tofile(self.root / "zone.u32")
        self.assertFalse(self.resolve()["preview_recommended"])
        self.dry_zone()
        self.zones[0, 0] |= 1 << 27  # Outer region is no longer a clear rectangle.
        self.zones.tofile(self.root / "zone.u32")
        self.assertFalse(self.resolve()["preview_recommended"])
        self.dry_zone()
        self.zones[9, 33] = (1 << 27) | (30 << 12) | 127  # Slot C has one wet vote.
        self.zones.tofile(self.root / "zone.u32")
        self.assertFalse(self.resolve()["preview_recommended"])
        self.dry_zone()
        self.save("water", dict(version=1, status="ok", water_level_m=-4.5, cached_water_z_m=-4.,
                                runtime_status="ok", runtime_water_z_m=-4.5, water_enabled=True))
        self.assertFalse(self.resolve()["preview_recommended"])

    def test_regional_base_guards_the_seabed_and_retains_raised_pool_uncertainty(self):
        # An inner zone with higher water cannot expose the regional bed.
        catalog = {(0x101, "region_base"): (-39., None, {1, 2},
                   {1: (-39., {1}), 2: (-4., {2}), 3: (-501., set())})}
        self.stamps(1, 2)
        water_data = dict(version=1, status="ok", water_level_m=-39., cached_water_z_m=-39.,
                          runtime_status="ok", runtime_water_z_m=-39., water_enabled=True,
                          runtime_vista_water_z_m=-39., water_cutoff_ridge_level_m=-500.)
        self.save("water", water_data)
        self.save("terrain", dict(width=65, height=65, height_scale_m=1000, height_offset_m=-500,
                                  extent_m=2048, row_zero="+Y", levels_complete=True))
        self.grid = np.full((65, 65), 29000, dtype="<u2")
        self.grid[12:-12, 12:-12] = 33000
        pose = np.diag([25., 40., 1., 1.])
        scene = dict(build=25480438, units=[dict(hash="0x54464fa4ad6f15df", pose=pose.ravel())])

        def sample():
            self.grid.tofile(self.root / "height.u16")
            with patch.object(water, "_catalog", return_value=catalog):
                return water.resolve_water(scene, self.root, self.cfg)

        result = sample()
        self.assertTrue(result["preview_recommended"])
        proof = result["evidence"]["regional_base"]
        self.assertEqual(proof["removal_planes_checked"], 1)
        self.assertFalse(proof["local_height_map_recovered"])
        self.assertEqual(proof["higher_zone_levels_m"], [-4.])
        pose[3, 1] = 630.   # The removal volume now intersects the coast.
        self.assertFalse(sample()["preview_recommended"])
        pose[3, 1] = 0.
        self.grid[32, 32] = 29000   # Isolated inland depression.
        self.assertFalse(sample()["preview_recommended"])
        self.grid[32, 32] = 33000
        for field in ("runtime_vista_water_z_m", "cached_water_z_m",
                      "water_cutoff_ridge_level_m", "water_level_m"):
            self.save("water", water_data | {field: -38.})
            self.assertFalse(sample()["preview_recommended"])
        self.save("water", water_data)
        catalog[0x101, "region_base"][3][3] = (-40., set())
        self.assertFalse(sample()["preview_recommended"])

    def test_runtime_wins_and_disabled_sentinel_is_not_a_plane(self):
        self.save("water", dict(version=1, status="ok", water_level_m=-4.5,
                                runtime_status="ok", runtime_water_z_m=-10000, water_enabled=False))
        disabled = self.resolve()
        self.assertFalse(disabled["preview_recommended"])
        self.assertIs(disabled["enabled"], False)
        self.assertEqual(disabled["level_m"], -4.5)
        self.save("water", dict(version=1, status="ok", water_level_m=-3., vista_water_level_m=-39.,
                                runtime_status="ok", runtime_water_z_m=-2., water_enabled=True,
                                runtime_vista_water_z_m=-1.))
        self.fd.unlink()
        result = self.resolve()
        self.assertTrue(result["preview_recommended"])
        self.assertEqual(result["level_m"], -2.)
        self.assertEqual(result["vista_m"], -1.)
        self.assertEqual(result["source"], "runtime_water_surface")

    def test_arctic_exterior_requires_disjoint_overrides_and_matching_zone_anchors(self):
        n = 65
        local = {1: (-10., {1, 2}), 2: (-501., {3, 4})}
        catalog = {(0x101, "region_arctic_prime"): (-1., -1., {1, 2, 3, 4}, local)}
        level = dict(version=1, status="ok", water_level_m=-1., cached_water_z_m=-1.,
                     runtime_status="ok", runtime_water_z_m=-1., water_enabled=True,
                     vista_water_level_m=-1., runtime_vista_water_z_m=-1., water_cutoff_ridge_level_m=-4.)
        self.save("water", level)
        self.save("terrain", dict(width=n, height=n, height_scale_m=1000, height_offset_m=-500,
                  extent_m=2048, row_zero="+Y", levels_complete=True, zone_palette=[31, 35],
                  projectors=["arctic_planet_generic_projector"], zone_width=n, zone_height=n,
                  material_width=n, material_height=n))
        self.save("stamps", dict(levels=[dict(hash="0x101")] + [
            dict(hash=hex(i+1), pose=[0]*12 + [x, 0, 0, 1])
            for i, x in enumerate([32, 64, 512, 544])]))
        heights = np.full((n, n), 32000, dtype="<u2")
        heights[12:-12, 12:-12] = 33000
        heights[32, 32] = 32000
        heights.tofile(self.root / "height.u16")
        zones = np.full((n, n), 0x1f07f, dtype="<u4")
        zones[3:-3, 3:-3] |= 1 << 27
        zones[27:38, 27:38] = 0x1f07f
        material = np.full((n, n), 0x4000000, dtype="<u4")
        material[3:-3, 3:-3] = 0x8000000
        material.tofile(self.root / "material.u32")
        pose = np.eye(4)
        scene = dict(build=25480438, units=[dict(hash="0x9ae6acc3e4785a55", pose=pose.ravel())])

        def sample():
            zones.tofile(self.root / "zone.u32")
            with patch.object(water, "_catalog", return_value=catalog):
                data = water.resolve_water(scene, self.root, self.cfg)
                self.assertFalse(data["preview_recommended"])
                boundary = water.arctic_boundary(scene, self.root, self.cfg, data)
                json.dumps(data, allow_nan=False)
                return boundary

        exterior = sample()
        self.assertTrue(exterior[7, 32])
        self.assertFalse(exterior[32, 32])
        pose[3, 1] = 700.
        self.assertIsNone(sample())  # Removal plane now overlaps the coast.
        pose[3, 1] = 0.
        zones[32, 34] |= 1 << 27
        self.assertIsNone(sample())  # Exclusive stamps now disagree on their slot.
        zones[32, 34] = 0x1f07f
        zones[10, 32] = 0x1f07f
        self.assertIsNone(sample())  # Lower override touches the exterior.
        zones[10, 32] |= 1 << 27
        self.save("water", level | dict(runtime_vista_water_z_m=-2.))
        self.assertIsNone(sample())

    def test_no_guess_from_grid_or_failed_runtime(self):
        self.save("water", dict(version=1, status="ok", water_level_m=-1.875, vista_water_level_m=None,
                                runtime_status="missing", runtime_water_z_m=-4.5, water_enabled=True))
        result = self.resolve()
        self.assertIsNone(result["enabled"])
        self.assertEqual(result["level_m"], -1.875)
        self.assertIsNone(result["vista_m"])
        self.assertFalse(result["preview_recommended"])
        self.fd.write_bytes(b"no embedded tables")
        (self.root / "water.json").unlink()
        self.assertIsNone(self.resolve()["level_m"])

    def test_isolated_pit_and_exposed_edges(self):
        self.grid[3, 3] = 32000
        result = self.resolve()
        self.assertEqual(result["connectivity"]["isolated_samples"], 1)
        self.assertFalse(result["preview_recommended"])
        self.grid[1:4, 3] = 32000
        self.assertTrue(self.resolve()["preview_recommended"])
        self.grid[0, 4] = 33000
        self.assertFalse(self.resolve()["preview_recommended"])
        self.grid[:] = 32000
        self.assertFalse(self.resolve()["preview_recommended"])

    def surface(self, **changes):
        fields = dict(version=1, status="ok", water_level_m=-3., runtime_status="ok",
                      runtime_water_z_m=-4.5, water_enabled=True, surface_status="ok",
                      surface_height_file="water_height.u16", surface_width=1024, surface_height=1024,
                      surface_extent_m=2048, surface_row_zero="+Y", surface_scale_m=1000, surface_offset_m=-500)
        fields.update(changes)
        self.save("water", fields)
        self.save("terrain", dict(width=7, height=7, height_scale_m=1000, height_offset_m=-500,
                                  extent_m=2048, row_zero="+Y"))
        pixels = np.zeros((1024, 1024), dtype="<u2")
        # First nonzero height at (1/6,0) must land on column 170, not 171.
        pixels[0, 170] = 32571
        pixels[1023, 1023] = round((500 - 4.5) * 65535 / 1000)
        pixels[511, 511] = 33504
        pixels.tofile(self.root / "water_height.u16")

    def test_surface_overrides_plane_and_uses_game_lookup(self):
        self.surface()
        self.grid[-1, 1] = 33000
        self.grid[0, -1] = 33000
        result = self.resolve()
        self.assertTrue(result["surface_recommended"])
        self.assertFalse(result["preview_recommended"])
        self.assertEqual(result["connectivity"]["below_level_samples"], 3)
        self.assertEqual(result["connectivity"]["isolated_samples"], 1)
        stats = result["surface"]["stats"]
        self.assertEqual(stats["configured_code"], 32571)
        self.assertEqual(stats["configured_samples"], 1)
        self.assertEqual(stats["runtime_samples"], 1)
        self.assertEqual(stats["zero_samples"], 1024**2 - 3)
        self.assertEqual(stats["distinct_codes"], 4)
        self.surface(water_enabled=False)
        self.assertFalse(self.resolve()["surface_recommended"])
        self.surface(status="no_region", runtime_status="no_entity")
        self.fd.unlink()
        result = self.resolve()
        self.assertIsNone(result["level_m"])
        self.assertTrue(result["surface_recommended"])

    def test_malformed_water_is_never_replaced_with_a_plane(self):
        for overrides in [dict(surface_row_zero="-Y"), dict(surface_width=512),
                          dict(surface_height_file="../water_height.u16")]:
            self.surface(**overrides)
            result = self.resolve()
            self.assertIsNone(result["surface"])
            self.assertFalse(result["preview_recommended"])
            self.assertIn("surface_error", result["evidence"])
        self.surface()
        (self.root / "water_height.u16").write_bytes(b"\x00\x00")
        self.assertIsNone(self.resolve()["surface"])
        (self.root / "water.json").write_text("{}", encoding="utf-8")
        self.assertFalse(self.resolve()["preview_recommended"])

    def test_scanline_matches_four_neighbour_flood_fill(self):
        rng = np.random.default_rng(72)
        for _ in range(40):
            wet = rng.random((17, 23)) < rng.random()
            todo = set(zip(*np.nonzero(wet)))
            islands, samples, components = 0, 0, 0
            while todo:
                stack = [todo.pop()]
                edge, size = False, 0
                while stack:
                    y, x = stack.pop()
                    size += 1
                    if y in (0, 16) or x in (0, 22):
                        edge = True
                    for item in ((y-1, x), (y+1, x), (y, x-1), (y, x+1)):
                        if item in todo:
                            todo.remove(item)
                            stack.append(item)
                components += 1
                if not edge:
                    islands += 1
                    samples += size
            actual = water._connectivity(wet)
            self.assertEqual(actual["components"], components)
            self.assertEqual(actual["isolated_components"], islands)
            self.assertEqual(actual["isolated_samples"], samples)
