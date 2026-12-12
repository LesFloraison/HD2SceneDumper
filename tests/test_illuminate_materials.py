import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from glb import Model
import illuminate_materials as il


class IlluminateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "output"
        self.folder.mkdir()
        self.model = object.__new__(Model)
        self.model.path = self.root / "unit.glb"
        (self.root / "images").mkdir()
        name = "props/materials/m_il_container_02"
        self.extra = dict(filediver_material_name=il._ROOT + name, surface_tiling=[1], wave_size=[.1],
                          wave_gradient=[.1], emissive_power=[16], wave_speed=[0],
                          emissive_color=[0, .3663, 1], LocalSpace_direction=[0, 0, 1],
                          switch_UVspace_LocalSpace=[1])
        self.surface = il._LINKS[name][0]
        doc = self.model.doc = dict(textures=[], images=[], materials=[dict(extras=self.extra)])
        for index, (key, name) in enumerate(zip(("normal_map", "mask", "emissive", "albedo_array", "normal_array"),
                                                (*il._LINKS[name], il._ALBEDO, il._NORMAL))):
            self.extra[key] = index
            uri = f"images/{index:032x}.png"
            doc["textures"].append(dict(source=index))
            doc["images"].append(dict(name=name, uri=uri))
            Image.new("RGBA", (4, 4), (127, 127, 255, 240)).save(self.root / uri)
        body = json.dumps(doc).encode()
        self.model.path.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 28+len(body), len(body), b"JSON") + body)

    def test_preserve_slice_order_and_alpha(self):
        data = np.empty((5120, 1024, 4), dtype=np.uint8)
        for index, layer in enumerate(np.split(data, 5)):
            layer[:] = [32, 64, 128, index*50]
        paths = il._layers(data, self.folder)
        self.assertEqual(len(set(paths)), 5)
        for index, file in enumerate(paths):
            with Image.open(file) as image:
                self.assertEqual(image.size, (1024, 1024))
                self.assertEqual(image.getpixel((0, 0)), (32, 64, 128, index*50))
        for invalid in (data[:, :, :3], data[:4096]):
            with self.assertRaises(ValueError):
                il._layers(invalid, self.folder)

    def test_staged_ao_and_emission(self):
        def extract(game, fd, out, kind, pattern, *args):
            self.assertEqual((kind, pattern), ("texture", self.surface))
            Image.new("RGBA", (2048, 2048), (127, 127, 48, 240)).save(out / (self.surface + ".png"))

        cfg = dict(game="test", filediver="test")
        models = {("unit", "example"): self.model.path}
        with patch("assets._cache_version", return_value="test"), patch("terrain_materials._run", extract):
            self.assertTrue(il.prepare_illuminate(self.root, cfg, self.folder, models))
        with patch("assets._cache_version", return_value="test"), patch("terrain_materials._run") as run:
            self.assertTrue(il.prepare_illuminate(self.root, cfg, self.folder, models))
            run.assert_not_called()
        Image.new("RGBA", (2048, 2048)).save(self.root / self.model.doc["images"][1]["uri"])
        rec = dict(source="constant")
        with patch.object(il, "_layers", side_effect=[list("abcde"), list("ABCDE")]):
            self.assertTrue(il.apply_illuminate(self.model, rec, self.extra, self.folder))
        self.assertEqual(rec["source"], "illuminate_array")
        self.assertEqual(rec["albedo"], "a")
        self.assertTrue(rec["approximate"])
        data = rec["illuminate"]
        self.assertTrue(data["original_ao"])
        self.assertFalse(data["instance_seed_captured"])
        self.assertFalse(data["wave_time_captured"])
        self.assertEqual(data["tiling_size_gradient"], [1, .1, .1])
        self.assertEqual(data["radiance"], [0, 16*.3663, 16])
        with Image.open(data["base"]) as image:
            self.assertEqual(image.getpixel((0, 0))[2], 48)
        json.dumps(rec, allow_nan=False)

    def test_without_original_ao_never_claim_glb_normal_z_as_occlusion(self):
        rec = dict(source="constant")
        with patch.object(il, "_layers", side_effect=[list("abcde"), list("ABCDE")]):
            self.assertTrue(il.apply_illuminate(self.model, rec, self.extra, self.folder))
        self.assertFalse(rec["illuminate"]["original_ao"])

    def test_unknown_bindings_and_inconsistent_parameters_do_not_claim_shader(self):
        for override in [dict(filediver_material_name="other"), dict(normal_array=3), dict(mask=0),
                         dict(emissive_color=[1, 2]), dict(wave_size=[0]), dict(surface_tiling=[float("nan")]),
                         dict(switch_UVspace_LocalSpace=[0]), dict(LocalSpace_direction=[1, 0, 0])]:
            with self.subTest(override=override):
                rec = dict(source="constant")
                self.assertFalse(il.apply_illuminate(self.model, rec, self.extra | override, self.folder))
                self.assertEqual(rec, dict(source="constant"))
        self.assertFalse(il.apply_illuminate(self.model, dict(source="pbr"), self.extra, self.folder))
