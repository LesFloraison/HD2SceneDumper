import struct
import unittest
from unittest.mock import patch

import numpy as np

from generation_caches import _groups, cache_props
from generation_config import DLRecord
from generation_markers import marker_units


def settings():
    data = bytearray(0x450)
    struct.pack_into("<QI", data, 0x90, 0x100, 4)
    pos = 0x200
    for i, (weight, low, high, items) in enumerate((
        (15, -1, -1, [1]),
        (20, -1, 7, [0x818603ed54533506]),
        (20, 8, -1, [0x818603ed54533506]),
        (-1, -1, -1, [0x147bd99513726f88, 0x6b72305013c2833f, 0xdefe062c2567c23d]),
    )):
        struct.pack_into("<Iiiii4xQI", data, 0x100 + 0x28*i, i, weight, low, high, -1, pos, len(items))
        for key in items:
            struct.pack_into("<Qiii6f", data, pos, key, low, high, 0, 0, 0, .125, 0, 0, 90)
            pos += 0x30
    return DLRecord(bytes(data), 0, 0, len(data))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.markers = [dict(id=i, level=i%2+1, hash="0x90b42f086a67e4a8",
                             pose=np.eye(4).ravel().tolist()) for i in range(1, 9)]
        self.fields = dict(race=3, difficulty=8)

    def test_forge_weights_and_difficulty(self):
        groups = _groups(settings(), 8, 3, 30)
        self.assertEqual([(w, len(items)) for w, items in groups], [(10, 1), (30, 1), (60, 3)])
        self.assertEqual(groups[1][1][0].u32(8), 8)
        self.assertEqual(_groups(settings(), 7, 3, 30)[1][1][0].u32(12), 7)
        self.assertEqual([w for w, _ in _groups(settings(), 8, 3, 100)], [100])
        for chance in (-1, 101, 1.5, True):
            with self.assertRaises(ValueError):
                _groups(settings(), 8, 3, chance)

    def test_shuffle_uses_own_stream_and_preserves_skipped_slots(self):
        rows = list(cache_props(self.markers, settings(), self.fields, 0, 30))
        self.assertEqual([i for _, i, _ in rows], [4, 3, 8, 5, 7])
        self.assertEqual([key for key, _, _ in rows], [
            0xda3c547d0e0e442f, 0xbd6f4de16b9aedcd, 0xda3c547d0e0e442f,
            0xda3c547d0e0e442f, 0x773c4184e4bad0df])
        self.assertEqual([m["id"] for m in self.markers], list(range(1, 9)))

    @patch("generation_markers._models", return_value={0xbd6f4de16b9aedcd: (1, 1)})
    def test_local_reward_transform(self, models):
        marker = self.markers[0]
        marker["pose"][12:15] = [3., 4., 5.]
        self.assertEqual(marker_units({}, [marker], fields=self.fields, seed=0), [])
        row, = marker_units({}, [marker], fields=self.fields, seed=0,
                            generation_settings=settings(), forge_credits_chance=100)
        self.assertEqual(row["marker_id"], marker["id"])
        self.assertEqual(row["hash"], "0xbd6f4de16b9aedcd")
        self.assertEqual(row["pose"][12:], [3., 4., 5.125, 1.])
        np.testing.assert_allclose(row["pose"][:3], [0., 1., 0.], atol=1e-6)


if __name__ == "__main__":
    unittest.main()
