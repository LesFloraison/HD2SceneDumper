"""Exercise GLB redirects and cache isolation with synthetic Filediver outputs."""
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import glb
import planet_materials as pm
from test_glb import triangle


SOURCE, TARGET, OLD, NEW, RED, BLUE = [f"0x{i:016x}" for i in range(1, 7)]


def model(path, material, image):
    triangle(path)
    obj = glb.Model(path)
    mat = obj.doc["materials"][0]
    mat["extras"] = dict(filediver_material_name=material)
    mat["pbrMetallicRoughness"]["roughnessFactor"] = .2 if material == TARGET else .7
    obj.doc["images"][0]["name"] = image
    body = json.dumps(obj.doc).encode()
    body += b" " * (-len(body) % 4)
    header = struct.pack("<4sIII4s", b"glTF", 2, len(body)+len(obj.bin)+28, len(body), b"JSON")
    path.write_bytes(header + body + struct.pack("<I4s", len(obj.bin), b"BIN\0") + obj.bin)


class PlanetMaterialsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.model = root / "source.unit.glb"
        model(self.model, SOURCE, OLD)
        self.cache = root / "cache"
        self.settings = dict(game=root / "game", filediver=root / "filediver")
        (root / "game" / "data").mkdir(parents=True)
        (root / "filediver").touch()

    def prepare(self, materials, textures):
        terrain = dict(resource_overrides=dict(material=materials, texture=textures))
        (self.root / "terrain.json").write_text(json.dumps(terrain))
        report = {}
        planet = pm.prepare_planet_materials(self.root, self.settings, self.cache,
                                             {("unit", "test"): self.model}, {}, report)
        row = glb.convert_model(self.model, "unit", "SM_test", self.root, planet=planet)["materials"][0]
        return row, report.get("glb_overrides")

    @staticmethod
    def extract(game, fd, directory, kind, pattern, *args):
        if kind == "material":
            model(directory / (pattern + ".material.glb"), pattern, NEW)
        else:
            color = {RED: (255, 0, 0), BLUE: (0, 0, 255)}[pattern]
            Image.new("RGB", (1, 1), color).save(directory / (pattern + ".png"))

    @patch("planet_materials._run")
    def test_planet_specific_sampler_using_one_material_cache(self, run):
        run.side_effect = self.extract
        original = self.model.read_bytes()
        first, stats = self.prepare({SOURCE: TARGET}, {NEW: RED})
        second, other = self.prepare({SOURCE: TARGET}, {NEW: BLUE})
        again, repeated = self.prepare({SOURCE: TARGET}, {NEW: RED})
        self.assertEqual(run.call_count, 3)
        self.assertEqual((again, repeated), (first, stats))
        self.assertEqual(first["material_override"], dict(source=SOURCE, target=TARGET))
        self.assertEqual(first["texture_overrides"], {NEW: RED})
        self.assertEqual((first["roughness"], second["roughness"]), (.2, .2))
        self.assertNotEqual(first["key"], second["key"])
        self.assertNotEqual(stats["signature"], other["signature"])
        for row, expected in ((first, (255, 0, 0)), (second, (0, 0, 255))):
            with Image.open(row["albedo"]) as im:
                self.assertEqual(im.getpixel((0, 0)), expected)
        self.assertEqual(self.model.read_bytes(), original)
        plain, stats = self.prepare({}, {})
        self.assertIsNone(stats)
        self.assertEqual(plain["roughness"], .7)
        with Image.open(plain["albedo"]) as im:
            self.assertEqual(im.getpixel((0, 0)), (40, 60, 80))

    @patch("planet_materials._run")
    def test_direct_texture_cache_rejects_bad_png_and_invalidates_after_patch(self, run):
        run.side_effect = self.extract
        first, _ = self.prepare({}, {OLD: RED})
        self.assertNotIn("material_override", first)
        self.assertEqual(first["texture_overrides"], {OLD: RED})
        next(self.cache.rglob(RED + ".png")).write_bytes(b"truncated")
        self.assertEqual(self.prepare({}, {OLD: RED})[0], first)
        (self.settings["game"] / "data" / "package").touch()
        self.assertEqual(self.prepare({}, {OLD: RED})[0], first)
        self.assertEqual(run.call_count, 3)

    @patch("planet_materials._run")
    def test_missing_resource_and_untrusted_filter(self, run):
        with self.assertRaisesRegex(ValueError, "resource IDs"):
            self.prepare({SOURCE: "*"}, {})
        run.assert_not_called()
        with self.assertLogs("planet_materials", level="WARNING"):
            rec, stats = self.prepare({SOURCE: TARGET}, {})
        self.assertEqual(rec["roughness"], .7)
        self.assertNotIn("material_override", rec)
        self.assertEqual(stats["missing_materials"], [TARGET])

    def test_texture_channels(self):
        pixels = np.array([[[106, 88, 135, 126], [255, 255, 3, 4]]], dtype="u1")
        np.testing.assert_array_equal(pm._channels(pixels, "normal"), [[[106, 167, 247], [255, 0, 0]]])
        np.testing.assert_array_equal(pm._channels(pixels, "orm"), [[[135, 88, 126], [3, 255, 4]]])
        with self.assertRaises(ValueError):
            pm._channels(pixels[:, :, :3], "orm")

    @patch("planet_materials._run")
    def test_replacement_preserves_speedtree_decoding(self, run):
        run.side_effect = self.extract
        with patch("speedtree_materials.apply_speedtree") as decode:
            source = self.root / "source.speedtree.glb"
            model(source, SOURCE, OLD)
            targets = pm._replacement_models(None, None, self.root, {TARGET})
            planet = pm.PlanetMaterials({SOURCE: TARGET}, {}, {TARGET: glb.Model(targets[TARGET])}, {})
            glb.convert_model(source, "speedtree", "SM_tree", self.root, planet=planet)
            self.assertEqual(decode.call_args.args[2]["filediver_material_name"], TARGET)
