import json
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch

import numpy as np

from generation_height import render_patches
from generation_vista import _flat_center, _vista_depth, _vista_triangles, vista_water_height
from stingray_hash import id_string64


class VistaTests(unittest.TestCase):
    @patch("generation_vista._extract")
    def test_water_override_and_planet_default(self, extract):
        config = Mock()
        fields = {"planet_settings": 91}
        config.region.return_value.f32.return_value = -4.5
        water = vista_water_height(config, fields, {})
        config.region.return_value.f32.assert_called_once_with(0x48)
        extract.assert_not_called()
        self.assertEqual(_vista_depth(32439, water), 32753)
        config.region.return_value.f32.return_value = float(np.finfo(np.float32).max)
        config.planet.return_value.u64.return_value = 10
        template = "core/stingray_renderer/shading_environment_components/water_surface\0"
        prop = dict(shader_name="vista_water_height", shader_index=0, type="SettingType_F32", data=-39)
        component = dict(categories=["shading_environment", "water_surface"],
                         data={"0x8e63db56": {"data": template}, "0x3e55a6b4": prop})
        doc = dict(infos=[dict(components=[component])])
        extract.return_value = {10: {".json": json.dumps(doc)}}
        water = vista_water_height(config, fields, {})
        config.planet.assert_called_once_with(91)
        config.planet.return_value.u64.assert_called_once_with(0x368)
        extract.assert_called_once_with({10}, "entity", {})
        self.assertEqual(_vista_depth(32439, water), 32640)
        self.assertEqual(_vista_depth(32439, -1000), 32439)
        prop["shader_name"] = "water_z_height"
        extract.return_value = {10: {".json": json.dumps(doc)}}
        with self.assertRaisesRegex(ValueError, "Unexpected vista water"):
            vista_water_height(config, fields, {})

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
        self.assertIsNone(_flat_center(data, pose))
        pose[0, 0] = .1
        self.assertIsNone(_flat_center(data, pose))
        with self.assertRaises(ValueError):
            _flat_center(b"", pose)

    def test_bound_opaque_triangles_in_vista_coordinates(self):
        model = Mock()
        model.doc = {"materials": [{"alphaMode": "MASK"}, {}]}
        part = dict(attributes={"POSITION": 0}, indices=1, material=1)
        positions = np.array([[-2000, 2, 11], [2000, 2, 11], [0, -2000, 12],
                              [0, 1, 0], [1, 0, 0], [2, 1, 0],
                              [3000, 2, 11], [3001, 2, 11], [3000, 3, 11]], "<f4")
        model.array.side_effect = [positions, np.arange(9)]
        model.parts.return_value = [("leaves", dict(part, material=0), np.eye(4)),
                                    ("terrain", part, np.eye(4))]
        pose = np.eye(4)
        pose[3, :3] = [1., 5., -10.]
        triangles, = _vista_triangles(model, pose, _vista_depth(0, 0))
        self.assertEqual(triangles.dtype, np.dtype("<f4"))
        np.testing.assert_array_equal(triangles, [[[-1999, 3, 1], [2001, 3, 1], [1, 2005, 2]]])
        model.parts.return_value = []
        with self.assertRaisesRegex(ValueError, "Missing vista"):
            list(_vista_triangles(model, pose, 32768))

    @unittest.skipUnless(Path("build/generation_height_patch_gpu.exe").exists(), "Optional D3D11 helper")
    def test_opaque_projection_takes_maximum_over_water(self):
        gpu = Path("build/generation_height_patch_gpu.exe")
        base = np.zeros((4096, 4096), "<f4")
        args = (0., 50., 32768)
        plane = render_patches(base, [], gpu, vista=args)
        mesh = np.array([[(0, -2000, z), (0, 2000, z), (2000, 0, z)] for z in (10, 40, -100)])
        result = render_patches(base, [], gpu, vista=(*args, mesh))
        np.testing.assert_array_equal(result[:, :1900], plane[:, :1900])
        self.assertAlmostEqual(result[2048, 3072], 40 - 5, delta=.2)
        with self.assertRaisesRegex(ValueError, "vista triangles"):
            render_patches(base, [], gpu, vista=(*args, mesh[:, :, :2]))
