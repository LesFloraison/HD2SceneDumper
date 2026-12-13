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

    def test_flush_subnormal_basis_before_parent_rotation(self):
        # Near-cancellation creates a subnormal off-diagonal in the local
        # basis. This changes a normal component if carried into the product.
        q = [9.4257422e-38, 9.4257422e-38, .70710677, -.70710677]
        local = local_pose([0, 0, 0, *q, 1, 1, 1])
        self.assertEqual(local[1, 2], 0.)
        self.assertEqual(local[2, 0], 0.)
        self.assertEqual(local[0, 2], np.float32(2.6660028e-37))
        parent = np.eye(4, dtype=np.float32)
        parent[:2, :2] = [[-.18126123, -.98343503], [.98343503, -.18126123]]
        self.assertEqual(compose(local, parent)[2, 1], np.float32(-4.8324293e-38))

    def test_flush_subnormal_inputs_and_products_in_batches(self):
        tiny = np.finfo(np.float32).tiny
        q = np.array([[0, 0, tiny*.75, 1], [0, 0, tiny, 1], [2, 2, tiny, tiny]], np.float32)
        before = q.copy()
        bases = matrix(q)
        np.testing.assert_array_equal(q, before)
        np.testing.assert_array_equal(bases[0], np.eye(3))
        self.assertEqual(bases[1, 0, 1], tiny*2)
        self.assertEqual(bases[2, 2, 0], 0.)

    def test_flush_subnormal_products_during_composition(self):
        tiny = np.finfo(np.float32).tiny
        local = np.eye(4, dtype=np.float32)
        local[2, :2] = [tiny, 2*tiny]
        parent = np.eye(4, dtype=np.float32)
        parent[:2, :2] = [[.6, .8], [-.8, .6]]
        expected = np.float32([-1.6, 1.2])*tiny
        np.testing.assert_array_equal(compose(local, parent)[2, :2], expected)
        np.testing.assert_array_equal(compose([local, local], parent)[:, 2, :2], [expected, expected])

    def test_invalid(self):
        with self.assertRaises(ValueError):
            matrix([0, 0, 0, 0])
        with self.assertRaises(ValueError):
            local_pose([0]*9)
        with self.assertRaises(ValueError):
            compose(np.eye(3), np.eye(4))
