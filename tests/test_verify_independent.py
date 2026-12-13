from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from generation_seed import load_seed, decode_seed, encode_seed
from verify_independent import _contact_errors, _counts, _stable, _validate_manifest, verify


class StandaloneVerificationTests(unittest.TestCase):
    def test_history_only_does_not_infer_an_initial_control(self):
        with (patch("verify_independent._validate_manifest", return_value={}),
              patch("verify_independent._units", return_value=Counter()),
              patch("verify_independent._compare", return_value=(
                  dict(summary=dict(all_compared_raw_records_exact=True)), Counter()))):
            report = verify(Path("generated"), "test", None, Path("reference"))
            self.assertTrue(report["all_compared_records_exact"])
            self.assertFalse(report["initial_control_available"])
            self.assertIn("F9 only", report["limitation"])
            self.assertNotIn("shared_roots", report)
            self.assertNotIn("control", report)
            with self.assertRaisesRegex(ValueError, "control"):
                verify(Path("generated"), "test", None)
            with self.assertRaisesRegex(ValueError, "control"):
                verify(Path("generated"), "test", None, Path("reference"), repeat=Path("run"))

    def test_contact_diagnostic_rejects_ambiguous_locations(self):
        def item(x, z):
            return (0, "prop", (0.,)*12+(x, 0., z, 1.))
        a = Counter([item(1, 2), item(2, 1), item(3, 4), item(3, 4), item(5, 6)])
        b = Counter([item(1, 2), item(2, 1.25), item(3, 4), item(4, 6)])
        self.assertEqual(_contact_errors(a, b, {"prop"}),
                         dict(reference=5, generated=4, unique_pairs=2, exact_heights=1, max_error_mm=250))
        self.assertIsNone(_contact_errors(a, b, {"other"})["max_error_mm"])

    def test_repeat_must_be_a_separate_run_with_matching_controls(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            control, repeat = path/"run1"/"a", path/"run2"/"b"
            request = dict(seed="test", drop=[0, 0], delay_ms=2500)
            for folder in (control, repeat):
                folder.mkdir(parents=True)
                (folder.parent/"input.json").write_text(json.dumps(request))
            good = (dict(summary=dict(all_compared_raw_records_exact=True)), Counter())
            bad = (dict(summary=dict(all_compared_raw_records_exact=False)), Counter())
            with (patch("verify_independent._validate_manifest", return_value={}),
                  patch("verify_independent._units", return_value=Counter()),
                  patch("verify_independent._compare", return_value=good) as compare):
                with self.assertRaisesRegex(ValueError, "separate"):
                    verify(path, "test", control, repeat=control)
                compare.side_effect = [good, bad]
                report = verify(path, "test", control, repeat=repeat)
                self.assertFalse(report["all_compared_records_exact"])
                compare.side_effect = None
                for key, value in (("seed", "other"), ("drop", [1, 0]), ("delay_ms", 2501)):
                    (repeat.parent/"input.json").write_text(json.dumps({**request, key: value}))
                    with self.subTest(key=key), self.assertRaisesRegex(ValueError, "different"):
                        verify(path, "test", control, repeat=repeat)

    def test_unit_keys_keep_duplicates_and_level_membership(self):
        one = (1, "asset", (1.,))
        two = (2, "asset", (1.,))
        extra = (0, "asset", (1.,))
        a = Counter([one, one, two, extra])
        b = Counter([one, two, two, extra])
        c = Counter([one, one, extra, extra])
        self.assertFalse(_counts(a, b)["exact"])
        self.assertEqual(_counts(a, b)["exact_matches"], 2)
        self.assertEqual(_stable(a, b, c), {
            "level_units": {"shared_by_both_references": 2, "also_in_generated": 1},
            "unassociated_units": {"shared_by_both_references": 1, "also_in_generated": 1}})

    def test_manifest_binds_fields_and_generated_files(self):
        seed = load_seed(Path(__file__).resolve().parents[1]/"examples/seeds/20261213_020622_348.json")
        fields = decode_seed(seed)
        mission = fields["mission_seed"]
        manifest = dict(build=25480438, seed=seed, fields=fields, source="independent_generation",
                        attempts=[mission], effective_seed=mission, sha256={})
        with TemporaryDirectory() as temp:
            path = Path(temp)
            for key in ("height.u16", "material.u32", "zone.u32"):
                data = key.encode()
                (path/key).write_bytes(data)
                manifest["sha256"][key] = hashlib.sha256(data).hexdigest()
            (path/"independent.json").write_text(json.dumps(manifest))
            self.assertEqual(_validate_manifest(path, seed), manifest)
            for key in ("structured_distances_sha256", "mission_modifiers_sha256"):
                (path/"independent.json").write_text(json.dumps(dict(manifest, parameters={key: "0"*64})))
                with self.assertRaisesRegex(ValueError, "fingerprint"):
                    _validate_manifest(path, seed)
            (path/"independent.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                _validate_manifest(path, encode_seed(dict(fields, mission_seed=mission+1)))
            recipe = json.loads((Path(__file__).resolve().parents[1]/"examples/seeds/20261213_020622_348.json").read_bytes())
            manifest["operation"] = dict(recipe=recipe, territory_index=178)
            manifest["context"] = dict(territory_index=178)
            (path/"independent.json").write_text(json.dumps(manifest))
            self.assertEqual(_validate_manifest(path, seed), manifest)
            manifest["context"]["territory_index"] += 1
            (path/"independent.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "territory"):
                _validate_manifest(path, seed)
            manifest["context"]["territory_index"] -= 1
            manifest["static_inputs"] = None
            for key in ("scene.json", "stamps.json", "terrain.json", "sky.json", "water.json", "scatter.bin"):
                (path/key).write_bytes(key.encode())
                manifest["sha256"][key] = hashlib.sha256(key.encode()).hexdigest()
            (path/"independent.json").write_text(json.dumps(manifest))
            self.assertEqual(_validate_manifest(path, seed), manifest)
            (path/"sky.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "sky"):
                _validate_manifest(path, seed)
            (path/"height.u16").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "height"):
                _validate_manifest(path, seed)
