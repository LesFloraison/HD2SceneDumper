"""Independent binary light-list fixture and captured node transforms."""

import math
import struct
from types import SimpleNamespace
import unittest

import numpy as np

from local_lights import build_local_lights
from mod.read_nodes import MESH, NODE


KEY = "0x1234567812345678"


def resource_data(*slots):
    data = bytearray(160 + 112 * len(slots))
    struct.pack_into("<I", data, 0x2c, 10800438)
    struct.pack_into("<II", data, 0x34, len(data), 144)
    struct.pack_into("<I", data, 144, len(slots))
    for i, (node, kind) in enumerate(slots):
        start = 160 + i * 112
        struct.pack_into("<II", data, start, 0x12345678, node)
        struct.pack_into("<4f", data, start + 8, 4, 8, 2, 3)
        struct.pack_into("<f", data, start + 28, 11)
        struct.pack_into("<f", data, start + 40, math.pi / 3)
        struct.pack_into("<II", data, start + 72, 0x78, kind)
    return data


class LocalLightTests(unittest.TestCase):
    def setUp(self):
        self.graph = np.zeros(2, dtype=NODE)
        self.graph["flags"] = 7
        self.graph["parent"] = [-1, 0]
        self.graph["world"] = np.eye(4)
        self.graph["world"][:, 3, :3] = [[20, 30, 40], [21, 32, 43]]
        self.graph["local"][1, :9] = np.eye(3).ravel()
        self.graph["local"][1, 9:] = [1, 2, 3, 1, 1, 1]
        self.mesh = np.zeros(1, dtype=MESH)
        self.nodes = SimpleNamespace(metadata={"build": "25480438"},
                                     unit_nodes=lambda uid: self.graph, unit_meshes=lambda uid: self.mesh)
        self.resource = SimpleNamespace(key=KEY, main=resource_data((1, 1), (0, 0)),
                                        bind=[None, None], meshes=[None], parents=[0, 0])
        self.unit = dict(hash=KEY, id=13, pose=self.graph["world"][0].ravel().tolist())
        self.scene = dict(build="25480438", units=[self.unit])

    def lights(self):
        return build_local_lights(self.scene, self.nodes, {self.resource.key: self.resource})

    def test_child_spot_and_root_omni(self):
        lights, stats = self.lights()
        self.assertEqual((stats["legacy_count_unknown"], stats["spot"], stats["point"]), (1, 1, 1))
        self.assertFalse(stats["runtime_settings_verified"])
        spot, point = lights
        self.assertEqual(spot["direction"], [0, -1, 0])
        self.assertEqual(spot["location"], [2100, -3200, 4300])
        self.assertEqual(spot["color"], [.5, 1., .25])
        self.assertEqual((spot["intensity"], spot["range_cm"]), (24., 1100.))
        self.assertAlmostEqual(spot["outer_angle"], 30., places=4)
        self.assertEqual(point["outer_angle"], 0.)
        self.assertEqual((point["unit"], point["index"], point["node"]), (13, 1, 0))
        self.unit["lights"] = 2
        self.assertEqual(self.lights()[0], lights)
        self.assertEqual(self.lights()[1]["sdk_count_matches"], 1)
        for wrong in (0, 1, 3, 2., None):
            self.unit["lights"] = wrong
            self.assertFalse(self.lights()[0])

    def test_require_valid_node_hierarchy_and_visible_geometry(self):
        self.graph["world"][1, 3, 0] += 1
        self.assertFalse(self.lights()[0])
        self.graph["local"][1, 9] += 1
        self.assertEqual(self.lights()[0][0]["location"], [2200, -3200, 4300])
        self.mesh["flags"] = 7
        self.assertFalse(self.lights()[0])
        self.mesh["visibility_raw"] = 1
        self.assertEqual(len(self.lights()[0]), 2)
        self.unit["pose"][12] = -100
        self.assertFalse(self.lights()[0])

    def test_partial_or_unknown_slots(self):
        self.resource.main = resource_data((0, 1), (0, 1), (1, 4), (2, 0))
        lights, stats = self.lights()
        self.assertFalse(lights)
        self.assertEqual(stats["skipped"], {"ambiguous_node": 2, "unsupported_type": 1, "invalid_node": 1})
        for offset, invalid in [(8, -1.), (12, math.inf), (20, 0.), (28, 0.), (40, 7.)]:
            self.resource.main = resource_data((1, 1), (0, 0))
            struct.pack_into("<f", self.resource.main, 160 + offset, invalid)
            self.assertEqual([row["type"] for row in self.lights()[0]], ["point"])

    def test_missing_or_truncated_resources(self):
        for offset, value in [(0x2c, 42), (0x38, 0xFFFFFF00), (0x34, 200), (144, 100)]:
            self.resource.main = resource_data((1, 1), (0, 0))
            struct.pack_into("<I", self.resource.main, offset, value)
            self.assertFalse(self.lights()[0])
            self.assertEqual(self.lights()[1]["invalid_resources"], 1)

    def test_skip_solar_and_non_mission_sources(self):
        self.unit["hash"] = self.resource.key = "0x6c86c7947576caf8"
        self.assertFalse(self.lights()[0])
        self.unit["hash"] = self.resource.key = KEY
        self.scene["source"] = "independent_generation"
        self.assertFalse(self.lights()[0])
        self.scene.pop("source")
        self.nodes = None
        self.assertFalse(self.lights()[0])
