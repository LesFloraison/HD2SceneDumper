import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from generate_independent import scene_inputs
from generation_seed import load_seed
from operation_source import derive_inputs, frozen_war


class OperationSourceTest(unittest.TestCase):
    def setUp(self):
        self.config = Mock()
        self.config.mission_rules = None
        self.config.territory.return_value.u32.return_value = 0
        self.config.planet.return_value.u32.return_value = 0x15d0f65a
        self.operation = dict(warId=801, planetIndex=152, id=2, type=0, jointOperationId=-1,
                              seed=1343994926, difficulty=8, race=3, operationSettingsId=2807074392,
                              missions=[dict(index=2, type=1)])
        self.create = dict(operations=[dict(self.operation, id=10, seed=1234), self.operation])
        self.start = dict(warId=801, planetIndex=152, operationId=2, missionIndex=2, regionIndex=-1,
                          territoryIndex=178, participants=["omitted"])
        self.war = dict(warId=801, warInfo=dict(warId=801, planetPermanentEffects=[],
                                               planetInfos=[dict(index=152, settingsHash=572242261)]),
                        status=dict(warId=801, time=84024080, planetActiveEffects=[dict(index=20)],
                                    activeElectionPolicyEffects=[], spaceStations=[], planetEvents=[],
                                    globalEvents=[dict(effectIds=[], planetIndices=[])]))
        self.args = self.config, self.create, self.start, self.war

    def test_source_to_descriptor_without_generation_records(self):
        result = derive_inputs(*self.args, mission_ms=201197, view_ms=245776, slots=[0])
        examples = Path(__file__).resolve().parents[1]/"examples"
        recipe = examples/"seeds/20261213_020622_348.json"
        self.assertEqual(result["seed"], load_seed(recipe))
        self.assertEqual(result["recipe"], json.loads(recipe.read_bytes()))
        self.assertEqual(result["context"], json.loads((examples/"contexts"/recipe.name).read_bytes()))
        self.assertNotIn("omitted", json.dumps(result))
        self.config.territory.assert_called_once_with(572242261, 178)
        self.config.territory.return_value.u32.assert_called_once_with(0x78)
        self.config.territory.return_value.u32.return_value = 1
        self.assertEqual(derive_inputs(*self.args)["fields"]["flag_c5"], 1)

    def test_fail_closed_on_uncertain_campaign(self):
        self.war["status"]["planetActiveEffects"].append(dict(index=152))
        with self.assertRaisesRegex(ValueError, "modifiers"):
            derive_inputs(*self.args)
        self.assertEqual(derive_inputs(*self.args, effects=[2, 1])["fields"]["effect_ids"], [2, 1])
        self.create["operations"].append(self.operation)
        with self.assertRaisesRegex(ValueError, "one record"):
            derive_inputs(*self.args, effects=[])

    def test_direct_request_input_and_context_provenance(self):
        with tempfile.TemporaryDirectory() as temp, patch("operation_source.GenerationConfig",
                                                        return_value=self.config):
            create, start, war, clock = (Path(temp)/(k+".json") for k in ("create", "start", "war", "clock"))
            for path, data in ((create, self.create), (start, self.start), (war, self.war)):
                path.write_text(json.dumps(data))
            args = SimpleNamespace(seed=None, requests=[create, start], context=None, config=Path(temp),
                                   war=war, effects=None, mission_ms=201197, view_ms=245776, active_slots=[0])
            seed, context, operation = scene_inputs(args)
            expected = derive_inputs(*self.args, mission_ms=201197, view_ms=245776, slots=[0])
            self.assertEqual(seed, expected["seed"])
            self.assertEqual(context, expected["context"])
            self.assertEqual(operation["recipe"], expected["recipe"])
            self.assertNotIn("omitted", json.dumps(operation))
            args.context = clock
            clock.write_text(json.dumps(context))
            with self.assertRaisesRegex(ValueError, "either"):
                scene_inputs(args)
            args.mission_ms = args.view_ms = args.active_slots = None
            self.assertEqual(scene_inputs(args), (seed, context, operation))
            for key in ("territory_index", "war_time_at_start"):
                clock.write_text(json.dumps(dict(context, **{key: 0})))
                with self.assertRaisesRegex(ValueError, "disagrees"):
                    scene_inputs(args)
            args.seed = seed
            with self.assertRaisesRegex(ValueError, "require --requests"):
                scene_inputs(args)

    def test_inconsistent_or_incomplete_requests(self):
        for values in (dict(view_ms=200), dict(mission_ms=100, view_ms=0),
                       dict(mission_ms=100, view_ms=150, slots=[0, 0])):
            with self.assertRaises(ValueError):
                derive_inputs(*self.args, **values)
        self.operation["race"] = 4
        with self.assertRaisesRegex(ValueError, "faction"):
            derive_inputs(*self.args)
        self.start["warId"] = 800
        with self.assertRaisesRegex(ValueError, "war IDs"):
            derive_inputs(*self.args)

    def test_static_json_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"backend.bin"
            blob = json.dumps(dict(scope="Public galactic war data (war 801)", **self.war),
                              separators=(",", ":")).encode()
            path.write_bytes(b"prefix"+blob+b"\xff"+blob)
            self.assertEqual(frozen_war(path)["status"], self.war["status"])
            path.write_bytes(blob+blob.replace(b"84024080", b"84124080"))
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                frozen_war(path)
            path = path.with_suffix(".json")
            path.write_text(json.dumps(dict(snapshot=self.war)))
            self.assertEqual(frozen_war(path), self.war)
