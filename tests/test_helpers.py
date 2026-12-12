from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from helpers import classify


class HelpersTest(unittest.TestCase):
    @patch("helpers.subprocess.run")
    def test_helper_detection_keeps_real_boxes(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout=(
            "diagnostics\n"
            "1B798F4F99A0B8C8|core/stingray_renderer/helper_units/decals/decal_box\n"
            "659dd9f2c4e110eb|content/env_super_earth/habs/containers/box_02\n"
            "15e08c8f0cdd1e08|content/markers/landing_zone\n"
            "8c32a3b5c1c02873|\n"
        ))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game" / "data").mkdir(parents=True)
            args = (root / "game", root / "fd.exe", root / "cache")
            result = classify(*args)
            self.assertEqual(result["0x1b798f4f99a0b8c8"], "core/stingray_renderer/helper_units/decals/decal_box")
            self.assertIn("0x15e08c8f0cdd1e08", result)
            self.assertIn("0x8c32a3b5c1c02873", result)
            self.assertEqual(result["0x07d297c39e0e01f1"], "beam_flare_volume")
            self.assertNotIn("0x659dd9f2c4e110eb", result)
            self.assertEqual(classify(*args), result)
            run.assert_called_once()

    @patch("helpers.subprocess.run")
    def test_effect_only_unit_also_applies_to_existing_catalogue(self, run):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game" / "data").mkdir(parents=True)
            with patch("helpers._cache_version", return_value="older"):
                (root / "older").mkdir()
                (root / "older" / "helpers-v2.json").write_text('{"0xabc":"known"}')
                result = classify(root / "game", root / "fd.exe", root)
            run.assert_not_called()
            self.assertEqual(result["0xabc"], "known")
            self.assertEqual(result["0x620769fb47f74906"], "fog_volume_plane")
            self.assertEqual(result["0x07d297c39e0e01f1"], "beam_flare_volume")
            self.assertEqual(result["0x9ae6acc3e4785a55"], "content/art_shared/meshes/water_remove_plane")
            self.assertEqual(result["0x7bad9494107a4e9b"], "inverted_scalar_mask_plane")
            self.assertEqual(result["0x11ee988c27bf8040"], "depth_fog_plane")
            self.assertEqual(result["0x5a1af10627dab49c"], "custom_sky_proxy")
            self.assertEqual(result["0x41e8414fb249707f"], "planet_ring_pass")
            self.assertEqual(result["0x17ce3bf66798cdef"], "vista_smoke_pass_01")
            self.assertEqual(result["0x603e0c4c068a8782"], "vista_smoke_pass_02")
            self.assertEqual(result["0x84ccf61fdbd15291"], "landed_ship_shield_pass")
            self.assertEqual(result["0x7ea558204d0ffc29"], "champion_shield_pass")
            # Keep the corresponding physical models, both local pond
            # surfaces, the sun and mixed-material rubble fully available.
            for key in ("0xf5f3207ca1b3a5d6", "0xda40bb347c7447f2", "0x706528f935cde9e3",
                        "0x9894214b0a055659", "0xe6beed40eb8deb78", "0x8129ebed6765f2d5"):
                self.assertNotIn(key, result)
