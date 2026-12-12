import struct
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation_config import DLRecord, GenerationConfig, _choose, dl_hash, read_records
from generation_seed import decode_seed, load_seed


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "build" / "independent-config" / "data"
DURGEN = ROOT / "examples" / "seeds" / "20261213_020622_348.json"


def record(name, body):
    return struct.pack("<4s5I", b"LDLD", 1, dl_hash(name), len(body), 1, 0) + body


class DataLibraryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cfg = GenerationConfig(directory.name)

    def write(self, table, data):
        path = self.cfg.directory / f"generated_{table}.dl_bin"
        path.write_bytes(data)
        return path

    def test_bounded_views_and_root_relative_offsets(self):
        body = struct.pack("<QIIQQQ", 16, 2, 0, 32, 2**64 - 1, 0x636261)
        path = self.write("stamp_settings", record("StampHashMap", body))
        root, = read_records(path)
        self.assertEqual(root.type_name, "StampHashMap")
        first, second = root.array(0, 8)
        self.assertEqual(first.text(0), "abc")
        self.assertEqual(first.pointer(0, 4).u16(0), 0x6261)
        self.assertIsNone(second.text(0))
        self.assertIsNone(second.pointer(0, 4))
        for operation in (lambda: first.u32(5), lambda: second.u8(-1), lambda: root.inline(39, 2),
                          lambda: root.array(0, 18), lambda: first.pointer(0, 9),
                          lambda: DLRecord(b"", 1, 0, 1)):
            with self.assertRaises(ValueError):
                operation()

    def test_planet_keys_and_two_region_sections(self):
        one = struct.pack("<I", 1)
        self.write("planet_data", one + record("LevelGenerationPlanetData", b"\x2a")
                   + struct.pack("<Q", 0x1234567800000000))
        self.assertEqual(self.cfg.planet(0x12345678).u8(0), 42)
        self.write("region_settings", one + record("GenerationRegionSettings", one)
                   + one + record("GenerationRegionGroup", one))
        self.assertEqual([r.type_name for r in self.cfg.records("region_settings")],
                         ["GenerationRegionSettings", "GenerationRegionGroup"])

    def test_invalid_data(self):
        valid = struct.pack("<I", 1) + record("LevelGenerationSettings", b"one")
        for body in (b"", valid[:-1], valid + b"extra", valid[:8] + b"\x03" + valid[9:]):
            with self.assertRaises(ValueError):
                read_records(self.write("generation_settings", body))
        with self.assertRaises(ValueError):
            read_records(self.write("planet_data", valid))
        with self.assertRaises(ValueError):
            self.cfg.records("../relative")

    def test_region_weight_boundaries(self):
        # With seed zero the MMIX increment ends in binary 11, remainder 3.
        self.assertEqual(_choose(0, [0, .003, .001]), 1)
        self.assertEqual(_choose(0, [0, .002, .002]), 2)
        self.assertEqual(_choose(1, [0, .001, .003]), 1)
        with self.assertRaises(ValueError):
            _choose(1, [0, 0])


@unittest.skipUnless(DATA.is_dir(), "Local unpacked 25480438 configuration unavailable")
class LocalConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = GenerationConfig(DATA)

    def test_tables(self):
        expected = dict(environment_settings=17, generation_settings=1,
                        layer_package_indirection_settings=1, location_groups=14, planet_data=438,
                        planet_override_settings=13, planet_region_settings=369,
                        planet_territory_graphs=11, planet_types_settings=1, region_settings=88,
                        route_settings=3, satellite_groups=38, scenario_settings=42, sky_settings=40,
                        solar_system_settings=1, stamp_settings=1, weather_settings=210, zone_data=90)
        for table, count in expected.items():
            with self.subTest(table=table):
                rows = self.cfg.records(table)
                self.assertEqual(len(rows), count)
                self.assertFalse(any(r.type_name.startswith("0x") for r in rows))
        self.assertEqual(len(self.cfg.stamps), 2530)

    def test_territory_variations(self):
        for settings, index, branch in ((0x7B7881FA, 395, 1), (0x1878AF86, 36, 1),
                                        (0x1878AF86, 136, 0), (0xD18D1627, 65, 0),
                                        (0x36FB392E, 41, 0), (0x221BB955, 178, 0)):
            self.assertEqual(self.cfg.territory(settings, index).u32(0x78), branch)
        for index in (-1, 512, 1.5):
            with self.assertRaises(ValueError):
                self.cfg.territory(0x221BB955, index)

    def test_durgen(self):
        fields = decode_seed(load_seed(DURGEN))
        params = self.cfg.parameters(fields)
        self.assertEqual(params, dict(world=2048., spacing=16., route_spacing=40., fraction=.6640625,
                                     mission_fraction=.3799999952316284, margin=174., map_type=0,
                                     region_flag=1, region_id=49, region_name="region_sandy_mountain_islands"))
        self.assertEqual(self.cfg.parameters(fields, restarts=2), params)
        self.assertEqual(self.cfg.region(fields).f32(0x20), .25)
        mode = self.cfg.mode_settings(fields)
        self.assertEqual([mode.f32(0xf0 + i * 4) for i in range(6)], [1, 0, 0, 0, 0, 0])
        with self.assertRaises(ValueError):
            self.cfg.parameters(fields | {"mission_id": 0})
