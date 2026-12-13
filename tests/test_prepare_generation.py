import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prepare_generation import verify_inputs


class PreparedInputsTests(unittest.TestCase):
    def test_verify_static_inventory_and_contents(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            self.assertIsNone(verify_inputs(folder))
            digests = {}
            for name in ["data/generated_a.dl_bin", "levels/0123456789abcdef", "visibility/generated_b.dl_bin"]:
                file = folder/name
                file.parent.mkdir()
                file.write_bytes(name.encode())
                digests[name] = hashlib.sha256(name.encode()).hexdigest()
            manifest = dict(build=25480438, tables=1, levels=1, sha256=digests)
            path = folder/"inputs.json"
            path.write_text(json.dumps(manifest))
            (folder/"unrelated.json").write_bytes(b"ignored")
            verified = verify_inputs(folder)
            self.assertEqual(verified["component_tables"], 1)
            self.assertEqual(verified["manifest_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            file.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                verify_inputs(folder)
            file.unlink()
            with self.assertRaisesRegex(ValueError, "inventory"):
                verify_inputs(folder)
            digests["../outside"] = "0"*64
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "inventory"):
                verify_inputs(folder)
