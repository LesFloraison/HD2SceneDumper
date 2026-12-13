import unittest

import numpy as np

from generation_contact import surface_height


class ContactTests(unittest.TestCase):
    def test_centres_diagonal_and_flipped_rows(self):
        height = np.zeros((4096, 4096), "<u2")
        height[2047, 2047:2049] = [100, 200]
        height[2048, 2047:2049] = [0, 300]
        samples = surface_height(height, [[-.25, -.25], [.25, .25], [0., 0.],
                                          [.125, -.125], [-.125, .125]])
        self.assertEqual(samples.dtype, np.float32)
        expected = (np.array([0, 200, 100, 200, 100])-32767.5)*1000/65535
        np.testing.assert_allclose(samples, expected, atol=.00005, rtol=0)

    def test_limits(self):
        height = np.zeros((4096, 4096), "<u2")
        height[0, 4095] = 65535
        np.testing.assert_array_equal(surface_height(height, [[1024, 1024], [-1024, -1024]]), [500, -500])
        for bad in ([[np.inf, 1]], [[0, -1025]], [0, 1]):
            with self.assertRaises(ValueError):
                surface_height(height, bad)
