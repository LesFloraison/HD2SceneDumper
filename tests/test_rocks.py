import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from rock_materials import binding, slices


CATALOGUE = json.loads((Path(__file__).resolve().parents[1] / "rock_overrides.json").read_text(encoding="utf-8"))


class RockTest(unittest.TestCase):
    def test_specific_over_generic(self):
        def layer(s):
            return dict(verified=True, projector=s+"_projector")
        layers = {1:layer("moor_planet_generic"), 9:layer("moor_arid_planet_specific")}
        self.assertEqual(binding(layers,CATALOGUE["planets"])[1]["albedo"],"0xa2953370f5260ead")
        layers[9] = layer("moor_planet_specific")
        self.assertEqual(binding(layers,CATALOGUE["planets"])[1]["albedo"],"0x1af0775d5f1cf081")

    def test_no_basis_for_guess(self):
        self.assertEqual(binding({},CATALOGUE["planets"]), (None,None))
        layer = dict(verified=True,projector="deciduous_planet_specific_projector")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(binding({9:layer},CATALOGUE["planets"]), (None,None))

    def test_shared_projector_uses_bundled_rules_without_analysis_directory(self):
        table = CATALOGUE["planets"]
        row = table["deciduous"]
        plants = [{"speedtree_id": f"0x{i:016x}", "rules": [{"filter": 0}]} for i in range(4)]
        terrain = dict(projectors=[row["specific"]], species=[{"id": p["speedtree_id"]} for p in plants])
        biome = {"zones": {"default": {"zone_hash": "0x5", "species": plants}}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "HF" / "game"
            config = root / "build" / "independent-config"
            config.mkdir(parents=True)
            (root / "terrain.json").write_text(json.dumps(terrain), encoding="utf-8")
            path = config / "all_biomes_scatter_rules.json"
            rules = {"biomes": {"deciduous": biome}}
            with patch("terrain_materials._CONFIG", config):
                path.write_text(json.dumps(rules), encoding="utf-8")
                self.assertEqual(binding({}, table, root, game), ("deciduous", row))
                rules["biomes"]["coniferous"] = biome
                path.write_text(json.dumps(rules), encoding="utf-8")
                with self.assertLogs(level="WARNING"):
                    self.assertEqual(binding({}, table, root, game), (None, None))

    def test_independent_texture_pair_selects_shared_projector(self):
        table = CATALOGUE["planets"]
        row = table["coniferous"]
        keys = CATALOGUE["source"]["placeholders"]
        textures = {v: row[k] for k, v in keys.items()}
        terrain = dict(projectors=[row["specific"]], resource_overrides=dict(texture=textures))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "terrain.json"
            path.write_text(json.dumps(terrain), encoding="utf-8")
            self.assertEqual(binding({}, table, Path(tmp)), ("coniferous", row))
            textures[keys["normal"]] = "0x0000000000000001"
            path.write_text(json.dumps(terrain), encoding="utf-8")
            with self.assertLogs(level="WARNING"):
                self.assertEqual(binding({}, table, Path(tmp)), (None, None))

    def test_split_does_not_mix_texture_layers(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "atlas.png"
            pixels = np.arange(48, dtype="u1").reshape(6,2,4)
            Image.fromarray(pixels).save(path)
            cuts = slices(path,directory)
            self.assertEqual(len(cuts),3)
            for i, file in enumerate(cuts):
                with Image.open(file) as layer:
                    np.testing.assert_array_equal(np.asarray(layer),pixels[2*i:2*i+2])
            with self.assertRaises(ValueError):
                slices(cuts[0],directory)
