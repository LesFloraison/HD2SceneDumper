from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation_seed import load_seed, decode_seed, encode_seed
from verify_independent import _counts, _stable, _validate_manifest


class StandaloneVerificationTests(unittest.TestCase):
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
            with self.assertRaises(ValueError):
                _validate_manifest(path, encode_seed(dict(fields, mission_seed=mission+1)))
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
