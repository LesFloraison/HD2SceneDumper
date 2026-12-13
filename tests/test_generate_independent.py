import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import generate_independent as independent
from generation_scatter import RECORD
from generation_seed import load_seed
from stingray_hash import id_string64


class IndependentTests(unittest.TestCase):
    def setUp(self):
        self.seed = load_seed(Path(__file__).resolve().parents[1]/"examples/seeds/20261213_020622_348.json")

    def test_species_gating_and_counts(self):
        records = np.zeros(3, RECORD)
        records["id"] = independent.SANDY_DEFAULT[0][0]
        species = independent._species(records, 3)
        self.assertEqual(sum(r["count"] for r in species), 3)
        self.assertEqual(species[0]["count"], 3)
        self.assertEqual(species[-1]["status"], "filtered")
        for key in (independent.SANDY_DEFAULT[-1][0], 0):
            records["id"][0] = key
            with self.assertRaises(ValueError):
                independent._species(records, 3)

    def test_output_must_be_new(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(independent, "GenerationConfig") as config:
            config.return_value.parameters.return_value = {"region_name": "region_sandy_mountain_islands"}
            with self.assertRaises(FileExistsError):
                independent.run(self.seed, Path(temp), {}, Path(temp), Path(temp))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_reject_wrong_region_before_creating_output(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(independent, "GenerationConfig") as config:
            config.return_value.parameters.return_value = {"region_name": "other"}
            with self.assertRaises(ValueError):
                independent.run(self.seed, Path(temp), {}, Path(temp), Path(temp)/"output")
            self.assertFalse((Path(temp)/"output").exists())

    def test_interchange_uses_generated_arrays_and_independent_ids(self):
        terrain = SimpleNamespace(levels={"level_count": 1, "levels": [{}]}, labels=[51, 54, 53],
                                  height=object(), zone=object(), placement=object())
        params = dict(world=2048, fraction=.6640625, region_id=49)
        row = dict(parameters=params, seed=111, locations=[])
        proc = np.zeros(2, RECORD)
        proc["id"] = independent.SANDY_DEFAULT[0][0]
        static = np.zeros(1, RECORD)
        static["id"] = 322
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(independent, "GenerationConfig") as factory,
              patch.object(independent, "generate", return_value=proc) as scatter,
              patch.object(independent, "level_units", return_value=[dict(id=1), dict(id=2)]),
              patch.object(independent, "prefab_scene", return_value=([dict(id=3)], static, 7)) as prefab,
              patch.object(independent, "cull_units", return_value=([dict(id=1)], [dict(id=3)])),
              patch.object(independent, "marker_units", return_value=[dict(id=4)]) as markers):
            root = Path(temp)
            cfg = factory.return_value
            cfg.directory = root/"data"
            cfg.planet.return_value.u32.return_value = id_string64("sandy") >> 32
            cfg.region.return_value.f32.return_value = 0.
            material = object()
            fields = dict(race=3, planet_settings=10)
            counts = independent.snapshot(cfg, fields, row, terrain, material, {}, root)
            self.assertEqual(scatter.call_args.args, (terrain.height, material, terrain.zone))
            self.assertEqual(scatter.call_args.kwargs["radius_m"], 680.)
            self.assertIs(prefab.call_args.args[4], terrain.placement)
            self.assertEqual(prefab.call_args.kwargs["first_id"], 3)
            self.assertIs(markers.call_args.kwargs["height"], terrain.height)
            self.assertEqual(counts["marker_units"], 1)
            scene = json.loads((root/"scene.json").read_text())
            self.assertEqual(scene["source"], "independent_generation")
            self.assertNotIn("session", scene)
            self.assertEqual([r["id"] for r in scene["units"]], [1, 3, 4])
            self.assertEqual((root/"scatter.bin").read_bytes(), proc.tobytes()+static.tobytes())
            meta = json.loads((root/"terrain.json").read_text())
            self.assertEqual(meta["scatter_count"], 3)
            self.assertEqual(meta["zone_palette"], [51, 53, 54])
