import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from compare_imports import compare


def matrix(x):
    return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 10, 20, 1]


class CompareImportsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.reference = Path(tmp.name).resolve() / "reference"
        self.generated = Path(tmp.name).resolve() / "generated"
        self.write(self.reference)

    def write(self, root, *, positions=(10, 10, 20), masked=(2,), helper=False, part="a",
              heights=(1, 2, 3, 4), alpha=0, channel=1, stamp_hash="0x1234", verified=True, decals=None,
              road=None):
        level = "Mission_" + root.name
        folder = root / level
        folder.mkdir(parents=True, exist_ok=True)
        job = folder / "job.json"
        height = root / "height.u16"
        np.asarray(heights, "<u2").tofile(height)
        weights = folder / "weight.png"
        Image.new("RGBA", (2, 2), (21, 255, 0, alpha)).save(weights, compress_level=0 if root == self.reference else 9)
        terrain = dict(width=2, height=2, height_file=str(height), material_width=2, material_height=2,
                       layers=[dict(slot=1, channel=channel, weight=str(weights))])
        assets = []
        for key, poses, hidden in (("SM_unit_0123456789abcdef", positions, masked),
                                   ("SM_speedtree_fedcba9876543210", [1], [])):
            if "unit" in key:
                key += "_part001" if root == self.reference else "_part003"
            path = folder / (key + ".transforms")
            np.asarray([matrix(x) for x in poses], "<f4").tofile(path)
            assets.append(dict(key=key, parts=[part] if "unit" in key else ["b"], instances=str(path),
                               masked_rows=hidden, helper=helper and "unit" in key))
        if road:
            key = "SM_unit_7d74f04385e5eef2"
            path = folder / (key + ".transforms")
            np.eye(4, dtype="<f4").tofile(path)
            asset = dict(key=key, parts=["curb"], instances=str(path), road_sha256={},
                         road_source_units=[10, 11] if root == self.reference else [14, 15])
            for field, suffix, payload in zip(("geometry", "attributes"), (".mesh", ".attributes"), road, strict=True):
                path = folder / (key + suffix)
                path.write_bytes(payload)
                asset[field] = str(path)
                asset["road_sha256"][field] = hashlib.sha256(payload).hexdigest()
            assets.append(asset)
        stamps = [dict(hash=stamp_hash, pose=matrix(3), label="location_" + root.name)]
        data = dict(folder="/Game/Captures/"+level, terrain=terrain, assets=assets, stamps=stamps)
        if decals is not None:
            data["decals"] = decals
        job.write_text(json.dumps(data), encoding="utf-8")
        map_path = root / "Content" / "Captures" / level / "Scene.umap"
        map_path.parent.mkdir(parents=True, exist_ok=True)
        map_path.write_bytes(b"fixture")
        report = dict(verified=verified, status="verified_import", level=level, map=str(map_path),
                      imported_instances=4+bool(road), mesh_assets=len(assets), stamp_origins=1, terrain_grid=[2, 2],
                      masked_instances=1, unmapped=[], asset_errors=[], build="25480438")
        if decals is not None:
            report["decals"] = dict(projected_in_ue=len(decals))
        for path in (folder, root):
            (path / "report.json").write_text(json.dumps(report), encoding="utf-8")
        log = folder / "verify.log"
        evidence = f"LogSceneDumper: Display: Verified {len(decals)} projected decals\n" if decals else ""
        log.write_text(f"LogInit: Command Line: -run=ImportScene -Job={job} -Verify\n"
                       "LogSceneDumper: Display: Verified 1 stamp origins\n"
                       "LogSceneDumper: Display: Verified 1 masked placements and their source indices\n"
                       "LogSceneDumper: Display: Verified 1 weight maps and 2 ground resources\n"
                       f"LogSceneDumper: Display: Verified {4+bool(road)} placements and source heights\n"
                       f"{evidence}"
                       "LogInit: Display: Success - 0 error(s), 1 warning(s)\n", encoding="utf-8")
        return folder

    def result(self, **changes):
        self.write(self.generated, **changes)
        return compare(self.reference, self.generated)

    def test_equivalent_inputs_ignore_order_names_and_png_encoding(self):
        result = self.result(positions=(20, 10, 10), masked=(0,))
        self.assertTrue(result["inputs_exact"])
        self.assertFalse(result["same_job"])
        self.assertEqual(result["instances"]["unit"]["exact_matches"], 3)
        self.assertEqual(result["instances"]["speedtree"]["exact_matches"], 1)
        self.assertEqual(result["instances"]["mesh_differences"], [])
        json.dumps(result, allow_nan=False)

    def test_duplicate_counts_masks_and_mesh_identity(self):
        self.assertEqual(self.result(positions=(10, 20, 20))["instances"]["unit"]["exact_matches"], 2)
        self.assertEqual(self.result(masked=(0,))["instances"]["unit"]["exact_matches"], 1)
        self.assertEqual(self.result(helper=True)["instances"]["exact_matches"], 1)
        self.assertEqual(self.result(part="c")["instances"]["unit"]["exact_matches"], 0)
        self.assertFalse(self.result(stamp_hash="0x9999")["stamps"]["exact"])

    def test_landscape_pixel_and_binding_changes(self):
        result = self.result(heights=(1, 2, 3, 5))
        self.assertFalse(result["inputs_exact"])
        self.assertEqual(result["landscape"]["height"]["different_samples"], 1)
        self.assertFalse(self.result(alpha=1)["landscape"]["weight_maps"]["exact"])
        self.assertFalse(self.result(channel=2)["landscape"]["weight_maps"]["exact"])

    def test_baked_roads_compare_mesh_buffers_even_with_identical_transforms(self):
        original = (b"curb vertices", b"curb tangents")
        self.write(self.reference, road=original)
        self.assertTrue(self.result(road=original)["inputs_exact"])
        for changed in ((b"other positions", original[1]), (original[0], b"other tangent")):
            result = self.result(road=changed)
            self.assertFalse(result["inputs_exact"])
            self.assertEqual(result["instances"]["exact_matches"], 4)
            diff, = result["instances"]["mesh_differences"]
            self.assertEqual((diff["reference"], diff["generated"], diff["exact_matches"]), (1, 1, 0))

    def test_baked_road_stale_or_modified_file(self):
        folder = self.write(self.generated, road=(b"vertices", b"attributes"))
        log = folder / "verify.log"
        mesh, = folder.glob("*.mesh")
        edited = log.stat().st_mtime + 60
        os.utime(mesh, (edited, edited))
        with self.assertRaisesRegex(ValueError, "changed after"):
            compare(self.reference, self.generated)
        mesh.write_bytes(b"modified")
        old = log.stat().st_mtime - 60
        os.utime(mesh, (old, old))
        with self.assertRaisesRegex(ValueError, "road digest"):
            compare(self.reference, self.generated)

    def test_decal_material_and_projector_multiplicity_ignore_actor_labels(self):
        self.assertTrue(self.result(decals=[])["inputs_exact"])
        row = dict(hash="0x0123456789abcdef", label="Decal_1", material=dict(key="M_1"), pose=matrix(5))
        self.write(self.reference, decals=[row, dict(row, label="Decal_2")])
        self.assertFalse(self.result()["inputs_exact"])
        other = dict(row, label="Decal_23")
        result = self.result(decals=[other, row])
        self.assertTrue(result["inputs_exact"])
        self.assertEqual(result["projected_decals"]["exact_matches"], 2)
        for change in (dict(pose=matrix(5.01)), dict(material=dict(key="M_2")), dict(hash="0x0123456789abcde1")):
            result = self.result(decals=[row, dict(other, **change)])
            self.assertFalse(result["inputs_exact"])
            self.assertEqual(result["projected_decals"]["exact_matches"], 1)
        for bad in (row, dict(other, pose=matrix(5)[:-1]), dict(other, hash="bad")):
            with self.assertRaisesRegex(ValueError, "Invalid projected decal"):
                self.result(decals=[row, bad])
        folder = self.write(self.generated, decals=[row])
        log = folder / "verify.log"
        log.write_text(log.read_text(encoding="utf-8").replace("1 projected", "2 projected"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "readback evidence"):
            compare(self.reference, self.generated)

    def test_failed_stale_and_unrelated_ue_evidence(self):
        with self.assertRaises(ValueError):
            self.result(verified=False)
        folder = self.write(self.generated)
        log = folder / "verify.log"
        edited = log.stat().st_mtime + 60
        os.utime(self.generated / "height.u16", (edited, edited))
        with self.assertRaisesRegex(ValueError, "changed after"):
            compare(self.reference, self.generated)
        self.write(self.generated)
        log.write_text(log.read_text(encoding="utf-8").replace("4 placements", "1 placements"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "readback evidence"):
            compare(self.reference, self.generated)
