import unittest

import numpy as np

from tools.check_camera import compare


class CameraComparisonTests(unittest.TestCase):
    def test_lookup_and_error_use_signed_arithmetic(self):
        game = np.zeros((4, 4, 3), dtype=np.uint8)
        game[1, 1] = 255
        old = np.zeros((2, 2, 3), dtype=np.uint8)
        new = old.copy()
        new[0, 0] = 255
        new[1, 1] = 128
        result = compare(game, old, new, {"all": [0, 0, 1, 1], "top": [0, 0, 1, .5]})
        self.assertEqual(result["regions"]["all"]["before"], 63.75)
        self.assertEqual(result["regions"]["all"]["after"], 32)
        self.assertEqual(result["regions"]["top"]["after"], 0)
        self.assertEqual(result["regions"]["top"]["pixels"], 2)

    def test_mismatch_or_empty_region_rejected(self):
        view = np.zeros((8, 8, 3), dtype=np.uint8)
        with self.assertRaises(ValueError):
            compare(view[:4], view, view, {})
        with self.assertRaises(ValueError):
            compare(view, view[:, :4], view, {})
        for bounds in ([-1, 0, 1, 1], [0, 0, 0, 1], [.02, 0, .03, 1], [0, 1, 2]):
            with self.assertRaises(ValueError):
                compare(view, view, view, {"bad": bounds})
