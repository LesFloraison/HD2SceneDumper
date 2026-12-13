"""Compare the latest UE-verified import jobs of two capture directories.

This reads the two jobs and the existing ImportScene -Verify evidence. It does
not launch UE, parse .umap packages or use the raw scene comparator.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

import numpy as np
from PIL import Image


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class VerifiedImport:
    """Check that the files being compared belong to the verified job."""

    def __init__(self, source):
        root = Path(source).resolve()
        latest = _read(root / "report.json")
        level = latest["level"]
        if not re.fullmatch(r"[a-zA-Z0-9_]+", level):
            raise ValueError("Invalid import folder")
        folder = root / level
        report = _read(folder / "report.json")
        for name in ("status", "verified", "level", "map", "imported_instances", "mesh_assets", "stamp_origins"):
            if report[name] != latest[name]:
                raise ValueError(f"Conflicting reports for {level}")
        if report["status"] != "verified_import" or report["verified"] is not True:
            raise ValueError(f"Import not verified for {level}")
        log = folder / "verify.log"
        self.verified_at = log.stat().st_mtime_ns
        map_path = Path(report["map"])
        if map_path.parent.name != level or map_path.name != "Scene.umap":
            raise ValueError(f"Wrong map for {level}")
        self.check(map_path)
        job_path = folder / "job.json"
        self.check(job_path)
        job = _read(job_path)
        if job["folder"] != "/Game/Captures/" + level:
            raise ValueError(f"Wrong package for {job_path}")
        self.terrain = job["terrain"]
        self.height = Path(self.terrain["height_file"])
        w, h = self.terrain["width"], self.terrain["height"]
        if (self.height != root / "height.u16" or [w, h] != report["terrain_grid"]
                or not (2 <= w <= 8192 and 2 <= h <= 8192) or self.check(self.height) != w*h*2):
            raise ValueError(f"Invalid Landscape input in {job_path}")
        self.weights = defaultdict(lambda: [None]*4)
        slots = set()
        for layer in self.terrain["layers"]:
            path = Path(layer["weight"])
            slot, channel = layer["slot"], layer["channel"]
            if (path.parent != folder or not 0 <= channel <= 3 or self.weights[path][channel] is not None
                    or slot in slots or not 0 <= slot <= 31):
                raise ValueError(f"Invalid weight binding in {job_path}")
            slots.add(slot)
            self.weights[path][channel] = slot
        self.stamps = Counter()
        for stamp in job["stamps"]:
            pose = tuple(stamp["pose"])
            if len(pose) != 16 or not np.isfinite(pose).all() or pose[3::4] != (0, 0, 0, 1):
                raise ValueError(f"Invalid stamp in {job_path}")
            self.stamps[int(stamp["hash"], 16), pose] += 1

        # The actor label is local to an import. Keep distinct copies with
        # the same material and pose, including coincident projections.
        self.decals = Counter()
        labels = set()
        for decal in job.get("decals", []):
            label, resource = decal["label"], decal["hash"]
            pose = tuple(decal["pose"])
            material = decal["material"]["key"]
            if (not label or label in labels or not re.fullmatch(r"0x[0-9a-fA-F]{16}", resource)
                    or not isinstance(material, str) or not material or len(pose) != 16
                    or not np.isfinite(pose).all() or pose[3::4] != (0, 0, 0, 1)):
                raise ValueError(f"Invalid projected decal in {job_path}")
            labels.add(label)
            self.decals[resource, material, pose] += 1
        for summary in (latest, report):
            if summary.get("decals", {}).get("projected_in_ue", len(labels)) != len(labels):
                raise ValueError(f"Projected decal counts do not match {job_path}")

        self.meshes = {}
        total = masked = 0
        for asset in job["assets"]:
            key = asset["key"]
            match = re.fullmatch(r"SM_(unit|speedtree)_([0-9a-f]{16})(?:_part[0-9]+)?", key)
            path = Path(asset["instances"])
            if not match or path != folder / (key + ".transforms"):
                raise ValueError(f"Invalid mesh {key}")
            # The partition ordinal can change. Match resource plus GLB
            # primitive names, including repeated names, across imports.
            identity = (*match.groups(), tuple(sorted(asset["parts"])))
            count, remainder = divmod(self.check(path), 64)
            hidden = asset.get("masked_rows", [])
            if (identity in self.meshes or remainder or len(set(hidden)) != len(hidden)
                    or any(not 0 <= i < count for i in hidden)):
                raise ValueError(f"Invalid instance table for {key}")
            if "road_source_units" in asset or "road_sha256" in asset:
                # The UE instance is a single identity matrix. All source
                # placement and bending is in the baked vertex buffers.
                ids = asset.get("road_source_units")
                hashes = asset.get("road_sha256")
                if (match[1] != "unit" or count != 1 or not isinstance(ids, list) or not ids
                        or not all(type(i) is int for i in ids) or len(set(ids)) != len(ids)
                        or not isinstance(hashes, dict) or hashes.keys() != {"geometry", "attributes"}):
                    raise ValueError(f"Invalid baked road metadata for {key}")
                for field, suffix in (("geometry", ".mesh"), ("attributes", ".attributes")):
                    baked = folder / (key + suffix)
                    if Path(asset.get(field, "")) != baked:
                        raise ValueError(f"Invalid baked road path for {key}")
                    self.check(baked)
                    if hashlib.sha256(baked.read_bytes()).hexdigest() != hashes[field]:
                        raise ValueError(f"Invalid baked road digest for {key} {field}")
            self.meshes[identity] = asset
            total += count
            masked += len(hidden)
        if (not self.stamps or not self.weights or not self.meshes or self.stamps.total() != report["stamp_origins"]
                or len(self.meshes) != report["mesh_assets"] or total != report["imported_instances"]
                or masked != report.get("masked_instances", 0)):
            raise ValueError(f"Report counts do not match {job_path}")

        evidence = log.read_text(encoding="utf-8", errors="replace")
        expected = [f"{self.stamps.total()} stamp origins", f"{len(self.weights)} weight maps and ",
                    f"{total} placements and source heights"]
        if masked:
            expected.append(f"{masked} masked placements and their source indices")
        if self.decals:
            expected.append(f"{self.decals.total()} projected decals")
        if (str(job_path) not in evidence or "-Verify" not in evidence or "Success - 0 error(s)" not in evidence
                or any("LogSceneDumper: Display: Verified " + line not in evidence for line in expected)):
            raise ValueError(f"Missing or inconsistent UE readback evidence in {log}")
        self.info = dict(map=str(map_path), job=str(job_path), verify_log=str(log), meshes=len(self.meshes),
                         placements=total, masked=masked, projected_decals=self.decals.total(), build=report["build"],
                         unmapped=len(report["unmapped"]), asset_errors=len(report["asset_errors"]),
                         missing_capture_data=report.get("missing_capture_data", []),
                         snapshot_check_issues=report.get("snapshot_check_issues", []))

    def check(self, path):
        stat = path.stat()
        if not stat.st_size or stat.st_mtime_ns > self.verified_at:
            raise ValueError(f"Empty file or changed after UE verification: {path}")
        return stat.st_size

    def weight_maps(self):
        size = self.terrain["material_width"], self.terrain["material_height"]
        maps = []
        for path, channels in self.weights.items():
            self.check(path)
            # The importer verifies decoded pixel bytes, including unused alpha.
            # Hash strips of one image at a time, independent of PNG compression.
            digest = hashlib.sha256()
            with Image.open(path) as image:
                if image.mode != "RGBA" or image.size != size:
                    raise ValueError(f"Invalid weight image {path}")
                for y in range(0, size[1], 128):
                    digest.update(image.crop((0, y, size[0], min(y+128, size[1]))).tobytes())
            maps.append(dict(slots_rgba=channels, sha256=digest.hexdigest()))
        return dict(size=size, maps=sorted(maps, key=lambda m: str(m["slots_rgba"])))


def _landscape(a, b):
    def heights(source):
        t = source.terrain
        return np.memmap(source.height, dtype="<u2", mode="r", shape=(t["height"], t["width"]))

    x, y = heights(a), heights(b)
    changed = None
    if x.shape == y.shape:
        changed = sum(int(np.count_nonzero(x[i:i+128] != y[i:i+128])) for i in range(0, len(x), 128))
    u, v = a.weight_maps(), b.weight_maps()
    return dict(exact=changed == 0 and u == v,
                height=dict(exact=changed == 0, reference_shape=x.shape, generated_shape=y.shape,
                            different_samples=changed, reference_sha256=hashlib.sha256(x).hexdigest(),
                            generated_sha256=hashlib.sha256(y).hexdigest()),
                weight_maps=dict(exact=u == v, reference=u, generated=v))


def _rows(asset):
    if asset is None:
        return np.empty(0, "V65")
    transforms = np.fromfile(asset["instances"], "<f4").reshape(-1, 16)
    if not np.isfinite(transforms).all() or not np.all(transforms[:, 3::4] == [0, 0, 0, 1]):
        raise ValueError(f"Invalid matrix for {asset['key']}")
    transforms[transforms == 0] = 0  # Normalize IEEE signed zero before byte comparison.
    rows = np.empty((len(transforms), 65), "u1")
    rows[:, :64] = transforms.view("u1")
    rows[:, 64] = 2 if asset.get("helper") else 0
    rows[asset.get("masked_rows", []), 64] += 1
    return rows.view("V65").ravel()


def _counts(n, m, matches):
    return dict(reference=n, generated=m, exact_matches=matches, exact=n == m == matches)


def _instances(a, b):
    totals = {"unit": Counter(), "speedtree": Counter()}
    differences = []
    for identity in sorted(a.meshes.keys() | b.meshes.keys()):
        first, second = a.meshes.get(identity), b.meshes.get(identity)
        x, y = _rows(first), _rows(second)
        if (first or {}).get("road_sha256") != (second or {}).get("road_sha256"):
            matches = 0
        elif np.array_equal(x, y):
            matches = len(x)
        elif not len(x) or not len(y):
            matches = 0
        else:
            # Process one mesh at a time. Preserve multiplicity for coincident
            # copies while ignoring import order and unstable unit handles.
            u, nu = np.unique(x, return_counts=True)
            v, nv = np.unique(y, return_counts=True)
            _, i, j = np.intersect1d(u, v, assume_unique=True, return_indices=True)
            matches = int(np.minimum(nu[i], nv[j]).sum())
        totals[identity[0]].update(n=len(x), m=len(y), matches=matches)
        if len(x) != matches or len(y) != matches:
            differences.append(dict(reference_mesh=first and first["key"], generated_mesh=second and second["key"],
                                    **_counts(len(x), len(y), matches)))

    def summary(counts):
        return _counts(counts["n"], counts["m"], counts["matches"])

    return dict(**summary(totals["unit"] + totals["speedtree"]), unit=summary(totals["unit"]),
                speedtree=summary(totals["speedtree"]), mesh_differences=differences)


def compare(reference, generated):
    a, b = VerifiedImport(reference), VerifiedImport(generated)
    landscape = _landscape(a, b)
    stamps = _counts(a.stamps.total(), b.stamps.total(), (a.stamps & b.stamps).total())
    decals = _counts(a.decals.total(), b.decals.total(), (a.decals & b.decals).total())
    instances = _instances(a, b)
    return dict(reference=a.info, generated=b.info, same_job=a.info["job"] == b.info["job"],
                inputs_exact=all(section["exact"] for section in (landscape, stamps, decals, instances)),
                landscape=landscape, stamps=stamps, projected_decals=decals, instances=instances,
                scope="Exact job inputs for unpadded heights, RGBA weights and slot bindings, "
                      "stamp hashes and matrices, projected decal material IDs, keys and matrices, "
                      "per-mesh instance matrices and mask/helper flags, and byte hashes of baked road "
                      "geometry and vertex attributes in job order.",
                readback="Existing UE Verify logs. The commandlet checks heights and weight pixels bytewise, "
                         "stamp and decal matrices within 1e-4 and instance matrices within 1e-5 in UE coordinates.",
                limitations="No fresh map load. File times only detect later edits. Includes dynamic placements. "
                            "Does not compare other mesh geometry, material graphs, decal textures, water, lighting "
                            "or renders.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("generated", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = compare(args.reference, args.generated)
        text = json.dumps(report, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(text + "\n", encoding="utf-8")
        else:
            print(text)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    return 0 if report["inputs_exact"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
