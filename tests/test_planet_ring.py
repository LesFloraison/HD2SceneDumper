"""Only render a sky ring backed by a correlated orbit and a supported LUT."""
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from generation_config import GenerationConfig
from generation_sky import _evaluate
from planet_ring import DISC, DEFAULT, bind_ring, _frame, _host, _material, _lookup
from scene_lighting import SURFACE_SCALE


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "build/independent-config/data"
MOON = "0x4d0caa61ac02824f"
MATERIAL = "0x8e44640c23dde51c"
TEXTURE = "0x548aec7ee021750d"


def _raw():
    data = bytearray(304)
    struct.pack_into("<Q", data, 24, 0x979fb7aca4285e76)
    struct.pack_into("<I", data, 64, 1)
    struct.pack_into("<I", data, 104, 4)
    struct.pack_into("<IQ", data, 136, 0x7a21f5d2, int(TEXTURE, 16))
    offset = 0
    for i, (key, values) in enumerate(((0xc985395a, (1, .1, 0)), (0x7fa622b1, (.25,)),
                                       (0x32829be8, (0, 1, 1)), (0x51c4d38c, (10, 10, 10)))):
        struct.pack_into("<5I", data, 148+20*i, len(values)-1, 0, key, offset, 0)
        struct.pack_into(f"<{len(values)}f", data, 228+offset, *values)
        offset += 4*len(values)
    return data


def _dds():
    data = bytearray(148)
    data[:4], data[84:88] = b"DDS ", b"DX10"
    struct.pack_into("<III", data, 12, 1, 2, 8)
    struct.pack_into("<4I", data, 128, 28, 3, 0, 1)
    return data + bytes([10, 7, 1, 0, 80, 40, 20, 115])


def _unit(key, radius):
    pose = np.diag([radius, radius, radius, 1.])
    pose[3, :3] = [5, 1, 2]
    return dict(hash=key, meshes=1, level=0, pose=pose.ravel().tolist())


