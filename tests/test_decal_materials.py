import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import decal_materials as dm


MATERIAL = "0x0412207e09630250"
MAP = "0xe8f371f206dd1912"


def scorch_bytes():
    # Minimal one-texture material. Order of the two parameters is arbitrary.
    data = bytearray(196)
    struct.pack_into("<I", data, 0, 0x120)
    struct.pack_into("<Q", data, 24, int(dm._SCORCH, 16))
    struct.pack_into("<I", data, 64, 1)
    struct.pack_into("<I", data, 104, 2)
    struct.pack_into("<I", data, 120, 8)
    struct.pack_into("<IQ", data, 136, dm._thin("color_map"), int(MAP, 16))
    struct.pack_into("<5I", data, 148, 0, 0, dm._thin("alpha_multiplier"), 4, 0)
    struct.pack_into("<5I", data, 168, 0, 0, dm._thin("tex_is_greyscale"), 0, 0)
    struct.pack_into("<ff", data, 188, 0, .5)
    return data


class DecalMaterialTests(unittest.TestCase):
    def test_decode_raw_material_and_reject_inconsistent_tables(self):
        base, maps, params = dm._material(scorch_bytes())
        self.assertEqual(base, dm._SCORCH)
        self.assertEqual(maps, {"color_map": MAP})
        self.assertEqual(params, {"tex_is_greyscale": 0, "alpha_multiplier": .5})
        for at, fmt, value in ((0, "I", 0), (24, "Q", 33), (64, "I", 0xffffffff),
                               (104, "I", 1), (120, "I", 3), (136, "I", 1), (140, "Q", 0),
                               (160, "I", 8), (176, "I", dm._thin("alpha_multiplier")), (188, "f", np.nan)):
            data = scorch_bytes()
            struct.pack_into("<" + fmt, data, at, value)
            with self.subTest(at=at), self.assertRaises(ValueError):
                dm._material(data)

    def test_scorch_preserves_black_and_uses_alpha_instead_of_red(self):
        base, _, params = dm._material(scorch_bytes())
        pixels = np.array([[[0, 0, 0, 220], [0, 0, 0, 0]]], dtype="u1")
        rgba, notes = dm._bake(base, {"color_map": pixels}, params)
        self.assertEqual(rgba.tolist(), [[[0, 0, 0, 110], [0, 0, 0, 0]]])
        self.assertIn("angle_and_depth_fade_omitted", notes)
        with self.assertRaises(ValueError):
            dm._bake(base, {"color_map": pixels}, params | {"tex_is_greyscale": 1})

    def test_standard_uses_red_opacity_at_its_own_resolution(self):
        images = dict(base_color_metal_map=np.array([[[51, 91, 46, 7]]], dtype="u1"),
                      opacity_clip_map=np.array([[[128, 13, 75], [220, 80, 0]]], dtype="u1"))
        params = dict(base_color_opacity=.5, uv_offset=(0, 0), uv_scale=(1, 1), use_parallax=1)
        rgba, notes = dm._bake(dm._STANDARD, images, params)
        self.assertEqual(rgba.tolist(), [[[51, 91, 46, 64], [51, 91, 46, 110]]])
        self.assertIn("view_dependent_parallax_omitted", notes)
        with self.assertRaises(ValueError):
            dm._bake(dm._STANDARD, images, params | {"uv_scale": (2, 1)})

    def test_atlas_reads_vector_parameters_and_crops_selected_block(self):
        # Two-cell span starting at index 2, offset by one whole texture.
        data = bytearray(136 + 12 + 4*20 + 24)
        struct.pack_into("<I", data, 0, 0x120)
        struct.pack_into("<Q", data, 24, int(dm._ATLAS, 16))
        struct.pack_into("<I", data, 64, 1)
        struct.pack_into("<I", data, 104, 4)
        struct.pack_into("<I", data, 120, 24)
        struct.pack_into("<IQ", data, 136, 0xe1d19c8f, int(MAP, 16))
        fields = [(0, 0xf14b756c, 0), (0, 0x29d1f98d, 4), (1, 0xfe83d8dc, 8), (1, 0x85c1a314, 16)]
        for i, (kind, name, offset) in enumerate(fields):
            struct.pack_into("<5I", data, 148 + 20*i, kind, 0, name, offset, 0)
        struct.pack_into("<6f", data, 228, 2, 2, 1, 1, 1, 1)
        base, maps, params = dm._material(data)
        self.assertEqual(maps, {"color_map": MAP})
        color = np.arange(4*8*4, dtype="u1").reshape(4, 8, 4)
        rgba, _ = dm._bake(base, dict(color_map=color), params)
        np.testing.assert_array_equal(rgba, color[:2, 4:])
        rgba, _ = dm._bake(base, dict(color_map=color), params | {"atlas_select": 8})
        np.testing.assert_array_equal(rgba, color[2:, :4])
        for invalid in ({"atlas_select": 3}, {"atlas_select": 16}, {"Atlas_size_ratio": 1.5},
                        {"selected_offset": (.5, 1)}, {"selected_scale": (1, 2)}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                dm._bake(base, dict(color_map=color), params | invalid)

    def test_parallax_atlas_uses_linear_luminance_and_separate_color_strength(self):
        color = np.zeros((4, 4, 4), dtype="u1")
        color[2, 3] = [255, 0, 0, 200]
        params = dict(atlas_select=11, Atlas_size_ratio=1, luminosity_opacity=.5, depth=.027)
        rgba, notes = dm._bake(dm._POM_BLEND, dict(color_map=color), params)
        self.assertEqual(rgba.tolist(), [[[127, 127, 127, 100]]])
        self.assertIn("view_dependent_parallax_omitted", notes)
        for image in (color[..., :3], color[1:]):
            with self.assertRaises(ValueError):
                dm._bake(dm._POM_BLEND, dict(color_map=image), params)

    def test_scaled_atlas_offsets_before_scale_and_wraps_across_the_entire_image(self):
        color = np.arange(4*4*4, dtype="u1").reshape(4, 4, 4)
        params = dict(atlas_select=0, Atlas_size_ratio=4, selected_scale=(.5, 2),
                      selected_offset=(1, .25))
        rgba, notes = dm._bake(dm._SCALED_ATLAS, dict(color_map=color), params)
        # Offset U by one then scale by 1/2, selecting the right half.
        # Offset V by 1/4 then double, starting at row 2, repeating twice.
        np.testing.assert_array_equal(rgba, color[[2, 3, 0, 1, 2, 3, 0, 1], 2:])
        self.assertIn("wrapped_projection_mip_zero", notes)
        single = dict(atlas_select=5, Atlas_size_ratio=1, selected_scale=(1, 1), selected_offset=(0, 0))
        np.testing.assert_array_equal(dm._scaled_atlas(color, single), color[1:2, 1:2])
        for bad in (dict(atlas_select=16), dict(Atlas_size_ratio=0), dict(selected_offset=(1, np.nan)),
                    dict(selected_scale=(0, 1)), dict(selected_scale=(100000, 1))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dm._scaled_atlas(color, params | bad)

    def test_scaled_atlas_wrap_filters_rgb_in_linear_space_without_gamma_on_alpha(self):
        color = np.zeros((4, 4, 4), dtype="u1")
        color[:, 0] = [255, 255, 255, 200]
        params = dict(atlas_select=0, Atlas_size_ratio=4, selected_scale=(1, 1),
                      selected_offset=(.125, 0))
        rgba = dm._scaled_atlas(color, params)
        self.assertEqual(rgba[0, 0].tolist(), [188, 188, 188, 100])
        self.assertEqual(rgba[0, -1].tolist(), [188, 188, 188, 100])
        self.assertFalse(rgba[:, 1:3].any())

    def test_line_uses_straight_color_and_alpha_and_rejects_unknown_variants(self):
        color = np.array([[[198, 199, 181, 0], [198, 199, 181, 231]]], dtype="u1")
        params = dict(use_normal_map=0, use_normal_map_alpha=0, alpha_multiplier=1)
        rgba, notes = dm._bake(dm._LINE, dict(color_map=color), params)
        np.testing.assert_array_equal(rgba, color)
        self.assertIn("instance_opacity_default", notes)
        for bad in (dict(use_normal_map=1), dict(use_normal_map_alpha=1), dict(alpha_multiplier=.5)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dm._bake(dm._LINE, dict(color_map=color), params | bad)

    def test_scalar_opacity_ramps_gradient_rows_and_dryness(self):
        lut = np.zeros((2, 64, 4), dtype="u1")
        lut[0, :, 0] = 255
        lut[1, :, 0] = 64
        field = np.array([[[0, 0, 0], [102, 0, 0], [153, 0, 0], [204, 255, 0], [255, 255, 0]]], dtype="u1")
        images = dict(blood_scalar_field=field, blood_tiler=np.full((1, 1, 3), 128, dtype="u1"), blood_lut=lut)
        params = dict(base_color_opacity=1, scalar_field_cutoff=.375, second_opacity_start=.6,
                      second_opacity_min=.5, second_opacity_influence=1, tiling_factor=1, dryness_amount=0)
        rgba, _ = dm._bake(dm._BLOOD, images, params)
        np.testing.assert_allclose(rgba[0, :, 3], [0, 64, 128, 191, 255], atol=1)
        self.assertEqual(rgba[0, :, 0].tolist(), [255, 255, 255, 137, 137])
        dry, _ = dm._bake(dm._BLOOD, images, params | {"dryness_amount": .5})
        self.assertLess(dry[0, -1, 0], rgba[0, -1, 0])
        np.testing.assert_array_equal(rgba[..., 3], dry[..., 3])
        with self.assertRaises(ValueError):
            dm._bake(dm._BLOOD, images, params | {"second_opacity_start": 1})

    def test_only_requested_materials_and_visible_maps_are_written(self):
        alpha = 220

        def extract(game, tool, folder, kind, pattern, *args):
            if kind == "material":
                self.assertEqual(pattern, MATERIAL)
                (folder / (MATERIAL + ".material.main")).write_bytes(scorch_bytes())
            else:
                self.assertEqual(pattern, MAP)
                Image.new("RGBA", (2, 2), (0, 0, 0, alpha)).save(folder / (MAP + ".png"))

        config = dict(game="game", filediver="tool")
        report = {"bindings": [{"slot": "0x130f2a92", "material": MATERIAL},
                               {"slot": "0x130f2a92", "material": "*"},
                               {"slot": "other", "material": MAP}]}
        with TemporaryDirectory() as tmp, patch("decal_materials._run", side_effect=extract) as run:
            out = Path(tmp)
            self.assertEqual(dm.prepare_decals(config, out, {"bindings": []}), {})
            run.assert_not_called()
            materials = dm.prepare_decals(config, out, report)
            self.assertEqual(run.call_count, 2)
            row = json.loads(json.dumps(materials, allow_nan=False))[MATERIAL]
            self.assertTrue(row["approximate"])
            self.assertEqual((row["key"], row["opacity"]), ("M_Decal_0412207e09630250", 1))
            with Image.open(row["albedo"]) as im:
                self.assertEqual(im.getpixel((0, 0)), (0, 0, 0, 110))
            alpha = 0
            self.assertEqual(dm.prepare_decals(config, out, report), {})
            self.assertEqual(len(list(out.iterdir())), 1)
