from pathlib import Path
import struct
import unittest

from generation_config import GenerationConfig
from generation_locations import retry_scale
from generation_outposts import _counts, outposts, secondary_outposts
from generation_passes import retry_seed
from generation_seed import decode_seed, load_seed


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "build" / "independent-config" / "data"
DURGEN = ROOT / "examples" / "seeds" / "20261213_020622_348.json"


class OutpostTests(unittest.TestCase):
    def test_counts(self):
        fields = decode_seed(load_seed(DURGEN))
        self.assertEqual(_counts(fields), [1, 1, 2, 0])
        self.assertEqual(_counts(fields, secondary=True), [3, 2, 1, 0])
        self.assertEqual(_counts(fields | {"difficulty": 9}, secondary=True), [2, 2, 2, 0])
        self.assertEqual(_counts(fields | {"difficulty": 10}), [0, 1, 2, 1])
        self.assertEqual(_counts(fields | {"difficulty": 1}), [0, 0, 0, 0])
        self.assertEqual(_counts(fields | {"difficulty": 1, "objective_ids": [0xE4D3D6FA]}),
                         [4, 0, 0, 0])
        with self.assertRaises(ValueError):
            _counts(fields | {"mission_kind": 2})

    def test_retry_penalty(self):
        seed = initial = 0x13579024
        for step in range(13):
            self.assertAlmostEqual(retry_scale(initial, seed), max(.01, 1 - .099 * step), places=6)
            seed = retry_seed(seed)

    @unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
    def test_durgen_attempts(self):
        cfg = GenerationConfig(DATA)
        fields = decode_seed(load_seed(DURGEN))
        seed = fields["mission_seed"]
        # Reference values recorded immediately after operation 130.
        cases = [
            ([1, 0, 9, 6], [0x3F780721, 0x4006DDA1, 0x3ED01395, 0x40A5E2F9]),
            ([1, 1, 4, 5], [0x40B2AF49, 0x3FD73EDB, 0x40900DE6, 0x3EAD6E01]),
            ([4, 3, 6, 7], [0x401F8E85, 0x404409F1, 0x40B92750, 0x409DF80F]),
        ]
        for variants, angles in cases:
            posts = outposts(cfg, fields, seed, [])
            self.assertEqual([p.category for p in posts], [6, 6, 5, 4])
            self.assertEqual([p.variant for p in posts], variants)
            self.assertEqual([struct.unpack("<I", struct.pack("<f", p.angle))[0] for p in posts], angles)
            for p in posts:
                self.assertEqual((p.group, p.x, p.y, p.z, p.kind, p.subregion, p.flags),
                                 (0x495D456D, 1024., 1024., 0., 3, 1, 64))
            seed = retry_seed(seed)
        self.assertEqual([p.stamp_id for p in posts],
                         [0xF1348C9C384DA96B, 0xD891DAE0A78F89A9, 0x49EC23007868515, 0x31BCA70805DFAA8A])
        queue = secondary_outposts(cfg, fields, fields["mission_seed"])
        self.assertEqual([(p.category, p.variant) for p in queue],
                         [(6, 1), (5, 3), (5, 0), (4, 6), (4, 9), (4, 0)])
        self.assertTrue(all(p.angle == 0. for p in queue))