class PlanetRingTest(unittest.TestCase):
    def setUp(self):
        self.host = dict(unit=MOON, radius=.4, index=8, ring=dict(unit=DISC, scale=5., material=MATERIAL))
        self.scene = dict(build=25480438, units=[_unit(MOON, .4), _unit(DISC, 2)])
        self.item = dict(parts=["left", "right"], materials=[dict(source="constant", key="old")])
        self.model = SimpleNamespace(doc=dict(materials=[dict(extras=dict(filediver_material_name=DEFAULT))]))

    def test_binding_preserves_lut_alpha_and_matches_host_wpo(self):
        report = dict(lighting={})
        parent = dict(materials=[dict(extras=dict(filediver_material_name="0x5a07f47ee32c610b"))])
        with (TemporaryDirectory() as td, patch("planet_ring._host", return_value=self.host),
              patch("planet_ring.glb_header", return_value=parent),
              patch("planet_ring._read", side_effect=[_raw(), _dds()]) as read):
            self.assertTrue(bind_ring(self.item, self.model, self.scene, None, {}, ROOT,
                                      {("unit", MOON): "moon"}, Path(td), report))
            self.assertEqual([call.args[2] for call in read.call_args_list], [MATERIAL, TEXTURE])
            slot, = self.item["materials"]
            self.assertEqual((slot["source"], slot["sky_scale"], slot["two_sided"]), ("planet_ring", 1024, True))
            self.assertNotEqual(slot["key"], "old")
            self.assertEqual(slot["planet_ring"]["center"], [5, -1, 2])
            self.assertEqual(slot["planet_ring"]["radiance_scale"], 1.)
            self.assertEqual(slot["planet_ring"]["light_direction"], [0, -1, 1])
            np.testing.assert_allclose(slot["planet_ring"]["emission"], [.25, .025, 0])
            with Image.open(slot["albedo"]) as image:
                self.assertEqual(image.getpixel((1, 0)), (80, 40, 20, 115))

    def test_preview_uses_one_scene_scale_without_baking_into_material(self):
        report = dict(lighting=dict(sky_colors_preview=dict(exposure_adaptation=2.5)))
        parent = dict(materials=[dict(extras=dict(filediver_material_name="0x5a07f47ee32c610b"))])
        with (TemporaryDirectory() as td, patch("planet_ring._host", return_value=self.host),
              patch("planet_ring.glb_header", return_value=parent),
              patch("planet_ring._read", side_effect=[_raw(), _dds()])):
            self.assertTrue(bind_ring(self.item, self.model, self.scene, None, {}, ROOT,
                                      {("unit", MOON): "moon"}, Path(td), report))
        ring = self.item["materials"][0]["planet_ring"]
        self.assertEqual(ring["radiance_scale"], 2.5 * SURFACE_SCALE)
        self.assertEqual(report["lighting"]["planet_ring"]["radiance_scale"], ring["radiance_scale"])
        self.assertEqual(ring["light_color"], [10, 10, 10])
        np.testing.assert_allclose(ring["emission"], [.25, .025, 0])

    def test_bad_geometry_or_missing_mission_stays_hidden(self):
        for units in ([_unit(MOON, .5), _unit(DISC, 2)], self.scene["units"] + [_unit(MOON, .4)]):
            with self.assertRaises(ValueError):
                _frame(dict(units=units), self.host)
        report = dict(lighting={})
        with patch("weathering_resources._capture_fields", return_value=None), patch("planet_ring._read") as read:
            self.assertFalse(bind_ring(self.item, self.model, self.scene, None, {}, ROOT, {}, None, report))
            read.assert_not_called()
        self.assertEqual(report["lighting"]["planet_ring"]["status"], "hidden")
        self.assertEqual(self.item["materials"][0], dict(source="constant", key="old"))

    def test_host_uses_selected_configuration_or_project_default(self):
        with (patch("weathering_resources._capture_fields", return_value={"planet_settings": 42}),
              patch("generation_sky._parameters", return_value={"objects": [self.host]}) as parameters):
            for cfg, expected in (({}, DATA), ({"independent_config": ROOT/"other"}, ROOT/"other/data")):
                self.assertEqual(_host(None, self.scene, cfg, ROOT), self.host)
                self.assertEqual(parameters.call_args.args[0].directory, expected)

    def test_reject_unrelated_program_and_invalid_lut(self):
        data = _raw()
        struct.pack_into("<Q", data, 24, 0xe53e783934477782)
        with self.assertRaises(ValueError):
            _material(data)
        for image in (_dds()[:-1], _dds()[:-1]+bytes([0])):
            with self.assertRaises(ValueError):
                _lookup(image)

    @unittest.skipUnless(DATA.is_dir(), "Needs static game tables")
    def test_gunvald_timed_sky_uses_configured_satellite_and_untimed_sky_has_no_disc(self):
        cfg = GenerationConfig(DATA)
        fields = dict(planet_settings=435094671, planet_name_id=103796783)
        ctx, geometry = _evaluate(cfg, fields, 143, 84000000., 84000000.)
        host, = [o for o in ctx["objects"] if "ring" in o]
        self.assertEqual(host["ring"], self.host["ring"])
        units = [dict(hash=f"0x{k:016x}", meshes=1, level=0, pose=p.ravel()) for k, p in geometry]
        self.assertAlmostEqual(_frame(dict(units=units), host)["radius"], .4)
        self.assertFalse(_evaluate(cfg, fields, None, None, None)[1])

    def test_material_code_compiles(self):
        kits = Path(os.environ.get("ProgramFiles(x86)", "")) / "Windows Kits/10/bin"
        compiler = next(iter(sorted(kits.glob("10.*/x64/dxc.exe"), reverse=True)), None)
        if not compiler:
            self.skipTest("Requires the Windows SDK shader compiler")
        source = (ROOT / "UE/Source/SceneDumper/PlanetRing.inl").read_text()
        body = source.split('TEXT(R"SHADER(')[1].split(')SHADER"')[0]
        with TemporaryDirectory() as td:
            path = Path(td) / "ring.hlsl"
            path.write_text("""float3 RingPosition, RingCenter, RingLight, RingAxis, RingRadiance, RingEmission;
float3 RingRGB;
float RingRadius, RingAlpha, RingRadianceScale;
float3 main() : SV_Target {
""" + body + "}")
            result = subprocess.run([compiler, "-T", "ps_6_0", "-Fo", path.with_suffix(".bin"), path],
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
