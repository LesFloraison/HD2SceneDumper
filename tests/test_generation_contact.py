import unittest

import numpy as np

from generation_contact import _reciprocal, surface_height, terrain_contact


class ContactTests(unittest.TestCase):
    def test_single_precision_reciprocal(self):
        # Estimate followed by one Newton step still differs from division.
        d = np.array([.5, 1., 999.99988, 1000, 1000.0001], np.float32)
        below = np.nextafter(np.float32(1), np.float32(0))
        lower = np.nextafter(np.float32(.001), np.float32(0))
        np.testing.assert_array_equal(_reciprocal(d), np.float32([2*below, below, .001, .001, lower]))

    def test_body_rotation_and_both_faces(self):
        height = np.full((4096, 4096), 34000, "<u2")
        flat = terrain_contact(height, [[0, 250, 20], [0, -250, 20]])
        self.assertEqual(flat.dtype, np.float32)
        np.testing.assert_array_equal(flat, [18.80645751953125, 18.80633544921875])
        height[2047, 2047:2049] = [34100, 34200]
        height[2048, 2047:2049] = [34000, 34300]
        hits = terrain_contact(height, [[.125, -.125, 22], [-.125, .125, 22], [0, 0, 20]])
        np.testing.assert_array_equal(hits, [21.857666015625, 20.3328857421875, 20.3328857421875])

    def test_prior_hit_clips_the_tested_segment(self):
        height = np.full((4096, 4096), 34000, "<u2")
        points = [[0, 0, 20]]*3
        result = terrain_contact(height, points, limit=[1., .51, .49])
        np.testing.assert_array_equal(result, [18.806396484375, 18.8065185546875, -np.inf])
        for invalid in ([.2], [1., 1., 0.], [1., np.nan, 1.], [1., 2., 1.]):
            with self.assertRaises(ValueError):
                terrain_contact(height, points, limit=invalid)

    def test_segment_miss_and_validation(self):
        height = np.zeros((4096, 4096), "<u2")
        np.testing.assert_array_equal(terrain_contact(height, [[0, 0, 100]]), [100])
        self.assertEqual(terrain_contact(height, np.empty((0, 3))).shape, (0,))
        for bad in ([[1, 2]], [[1, 2, np.nan]], [[1025, 3, 4]]):
            with self.assertRaises(ValueError):
                terrain_contact(height, bad)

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
