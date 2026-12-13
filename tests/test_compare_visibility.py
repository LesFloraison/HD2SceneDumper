from types import SimpleNamespace
import unittest

from compare_visibility import _measure


def unit(uid, level, count=1):
    return dict(id=uid, level=level, meshes=count, hash="0x1234",
                pose=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1])


def mesh(name, node, mask, flags=7):
    return dict(name_key=name, node=node, visibility_raw=mask, flags=flags)


class CompareVisibilityTests(unittest.TestCase):
    def test_pairs_once_per_level_and_compares_by_name_and_node(self):
        reference = [unit(1, 2, 2), unit(2, 2, 2), unit(3, 0, 2)]
        generated = [unit(11, 1, 2), unit(12, 2, 2), unit(13, 0, 2)]
        nodes = SimpleNamespace(unit_meshes=lambda uid: [mesh(4, 2, 0), mesh(3, 1, 2)])
        predictions = {12: {(3, 1): False, (4, 2): True}, 13: {(4, 2): False, (3, 1): True}}
        result = _measure(reference, generated, predictions, nodes)
        direct = result["level_units"]
        self.assertEqual(direct["reference_roots"], 2)
        self.assertEqual(direct["generated_roots"], 2)
        self.assertEqual(direct["paired_roots"], 1)
        self.assertEqual(direct["matching_roots"], 1)
        self.assertEqual(direct["both_zero"], 1)
        self.assertEqual(direct["both_nonzero"], 1)
        self.assertEqual(result["levels"][1]["paired_roots"], 0)
        self.assertEqual(result["unassociated_units"]["matching_roots"], 0)
        self.assertEqual(result["mismatches_by_resource"]["0x1234"], dict(missed_hides=1, extra_hides=1))

    def test_pose_free_inventory_keeps_unit_grouping_and_duplicate_counts(self):
        reference = [unit(i, 1, 2) for i in range(1, 5)]
        generated = [unit(i, 1, 2) for i in range(1, 5)]
        for u in generated:
            u["pose"][12] += 1
        nodes = SimpleNamespace(unit_meshes=lambda uid: [
            mesh(1, 2, 0), mesh(2, 3, 0 if uid == 3 else 255)])
        predictions = {i: {(1, 2): i != 4, (2, 3): i == 4} for i in range(1, 5)}
        result = _measure(reference, generated, predictions, nodes)
        self.assertEqual(result["level_units"]["paired_roots"], 0)
        self.assertEqual(result["level_masks_ignoring_poses"], dict(
            reference_resolved=4, generated_resolved=4, matching_units=3, matching_meshes=6, matching_hides=3))

    def test_ambiguous_incomplete_or_unreadable_rows_do_not_count(self):
        visible = mesh(1, 2, 255)
        obs = {1: [visible, visible], 2: [visible, mesh(9, 2, 0, flags=3)],
               3: [visible], 4: [visible, mesh(9, 4, 0)], 5: [visible, mesh(9, 2, 0)]}
        nodes = SimpleNamespace(unit_meshes=obs.get)
        units = [unit(i, i, 2) for i in obs]
        predictions = {i: {(1, 2): False, (9, 2): True} for i in range(1, 5)}
        result = _measure(units, units, predictions, nodes)["level_units"]
        self.assertEqual(result["paired_roots"], 5)
        self.assertEqual(result["unresolved_roots"], 5)
        self.assertEqual(result["matching_roots"], 0)
        self.assertEqual(result["both_nonzero"], 0)
