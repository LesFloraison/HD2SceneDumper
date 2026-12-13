import unittest

from check_independent import authored_keys, root_signature


class ControlPoseTests(unittest.TestCase):
    def test_only_dynamic_collision_roots_are_excluded_for_authored_keys(self):
        def unit(key, level, x, **kwargs):
            return dict(hash=key, level=level,
                        pose=[1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., x, 0., 0., 1.], **kwargs)

        direct = unit("0x01", 1, -0.)
        prefab = unit("0x02", 0, 5., root_index=0)
        child = unit("0x03", 0, 2., prefab_hash="0x01")
        moving = unit("0x04", 1, 8.)
        marker = unit("0x05", 0, 5., marker_id=3)
        classes = {"0x01": "no_physics_file", "0x02": "dynamic_children_only",
                   "0x03": "other_dynamic_root", "0x04": "dynamic_root_collision"}
        scene = dict(units=[direct, prefab, prefab, child, moving, marker])
        keys = authored_keys(scene)
        self.assertEqual(keys, set(classes))
        expected = root_signature(scene, keys, classes)
        self.assertEqual((expected["numbered_roots"], expected["unnumbered_roots"]), (1, 3))
        # A control only needs the resource, level and matrix. No source labels.
        actual = dict(units=[unit("0x02", 0, 5.), child, prefab, unit("0x01", 1, 0.)])
        self.assertEqual(root_signature(actual, keys, classes), expected)
        actual["units"][0]["pose"][12] += .000001
        self.assertNotEqual(root_signature(actual, keys, classes), expected)
        actual["units"].pop(0)
        self.assertNotEqual(root_signature(actual, keys, classes), expected)
