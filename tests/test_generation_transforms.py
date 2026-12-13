import unittest

import numpy as np

from generation_transforms import compose, local_pose, matrix


class TransformTests(unittest.TestCase):
    def test_nonunit_quaternion_and_signed_scale(self):
        v = [1, 2, 3, 0, 0, 2, 2, -2, 1, 3]
        pose = local_pose(v)
        self.assertEqual(pose.dtype, np.float32)
        np.testing.assert_array_equal(pose, [[0, -2, 0, 0], [-1, 0, 0, 0],
                                             [0, 0, 3, 0], [1, 2, 3, 1]])
        np.testing.assert_array_equal(compose(np.stack((pose, pose)), pose),
                                      np.stack((pose@pose, pose@pose)))

    def test_float32_scale_recovery(self):
        # This authored rotation has norm squared 1 + 2^-23 in float32.
        base = local_pose([0, 0, 0, 0, 0, .79335344, -.60876137, 1, 1, 1])
        parent = np.eye(4, dtype=np.float32)
        parent[:2, :2] = [[.94075143, .33909696], [-.33909696, .94075143]]
        first = compose(base, parent)
        np.testing.assert_array_equal(first[0, :2], np.float32([.08405793, -.9964609]))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            matrix([0, 0, 0, 0])
        with self.assertRaises(ValueError):
            local_pose([0]*9)
        with self.assertRaises(ValueError):
            compose(np.eye(3), np.eye(4))
