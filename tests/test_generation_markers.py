from pathlib import Path
import struct
import tempfile
from unittest.mock import patch
import unittest

import numpy as np

from generation_markers import marker_units
from generation_samples import allocate_samples, read_sample_quotas, sample_visuals


def item(uid, resource):
    matrix = np.eye(4)
    matrix[3, :3] = [4., -6., 15.]
    return dict(id=uid, hash=resource, pose=matrix.ravel().tolist())


class MarkerTests(unittest.TestCase):
    @patch("generation_props.scene_props")
    @patch("generation_markers._models", return_value={123: (2, 1)})
    def test_composed_scene_prop_is_not_renormalized(self, models, props):
        pose = np.eye(4, dtype=np.float32)
        pose[0, 0] = np.nextafter(np.float32(1), np.float32(0))
        props.return_value = [(123, 12, pose)]
        units = [item(12, "0x0000000000000001")]
        fields = dict(difficulty=8)
        placed, = marker_units({}, units, fields=fields, seed=42, entities="table",
                               levels=[1], level_dir="levels")
        self.assertEqual(placed["pose"], pose.ravel().tolist())
        self.assertEqual((placed["id"], placed["marker_id"]), (13, 12))
        props.assert_called_once_with({}, units, [1], fields, 42, "table", "levels")

    @patch("generation_props.scene_props")
    @patch("generation_markers._models", return_value={0x79ccffd281e3f3a9: (2, 1), 123: (3, 1)})
    def test_pickup_metadata_does_not_duplicate_explicit_pairs(self, models, props):
        units = [item(2, "0x60dab156a0696448"), item(7, "0x0000000000000011")]
        pose = np.asarray(units[0]["pose"]).reshape(4, 4)
        props.return_value = [(0x79ccffd281e3f3a9, 2, pose), (123, 7, pose)]
        placed = marker_units({}, units, fields=dict(difficulty=8), seed=42, entities="table",
                              levels=[1], level_dir="levels")
        self.assertEqual([u["marker_id"] for u in placed], [2, 7])
        self.assertEqual(placed[1]["hash"], "0x000000000000007b")

    @patch("generation_markers.rock_heights", return_value=(np.float32([32.]), np.float32([.483])))
    @patch("generation_markers._models", return_value={0x946f4ee6c568bc37: (3, 8)})
    def test_ground_segment_clipped_by_scene_contact(self, models, rocks):
        units = [item(5, "0x5bfc213facf94697")]
        settings = dict(game="static", filediver="tool")
        height = np.full((4096, 4096), 34000, dtype="<u2")
        placed, = marker_units(settings, units, height=height)
        self.assertEqual(placed["pose"][12:], [4., -6., 32., 1.])
        self.assertEqual(units[0]["pose"][14], 15.)
        rocks.assert_called_once()
        self.assertIs(rocks.call_args.args[1], units)
        np.testing.assert_array_equal(rocks.call_args.args[2], [[4., -6., 15.]])
        self.assertTrue(rocks.call_args.kwargs["fractions"])

    @patch("generation_markers._models", return_value={
        0xa57ae2a703c02899: (7, 21), 0x946f4ee6c568bc37: (3, 8)})
    def test_spawn_and_ground_attachment(self, models):
        units = [item(3, "0xd38424635441103f"), item(5, "0x5bfc213facf94697"),
                 item(81, "0x0000000000000001")]
        units[0]["pose"][0] = 2.
        height = np.full((4096, 4096), 65535, dtype="<u2")
        a, b = marker_units({}, units, height=height)
        self.assertEqual((a["id"], b["id"]), (82, 83))
        self.assertEqual((a["marker_id"], b["marker_id"]), (3, 5))
        self.assertEqual(a["pose"], item(3, "")["pose"])
        self.assertEqual(units[0]["pose"][0], 2.)
        self.assertEqual(b["pose"][12:], [4., -6., 499.9996337890625, 1.])
        self.assertEqual((a["meshes"], b["meshes"]), (21, 8))
        self.assertEqual(units[1]["pose"][14], 15.)
        with self.assertRaises(ValueError):
            marker_units({}, units, first_id=81)

    def test_missing_height_and_unknown_sources(self):
        self.assertEqual(marker_units({}, [item(3, "0x0000000000000001")]), [])
        with self.assertRaises(ValueError):
            marker_units({}, [], height=np.zeros((4096, 4096), np.float32))

    @patch("generation_markers._models", return_value={0xb4ca4c5b922f7965: (10, 2)})
    def test_health_pack_pickup(self, models):
        marker = item(5, "0x10957c02fc99dd00")
        pack, = marker_units({}, [marker])
        self.assertEqual(pack["marker_id"], 5)
        self.assertEqual(pack["hash"], "0xb4ca4c5b922f7965")
        self.assertEqual(pack["pose"], marker["pose"])

    @patch("generation_markers._models", return_value={
        0x9d4935fa69b6b41a: (2, 1), 0x79ccffd281e3f3a9: (4, 8)})
    def test_super_samples_swap_last_and_keep_original_supply_pose(self, models):
        sites = [dict(item(i, "0xc77dd1523a5597a0"), level=4) for i in range(1, 9)]
        crate = item(12, "0x60dab156a0696448")
        rows = marker_units({}, sites+[crate], fields={"difficulty": 8}, seed=0)
        self.assertEqual([r["marker_id"] for r in rows], [12, 1, 8, 7, 6, 5])
        self.assertEqual([r["id"] for r in rows], list(range(13, 19)))
        self.assertEqual(rows[0]["hash"], "0x79ccffd281e3f3a9")
        self.assertEqual(rows[0]["pose"], crate["pose"])
        self.assertTrue(all(r["hash"] == "0x9d4935fa69b6b41a" for r in rows[1:]))
        self.assertEqual(marker_units({}, sites), [])
        self.assertEqual(marker_units({}, sites, fields={"difficulty": 8}), [])

    def test_quota_and_shuffled_round_robin(self):
        sites = [dict(item(i, "0xc77dd1523a5597a0"), level=1+i%3) for i in range(1, 13)]

        def ids(difficulty, seed):
            return [u["id"] for _, u in allocate_samples(sites, difficulty, seed)]

        self.assertEqual(ids(5, 14), [])
        self.assertEqual(ids(7, 14), [2, 1, 3, 11])
        self.assertEqual(ids(8, 14), [2, 1, 3, 11, 10])
        self.assertEqual(ids(8, 0), [1, 2, 3, 10, 11])
        self.assertEqual(ids(10, 14), [3, 2, 1, 12, 11, 10, 9])
        with self.assertRaises(ValueError):
            ids(0, 14)

    def test_shared_pool_research_cycle_and_prefab_order(self):
        # On the first level a common marker is removed, swapping the
        # last rare marker to the front before the next quota is filled.
        research = "0x5717032a6535f939"
        sites = [
            dict(item(1, "0xda7f143451c5f0ff"), level=1),
            dict(item(2, "0x75061398513a53a5"), level=1),
            dict(item(3, research), level=2),
            dict(item(4, "0xfff5d52c62e8c100"), level=0, stamp_index=0),
            dict(item(5, research), level=0, stamp_index=1),
        ]
        picks = [(r, u["id"]) for r, u in allocate_samples(sites, 8, 0)]
        self.assertCountEqual(picks[:3], [(0xbeb2a0f09e36bf72, 1),
                                         (0x294eda665270ac42, 3),
                                         (0x4efcb7e844be9e93, 5)])
        self.assertEqual(picks[3:], [(0xbd30758426ed2566, 4), (0xdefe062c2567c23d, 2)])

    def test_shared_artifact_and_tech_count_toward_research_cycle(self):
        sites = [dict(item(1, "0x1507028cc435d14f"), level=1),
                 dict(item(2, "0x5717032a6535f939"), level=2),
                 dict(item(3, "0x311a293b8d572d8b"), level=3)]
        picks = [(r, u["id"]) for r, u in allocate_samples(sites, 6, 0)]
        self.assertCountEqual(picks, [(0xb39fcf5c73d5c383, 1), (0x4efcb7e844be9e93, 2),
                                     (0x700e9500e95541bf, 3)])

    def test_sample_faction_precedes_cycle_and_planet_filter_follows_it(self):
        sites = [dict(item(1, "0xda7f143451c5f0ff"), level=1),
                 dict(item(2, "0x1507028cc435d14f"), level=2),
                 dict(item(3, "0x5717032a6535f939"), level=3),
                 dict(item(4, "0xfff5d52c62e8c100"), level=4)]
        def picks(race):
            return {u["id"]: r for r, u in allocate_samples(sites, 8, 0, race=race, sample_kinds=(7, 6))}
        # Ignoring another faction leaves one shared marker before the
        # research site. The shared marker still counts despite the filter.
        self.assertEqual(picks(4), {3: 0x4efcb7e844be9e93, 4: 0xbd30758426ed2566})
        self.assertEqual(picks(3), {1: 0xbeb2a0f09e36bf72, 3: 0xcf1ad44dedd1f257, 4: 0xbd30758426ed2566})

    def test_bug_and_mineral_markers_and_rare_research(self):
        sites = [dict(item(i, key), level=1) for i, key in enumerate((
            "0x168efe8a00ad0562", "0xd1935a51e1ccab36", "0xb69082743f99cd96",
            "0xfc6ae83f66b75c28", "0xe5b6a001b8918fd8"))]
        def picks(race):
            return {u["id"]: r for r, u in allocate_samples(sites, 8, 0, race=race)}
        self.assertEqual(picks(2), {0: 0x5016ee397fdcfb6c, 1: 0x5016ee397fdcfb6c,
                                    2: 0x8208ea6cb095be54, 3: 0x294eda665270ac42,
                                    4: 0x8379b174fa1fe9f0})
        self.assertEqual(picks(4), {2: 0x8208ea6cb095be54, 3: 0x4efcb7e844be9e93,
                                    4: 0x8379b174fa1fe9f0})

    @patch("generation_samples._entity_table")
    def test_sample_visual_entity_references_and_uniform_scale(self, table):
        data = bytearray(0x45640)
        table.return_value = data
        struct.pack_into("<4Q", data, 0, 0x4932cbf33cd47ef9, 0, 123, 1)
        struct.pack_into("<Qf", data, 0xd360, 456, .75)
        struct.pack_into("<Qf", data, 0xd360+0x88, 789, 1.)
        research = 0x294eda665270ac42
        self.assertEqual(sample_visuals(__file__, {research, 123}), {research: (456, .75), 123: (789, 1.)})
        with self.assertRaisesRegex(ValueError, "Missing sample visual"):
            sample_visuals(__file__, {555})
        struct.pack_into("<f", data, 0xd368, np.nan)
        with self.assertRaisesRegex(ValueError, "Invalid sample visual"):
            sample_visuals(__file__, {research})

    @patch("generation_markers._models", return_value={456: (1, 1)})
    @patch("generation_markers.sample_visuals", return_value={0x64b49b9d8a445266: (456, .75)})
    def test_visual_scale_applies_only_to_basis(self, visuals, models):
        site = dict(item(1, "0x261342f9e12cd4de"), level=1)
        row, = marker_units({}, [site], fields={"difficulty": 6}, seed=0)
        self.assertEqual(int(row["hash"], 16), 456)
        np.testing.assert_array_equal(np.reshape(row["pose"], (4, 4))[:3, :3], .75*np.eye(3))
        self.assertEqual(row["pose"][12:15], site["pose"][12:15])

    def test_local_entity_table_overrides_fixed_quotas(self):
        def record(tag, data):
            return struct.pack("<I4s5I", tag, b"LDLD", 1, tag, len(data), 1, 0)+data

        data = bytearray(0x7548)
        for i in range(19):
            struct.pack_into("<QQ", data, i*16, i+1, i)
            off = 0x260 + i*0x60c + 0x168
            struct.pack_into("<I", data, off, 3)
            struct.pack_into("<21I", data, off+0x40, *([2]*20), 1)
            struct.pack_into("<I", data, off+0x94+0x90, 2)
        prefix = record(5, bytes(4)) + record(6, bytes(8)) + bytes(4)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"generated_entities.dl_bin"
            path.write_bytes(prefix + record(0x7f05d34e, data))
            sites = [dict(item(i, "0xc77dd1523a5597a0"), level=1) for i in range(6)]
            self.assertEqual([u["id"] for _, u in allocate_samples(sites, 8, 0, path)], [0, 5])
            struct.pack_into("<I", data, off+0x68, 3)
            path.write_bytes(prefix + record(0x7f05d34e, data))
            with self.assertRaisesRegex(ValueError, "common sample quotas"):
                read_sample_quotas(path)
            path.write_bytes(prefix + record(0x7f05d34e, data)[:-1])
            with self.assertRaisesRegex(ValueError, "sample table size"):
                read_sample_quotas(path)


if __name__ == "__main__":
    unittest.main()
