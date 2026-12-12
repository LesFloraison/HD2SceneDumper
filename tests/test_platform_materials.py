from pathlib import Path
import re
import tempfile
import unittest

import numpy as np
from PIL import Image

import platform_materials as platform


class PlatformModel:
    def __init__(self, material):
        self.extra = dict(platform._COMMON, **platform._PARAMS[material],
                          filediver_material_name=material, pattern_data=0, surface_data_array=1)
        self.doc = dict(textures=[{"source": 0}, {"source": 1}],
                        images=[{"name": platform._PATTERN[material]}, {"name": platform._SURFACE}])
        self.pattern = np.tile(np.array([25, 100, 203, 12], dtype="u1"), (2, 2, 1))
        self.stack = np.arange(32, dtype="u1").reshape(4, 2, 4)

    def _read_image(self, index):
        return (self.pattern, self.stack)[index]

    def texture(self, index, directory):
        path = directory / (self.doc["images"][index]["name"] + ".png")
        Image.fromarray(self._read_image(index)).save(path)
        return str(path)


class PlatformTests(unittest.TestCase):
    def test_both_variants_share_first_slice_and_preserve_pattern_channels(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for material, side in (("0xd4436dd934a3ca1c", False), ("0xc26474849ec3ac17", True)):
                model = PlatformModel(material)
                record = {"color": [1, 1, 1, 1]}
                self.assertTrue(platform.apply_platform(model, record, model.extra, directory))
                self.assertEqual(record["source"], "platform_pattern")
                self.assertTrue(record["approximate"])
                self.assertNotIn("albedo", record)
                self.assertEqual(record["color"], model.extra["base_color"] + [1])
                self.assertIs(record["platform"]["side"], side)
                for key, expected in (("pattern", model.pattern), ("surface", model.stack[:2])):
                    with Image.open(record["platform"][key]) as image:
                        np.testing.assert_array_equal(np.asarray(image), expected)
            self.assertEqual(len(list(directory.iterdir())), 3)

    def test_rejects_unverified_resources_or_overrides_without_editing_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = PlatformModel(platform._TOP)
            for change in (dict(filediver_material_name="other"), dict(material_surface=[1]),
                           dict(pattern_data=1), dict(surface_data_array=-1), dict(pattern_data=False),
                           dict(pattern_tiling=[.5]), dict(base_color=[1, 0, 1]), dict(roughness_surface=[0])):
                record = {"source": "constant"}
                self.assertFalse(platform.apply_platform(model, record, model.extra | change, tmp))
                self.assertEqual(record, {"source": "constant"})
            self.assertFalse(platform.apply_platform(model, {"albedo": "other.png"}, model.extra, tmp))
            model.doc["images"][0]["name"] = platform._PATTERN[platform._SIDE]
            self.assertFalse(platform.apply_platform(model, {}, model.extra, tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_rejects_invalid_packed_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = PlatformModel(platform._SIDE)
            for stack in (model.stack[:2], model.stack[:, :, :3], model.stack[:, :, 0]):
                model.stack = stack
                self.assertFalse(platform.apply_platform(model, {}, model.extra, tmp))
            model = PlatformModel(platform._SIDE)
            model.pattern = model.pattern[:, :, :3]
            self.assertFalse(platform.apply_platform(model, {}, model.extra, tmp))

    def test_compiled_tints_and_roughness_match_guarded_settings(self):
        shader = Path(__file__).resolve().parents[1] / "UE/Source/SceneDumper/PlatformProjection.inl"
        variants = shader.read_text(encoding="utf-8").split("#if HD2_PLATFORM_SIDE")[1].split("#endif")[0]
        for material, block in zip((platform._SIDE, platform._TOP), variants.split("#else"), strict=True):
            params = platform._PARAMS[material]
            colors = re.findall(r"Tint = float3\(([^)]+)\)", block)
            self.assertEqual([list(map(float, color.split(","))) for color in colors],
                             [params[k] for k in ("base_color", "secondary_color", "tertiary_color")])
            rough = float(re.search(r"roughScale = ([.\d]+)", block)[1])
            self.assertEqual([rough], params["roughness_pattern"])
            self.assertEqual([rough], params["roughness_surface"])
