from unittest.mock import patch
import unittest

import numpy as np

from generation_markers import marker_units


def item(uid, resource):
    matrix = np.eye(4)
    matrix[3, :3] = [4., -6., 15.]
    return dict(id=uid, hash=resource, pose=matrix.ravel().tolist())


class MarkerTests(unittest.TestCase):
    @patch("generation_markers._models", return_value={
        0xa57ae2a703c02899: (7, 21), 0x946f4ee6c568bc37: (3, 8)})
    def test_spawn_and_ground_attachment(self, models):
        units = [item(3, "0xd38424635441103f"), item(5, "0x5bfc213facf94697"),
                 item(81, "0x0000000000000001")]
        height = np.full((4096, 4096), 65535, dtype="<u2")
        a, b = marker_units({}, units, height=height)
        self.assertEqual((a["id"], b["id"]), (82, 83))
        self.assertEqual((a["marker_id"], b["marker_id"]), (3, 5))
        self.assertEqual(a["pose"], units[0]["pose"])
        self.assertEqual(b["pose"][12:], [4., -6., 500., 1.])
        self.assertEqual((a["meshes"], b["meshes"]), (21, 8))
        self.assertEqual(units[1]["pose"][14], 15.)
        with self.assertRaises(ValueError):
            marker_units({}, units, first_id=81)

    def test_missing_height_and_unknown_sources(self):
        self.assertEqual(marker_units({}, [item(3, "0x0000000000000001")]), [])
        with self.assertRaises(ValueError):
            marker_units({}, [], height=np.zeros((4096, 4096), np.float32))


if __name__ == "__main__":
    unittest.main()
