import struct
import unittest

import numpy as np

from generation_vista import _flat_center
from stingray_hash import id_string64


class VistaTests(unittest.TestCase):
    def test_flat_centre_projection(self):
        data = bytearray(1024)
        joints, meshes = 128, 400
        name = id_string64("g_center") >> 32
        struct.pack_into("<I", data, 0x2c, 10800438)
        struct.pack_into("<I", data, 0x34, joints)
        struct.pack_into("<I", data, 0x64, meshes)
        struct.pack_into("<I", data, joints, 1)
        struct.pack_into("<I", data, joints+16+132, name)
        struct.pack_into("<3I", data, meshes, 1, 16, name)
        bind = np.eye(4)
        bind[3, 2] = 30.
        pose = np.eye(4)
        pose[3, 2] = -40.
        struct.pack_into("<16f", data, joints+16+64, *bind.ravel())
        offset = meshes + 24
        struct.pack_into("<6f8xII", data, offset, -2000, -1800, -2, 2000, 1800, -2, name, 0)
        self.assertEqual(_flat_center(data, pose), round(65535*(.5-12/20000)))
        struct.pack_into("<f", data, offset+20, 100.)
        with self.assertRaisesRegex(ValueError, "Nonuniform"):
            _flat_center(data, pose)
        pose[0, 0] = .1
        self.assertIsNone(_flat_center(data, pose))
        with self.assertRaises(ValueError):
            _flat_center(b"", pose)
