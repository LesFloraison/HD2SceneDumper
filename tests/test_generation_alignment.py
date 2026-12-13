import unittest

import numpy as np

from generation_alignment import _half_angle, quaternion, tree_axes
from generation_transforms import matrix


class TestAlignment(unittest.TestCase):
    def test_half_angle_at_float32_boundaries(self):
        # The second and third angles round differently under a direct
        # double-precision acos followed by conversion to float32.
        dot = np.array([0x3f800000, 0x3f01aa0e, 0x3f03f16c, 0x3f7fffff], np.uint32).view(np.float32)
        expected = [0, 0x3f05140c, 0x3f03c0b9, 0x393504f3]
        np.testing.assert_array_equal(_half_angle(dot).view(np.uint32), expected)

    def test_matrix_branches_and_scale(self):
        rotations = np.eye(4, dtype=np.float32)
        basis = matrix(rotations)
        scale = np.array([1.5, 2, .25], np.float32)[None, :, None]
        for signed in [scale, -scale]:
            restored = matrix(quaternion(basis*signed))
            np.testing.assert_array_equal(restored, basis)
        up, right = tree_axes(basis*scale)
        np.testing.assert_array_equal(up, basis[:, 2])
        np.testing.assert_array_equal(right, basis[:, 0])

    def test_invalid_basis(self):
        with self.assertRaisesRegex(ValueError, "rotation basis"):
            quaternion(np.zeros((1, 3, 3), np.float32))
