from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from cape_material import apply_cape
from glb import Model


class CapeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "job"
        self.folder.mkdir()
        (self.root/"images").mkdir()
        self.model = Model.__new__(Model)
        self.model.path = self.root / "fixture.unit.glb"
        self.extra = dict(filediver_material_name="content/fac_helldivers/capes/materials/m_standard_medium_cape",
                          palette_slot=[0], base_data=0, id_masks_array=1, cape_scalar_fields=2,
                          cape_gradient=3, material_lut=4, cape_lut=5)
        self.mat = dict(extras=self.extra, normalTexture=dict(index=0), pbrMetallicRoughness={})
        names = ["0x92a291fe4a66fca9", "0x9c5191fb9eea4bf7", "0xd1114c147542963a",
                 "0xf37a4e756300ab32", "0xa52382a8e96628da", "0x980ffc1d56ece0e8"]
        self.images = [dict(name=n, uri=f"images/{i:032x}.png") for i, n in enumerate(names)]
        self.model.doc = dict(images=self.images, textures=[dict(source=i) for i in range(6)],
                              materials=[self.mat])
        self.paths = [self.root/item["uri"] for item in self.images]
        Image.new("RGBA", (4, 4), (112, 131, 245, 127)).save(self.paths[0])
        Image.new("RGB", (1, 1), "white").save(self.paths[1])
        Image.new("RGB", (4, 4)).save(self.paths[2])
        Image.new("RGBA", (1, 1)).save(self.paths[3])
        lut = Image.new("RGBA", (23, 5))
        lut.putpixel((0, 0), (60, 60, 60, 255))
        lut.putpixel((0, 1), (170, 159, 49, 255))
        lut.save(self.paths[4])

    def test_material_uses_first_swatch_and_preserves_normal(self):
        rec = self.model.material(0, self.folder)
        self.assertEqual(rec["source"], "cape_lut_base")
        self.assertTrue(rec["approximate"])
        self.assertEqual(Path(rec["normal"]).read_bytes(), self.paths[0].read_bytes())
        with Image.open(rec["albedo"]) as img:
            self.assertEqual(img.size, (1, 1))
            self.assertEqual(img.getpixel((0, 0)), (60, 60, 60, 255))
        del self.mat["normalTexture"]
        self.assertEqual(self.model.material(0, self.folder), rec)

    def test_explicit_colors_take_priority(self):
        self.mat["pbrMetallicRoughness"]["baseColorFactor"] = [.1, .2, .3, 1]
        rec = self.model.material(0, self.folder)
        self.assertNotIn("albedo", rec)
        self.assertEqual(rec["color"], [.1, .2, .3, 1])
        rec = dict(albedo="existing")
        self.assertFalse(apply_cape(self.model, rec, self.extra, self.folder))
        self.assertEqual(rec, dict(albedo="existing"))

    def test_unknown_material_or_maps_keep_previous_fallback(self):
        for field, value in [("filediver_material_name", "other"), ("palette_slot", [1]),
                             ("base_data", -1), ("material_lut", 22), ("cape_gradient", False)]:
            with self.subTest(field=field):
                self.assertFalse(apply_cape(self.model, {}, self.extra | {field: value}, self.folder))
        self.images[0]["name"] = "unknown"
        self.assertFalse(apply_cape(self.model, {}, self.extra, self.folder))
        self.assertFalse(list(self.folder.iterdir()))

    def test_rejects_nonplaceholder_or_changed_palette(self):
        for i in (1, 2, 3, 4):
            with self.subTest(texture=i):
                original = self.paths[i].read_bytes()
                with Image.open(self.paths[i]) as img:
                    changed = img.copy()
                changed.putpixel((0, 0), (17, 31, 43))
                changed.save(self.paths[i])
                self.assertFalse(apply_cape(self.model, {}, self.extra, self.folder))
                self.paths[i].write_bytes(original)
        self.assertFalse(list(self.folder.iterdir()))
