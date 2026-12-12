import hashlib
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

import generation_scatter as g
import generation_scatter_check as check
import generation_scatter_tables as tables


HISTORICAL = Path(__file__).resolve().parents[1] / "captures" / "20261213_020622_348"


class TestScatter(unittest.TestCase):
    def setUp(self):
        self.height = np.full((4, 4), 32768, "<u2")
        self.material = np.full((4, 4), 7 << 26, "<u4")
        self.zone = np.full((4, 4), 127, "<u4")

    def generate(self, **settings):
        return g.generate(self.height, self.material, self.zone, radius_m=24, **settings)

    def test_seed_and_tile(self):
        self.assertEqual(g.cell_seed(0, 0), 0)
        self.assertEqual(g.cell_seed(0, 1), 0x85c956c000000020)
        self.assertEqual(g.cell_seed(-1, -2), g.cell_seed(-1, 10))
        self.assertEqual(g.cell_seed(-1, 10), 0x44726f5cfff00001)
        seed, x, y = g.pattern_tile()
        self.assertFalse(seed.flags.writeable)
        self.assertEqual(hashlib.sha256(x).hexdigest(),
                         "1a72d2ab156337fce3f56be732f290c00b76826b97cb0b994cf4b2659a05eaa6")
        self.assertEqual(hashlib.sha256(y).hexdigest(),
                         "0d35f3c3e94e5cbf53fa4c366959a3538c4f33074c4bc9077292a63eb41c258a")

    def test_flat_surface_and_tier(self):
        self.assertEqual(g.RECORD.itemsize, 56)
        self.assertEqual([len(self.generate(density_tier=i)) for i in range(4)], [535, 873, 1401, 1401])
        rows = self.generate()
        values = rows["v"]
        self.assertTrue(np.all(np.sum(values[:, :2]**2, axis=1) < 24**2))
        self.assertTrue(np.all(values[:, 4:7] == (0, 0, 1)))
        self.assertTrue(np.all(values[:, [7, 10, 11]] == 0))
        np.testing.assert_allclose(np.linalg.norm(values[:, 8:11], axis=1), 1, atol=3e-7)
        self.assertEqual([int(v) for v in rows["id"][[0, 409, 979]]],
                         [r[0] for r in g.SANDY_DEFAULT[:3]])
        self.height.fill(65535)
        elevated = self.generate()
        self.assertTrue(np.all(elevated["v"][:, 2] == 500))
        elevated["v"][:, 2] = values[:, 2]
        self.assertEqual(rows.tobytes(), elevated.tobytes())

    def test_inclusive_bands_and_filter(self):
        table = g._table(3)
        self.assertEqual(table[7, [0, 19199, 19200, 44799, 44800, 63999, 64000]].tolist(),
                         [0, 0, 1, 1, 2, 2, -1])
        self.material.fill(23 << 26)
        self.assertEqual(len(self.generate()), 0)
        self.assertGreater(len(self.generate(active_filter=2)), 0)
        self.zone.fill(31 << 17 | 127)
        with self.assertRaises(ValueError):
            self.generate()

    def test_weight_boundaries(self):
        z = np.uint32((1 << 27) | (2 << 22) | (3 << 17) | (5 << 12) | (8 << 7))
        self.assertEqual(g._zone_index(z, np.array([0, 5, 6, 13, 14])).tolist(), [1, 1, 2, 2, 3])
        m = np.uint32((1 << 26) | (2 << 21) | (3 << 16) | (20 << 8) | 5)
        self.assertEqual(g._material_index(m, np.array([230, 231, 250, 251])).tolist(), [1, 2, 2, 3])

    def test_binary_table_shape_and_precision(self):
        data = bytearray(tables.SIZE)
        struct.pack_into("<Iff", data, tables.TILE, 32, 1., 1.)
        for i, (resource, low, high, filt, bands) in enumerate(g.SANDY_DEFAULT):
            struct.pack_into("<Q", data, tables.SPECIES + 0x2860*i, resource)
            for slot, lo, hi in bands:
                offset = tables.RULE_RVAS[i] - tables.BASE + slot*tables.RULE.size
                tables.RULE.pack_into(data, offset, lo, hi, low, high, 3, filt)
        self.assertTrue(tables.verify(tables.from_binary(data)))
        data[offset + 4] ^= 1
        self.assertFalse(tables.verify(tables.from_binary(data)))
        with self.assertRaises(ValueError):
            tables.from_binary(data[:-1])

    def test_independent_inputs_and_prefix_comparison(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            for name, values in (("height.u16", self.height), ("zone.u32", self.zone),
                                 ("material.u32", self.material)):
                values.tofile(folder / name)
            prediction = check.from_rasters(folder, pixels=4, radius_m=24)
            n = len(prediction)
            reference = np.concatenate([prediction, np.zeros(1, g.RECORD)])
            (folder / "terrain.json").write_text(json.dumps(dict(procedural_count=n, scatter_count=n+1)))
            reference.tofile(folder / "scatter.bin")
            self.assertTrue(check.compare(prediction, folder)["verified"])
            reference["v"][8, 7] = -0.
            reference["id"][0] = 0
            reference.tofile(folder / "scatter.bin")
            check_result = check.compare(prediction, folder)
            self.assertFalse(check_result["verified"])
            self.assertEqual(check_result["matching"], n-2)
            self.assertEqual(check_result["first_difference"], 0)
            self.assertEqual(check_result["component_differences"][7], 1)
            self.assertEqual(check_result["id_differences"], 1)

    @unittest.skipUnless(sys.platform == "win32" and (HISTORICAL / "scatter.bin").is_file(),
                         "Requires the local Durgen capture and Windows single precision trig")
    def test_historical_procedural_prefix(self):
        prediction = check.from_rasters(HISTORICAL)
        result = check.compare(prediction, HISTORICAL)
        self.assertTrue(result["verified"], result)
        self.assertEqual(result["matching"], 420820)
        self.assertEqual(result["predicted_sha256"],
                         "9e3b928a599b15946bb195c9dc6ae3fa2bc70189c8759cd9c93caa57f50f8da6")
