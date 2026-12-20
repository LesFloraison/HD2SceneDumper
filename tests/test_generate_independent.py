from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import generate_independent as independent
import export_scene
from generation_scatter import RECORD
from generation_seed import load_seed
from generation_scatter_rules import SANDY_DEFAULT

SPECIES = tuple((row[0], row[3] in (0, 3)) for row in SANDY_DEFAULT)


class IndependentTests(unittest.TestCase):
    def setUp(self):
        self.seed = load_seed(Path(__file__).resolve().parents[1]/"examples/seeds/20261213_020622_348.json")

    def test_custom_config_reaches_export_without_changing_saved_settings(self):
        def generate(seed, directory, settings, tools, output, **kwargs):
            self.assertEqual(directory, custom)
            output.mkdir()
            (output/"scene.json").write_text('{"source":"independent_generation","terrain":false}')
            return {}

        def prepare(scene, source, folder, cfg, report, level):
            self.assertEqual(cfg["independent_config"], custom.resolve())
            folder.mkdir()
            return {}

        with (tempfile.TemporaryDirectory() as td, patch("builtins.print"),
              patch.object(independent, "__file__", str(Path(td)/"generate_independent.py")),
              patch.object(independent, "scene_inputs", return_value=(self.seed, None, None)),
              patch.object(independent, "run", side_effect=generate),
              patch.object(export_scene, "ROOT", Path(td)),
              patch.object(export_scene, "queue", side_effect=nullcontext),
              patch.object(export_scene, "prepare", side_effect=prepare) as decode,
              patch.object(export_scene, "finish_import",
                           side_effect=lambda cfg, folder, report: report.update(verified=True)) as finish):
            custom = Path("custom tables")
            settings = Path(td)/"settings.json"
            settings.write_text('{"independent_config":"previous"}')
            for mode in ("--ue", "--prepare-only"):
                args = ["generate_independent.py", "--seed", self.seed, "--config", str(custom),
                        "--output", str(Path(td)/mode[2:]), mode]
                with patch("sys.argv", args):
                    independent.main()
            self.assertEqual(decode.call_count, 2)
            finish.assert_called_once()
            self.assertEqual(settings.read_text(), '{"independent_config":"previous"}')

    def test_optional_sky_clock_and_player_slots(self):
        context = dict(war_time_at_start=100, mission_start_elapsed_ms=500,
                       view_elapsed_ms=1002, territory_index=4, active_sky_slots=[1, 3])
        fields = dict(planet_settings=13, flag_c5=1)
        with patch.object(independent, "GenerationConfig") as config:
            self.assertEqual(independent.sky_inputs(config, fields, None), {})
            config.territory.return_value.u32.return_value = 1
            self.assertEqual(independent.sky_inputs(config, fields, context),
                             dict(war_seconds=101.002, sky_start_seconds=100.5, territory_index=4))
            config.territory.assert_called_once_with(13, 4)
            for bad in (dict(view_elapsed_ms=499), dict(war_time_at_start=True), dict(territory_index=-1),
                        dict(active_sky_slots=[3, 3]), dict(active_sky_slots=[4]), dict(sun_color=[1.]*3)):
                with self.assertRaises(ValueError):
                    independent.sky_inputs(config, fields, dict(context, **bad))
            config.territory.return_value.u32.return_value = 0
            with self.assertRaises(ValueError):
                independent.sky_inputs(config, fields, context)

    def test_species_gating_and_counts(self):
        records = np.zeros(3, RECORD)
        records["id"] = SANDY_DEFAULT[0][0]
        species = independent._species(records, SPECIES)
        self.assertEqual(sum(r["count"] for r in species), 3)
        self.assertEqual(species[0]["count"], 3)
        self.assertEqual(species[-1]["status"], "filtered")
        missing = independent._species(records, SPECIES, {SPECIES[0][0]})[0]
        self.assertEqual((missing["count"], missing["status"], missing["cell_size_assumed"]),
                         (3, "missing", True))
        for key in (SANDY_DEFAULT[-1][0], 0):
            records["id"][0] = key
            with self.assertRaises(ValueError):
                independent._species(records, SPECIES)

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
        proc["id"] = SANDY_DEFAULT[0][0]
        static = np.zeros(1, RECORD)
        static["id"] = 322
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(independent, "GenerationConfig") as factory,
              patch.object(independent, "rules_for", return_value=SimpleNamespace(
                  species=SPECIES, biome="sandy")) as select,
              patch.object(independent, "projectors", return_value=["sandy_planet_specific_projector"]),
              patch.object(independent, "generate", return_value=proc) as scatter,
              patch.object(independent, "sky_scene", return_value=(
                  {"source": "planet_settings", "weather": {"cycle_seconds": 90}},
                  [dict(id=5, sky_slot=2)])) as sky,
              patch.object(independent, "annotate_visibility") as visibility,
              patch.object(independent, "_models", return_value={55: (32, 31)}),
              patch.object(independent, "scene_layers", return_value=({}, {0: 17})),
              patch.object(independent, "level_units", return_value=[dict(id=1), dict(id=2)]),
              patch.object(independent, "prefab_scene", return_value=([dict(id=3)], static, 7)) as prefab,
              patch.object(independent, "cull_units", return_value=([dict(id=1)], [dict(id=3)])),
              patch.object(independent, "marker_units", return_value=[dict(id=4)]) as markers):
            root = Path(temp)
            cfg = factory.return_value
            cfg.directory = root/"data"
            cfg.records.return_value = [cfg]
            cfg.u64.return_value = 55
            cfg.planet.return_value.u64.side_effect = {0xb0: 0x111, 0x360: 0x222}.__getitem__
            cfg.region.return_value.f32.return_value = 0.
            material = object()
            fields = dict(race=3, planet_settings=10)
            counts = independent.snapshot(cfg, fields, row, terrain, material, {}, root, active_sky_slots=[2], forge_credits_chance=22)
            select.assert_called_once_with(cfg, fields, [51, 53, 54], {})
            self.assertIs(scatter.call_args.kwargs["species_rules"], select.return_value)
            self.assertEqual(scatter.call_args.args, (terrain.height, material, terrain.zone))
            self.assertEqual(scatter.call_args.kwargs["radius_m"], 680.)
            self.assertIs(prefab.call_args.args[4], terrain.placement)
            self.assertEqual(prefab.call_args.kwargs["first_id"], 3)
            self.assertEqual(prefab.call_args.kwargs["extra_layers"], {0: 17})
            self.assertEqual(counts["additional_exploration_layers"], 1)
            self.assertIs(markers.call_args.kwargs["height"], terrain.height)
            self.assertIs(markers.call_args.kwargs["levels"], terrain.levels["levels"])
            self.assertEqual(markers.call_args.kwargs["level_dir"], root/"levels")
            self.assertIs(markers.call_args.kwargs["generation_settings"], cfg)
            self.assertEqual(markers.call_args.kwargs["forge_credits_chance"], 22)
            self.assertEqual(counts["marker_units"], 1)
            self.assertEqual(sky.call_args.args[4], 5)
            self.assertEqual(counts["sky_units"], 1)
            self.assertEqual(sky.call_args.args[3], 111)
            self.assertEqual(json.loads((root/"sky.json").read_bytes())["weather"]["cycle_seconds"], 90)
            scene = json.loads((root/"scene.json").read_text())
            self.assertEqual(scene["source"], "independent_generation")
            self.assertNotIn("session", scene)
            self.assertEqual([r["id"] for r in scene["units"]], [1, 3, 4, 5, 6])
            visibility.assert_called_once_with(cfg, {"cycle_seconds": 90}, scene["units"],
                                               root/"visibility"/"generated_entities.dl_bin")
            self.assertIs(scene["units"][-2]["sky_active"], True)
            self.assertEqual(scene["units"][-1]["hash"], "0x0000000000000037")
            self.assertEqual(scene["units"][-1]["pose"], np.eye(4).ravel().tolist())
            self.assertEqual((root/"scatter.bin").read_bytes(), proc.tobytes()+static.tobytes())
            meta = json.loads((root/"terrain.json").read_text())
            self.assertEqual(meta["scatter_count"], 3)
            self.assertEqual(meta["zone_palette"], [51, 53, 54])
            self.assertEqual(meta["asset_grading_entity"], "0x0000000000000111")
            self.assertEqual(meta["weathering_entity"], "0x0000000000000222")
