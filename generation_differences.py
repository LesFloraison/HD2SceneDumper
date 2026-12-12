"""Localize residuals between aligned raw captures, optionally with a repeat run."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess

import numpy as np

from check_capture import decode, load
from compare_generation import BASIS, POSITION_M, Capture, _pair, _scatter_keys


def _bounds(result, x, y, camera):
    result["count"] = result.get("count", 0) + len(x)
    if not len(x):
        return []
    distance = np.hypot(x-camera[0], y-camera[1])
    low, high = result.get("bounds_xy_m", ([np.inf]*2, [-np.inf]*2))
    result["bounds_xy_m"] = [np.minimum(low, [x.min(), y.min()]).tolist(),
                             np.maximum(high, [x.max(), y.max()]).tolist()]
    result["max_camera_xy_m"] = max(result.get("max_camera_xy_m", 0.), float(distance.max()))
    return distance


def _terrain(a, b, camera, materials):
    if a.meta["row_zero"] != "+Y" or b.meta["row_zero"] != "+Y" or a.meta["extent_m"] != b.meta["extent_m"]:
        raise ValueError("Expected aligned grids with row zero at +Y")
    extent = a.meta["extent_m"]
    result = {}
    active = np.zeros((2, 32), dtype=np.int64)
    for name, dtype, prefix in (("height.u16", "<u2", ""), ("material.u32", "<u4", "material_"),
                                ("zone.u32", "<u4", "zone_")):
        u, v = (c.raster(name, dtype, prefix) for c in (a, b))
        if u.shape != v.shape:
            raise ValueError(f"Grid size mismatch for {name}")
        info = result[name] = dict(count=0, examples=[])
        h, w = u.shape
        for start in range(0, h, 128):
            row, col = np.nonzero(u[start:start+128] != v[start:start+128])
            if not len(row):
                continue
            row += start
            x, y = (col/(w-1) - .5)*extent, (.5 - row/(h-1))*extent
            d = _bounds(info, x, y, camera)
            for i in range(min(4-len(info["examples"]), len(row))):
                r, c = int(row[i]), int(col[i])
                info["examples"].append(dict(column=c, row=r, xy_m=[x[i], y[i]], camera_xy_m=d[i],
                                             before=int(u[r, c]), after=int(v[r, c])))
            if name == "material.u32":
                for side, words in enumerate((u[row, col], v[row, col])):
                    ids, weights, _ = decode(words)
                    for idx, weight in zip(ids, weights):
                        active[side] += np.bincount(idx[weight > 0], minlength=32)
    result["material.u32"]["positive_weight_samples_by_slot"] = {
        str(i): dict(before=int(a), after=int(b), reference_source=materials.get(str(i), {}).get("source"))
        for i, (a, b) in enumerate(active.T) if a or b}
    return result


def _scatter_diff(a, b, camera):
    x, y = _scatter_keys(a), _scatter_keys(b)
    if len(x) == len(y):
        # Remove only identical pairs, then subtract the remaining multisets.
        diff = x != y
        x, y, a, b = x[diff], y[diff], a[diff], b[diff]
    u, ia, na = np.unique(x, return_index=True, return_counts=True)
    v, ib, nb = np.unique(y, return_index=True, return_counts=True)
    _, i, j = np.intersect1d(u, v, assume_unique=True, return_indices=True)
    matched = np.minimum(na[i], nb[j])
    na[i] -= matched
    nb[j] -= matched

    def describe(records):
        result = dict(examples=[])
        points = records["v"][:, :3].astype(float)
        distances = _bounds(result, *points[:, :2].T, camera)
        for k, row in enumerate(records[:8]):
            result["examples"].append(dict(hash=f"0x{row['id']:016x}", xyz_m=points[k].tolist(),
                                           scale=float(row["v"][3]), camera_xy_m=distances[k]))
        return result

    missing, extra = a[np.repeat(ia, na)], b[np.repeat(ib, nb)]
    return dict(missing=describe(missing), extra=describe(extra))


def _units(capture):
    counts = (r["meshes"] for r in load(capture.path/"scene.json")["units"] if r["level"])
    return [((asset, n), pose) for (asset, pose), n in zip(capture.level_units, counts, strict=True)]


def _unit_diff(a, b):
    # Use the original tolerance matcher, separating resources by mesh count.
    first, second = _units(a), _units(b)
    left, right = _pair(first, second)
    diffs = defaultdict(dict)
    x, y = Counter(first), Counter(second)
    for side, rows, pairs, delta in (("missing", first, left, x-y), ("extra", second, right, y-x)):
        outside = Counter(key for i, (key, _) in enumerate(rows) if i not in pairs)
        by_key = defaultdict(list)
        for key, pose in delta.elements():
            by_key[key].append(pose[12:15])
        for key in by_key.keys() | outside.keys():
            diffs[key][side] = dict(nonexact=len(by_key[key]), outside_tolerance=outside[key], xyz_m=by_key[key])
    groups = []
    for (asset, meshes), info in sorted(diffs.items()):
        item = dict(hash=asset, meshes=meshes)
        points = []
        for side in ("missing", "extra"):
            summary = info.get(side, dict(nonexact=0, outside_tolerance=0, xyz_m=[]))
            points.append(summary.pop("xyz_m"))
            item[side] = summary
        # A nearest-neighbour distance is descriptive only. Require a reciprocal
        # bijection, and avoid quadratic allocations for unrelated large groups.
        p, q = points
        if 0 < len(p) == len(q) <= 512:
            distances = np.linalg.norm(np.asarray(p)[:, None] - np.asarray(q), axis=2)
            if np.array_equal(distances.argmin(0)[distances.argmin(1)], np.arange(len(p))):
                item["max_mutual_nearest_xyz_m"] = float(distances.min(1).max())
        groups.append(item)
    return dict(missing_nonexact=(x-y).total(), extra_nonexact=(y-x).total(),
                missing_outside_tolerance=len(first)-len(left), extra_outside_tolerance=len(second)-len(right),
                by_resource=groups)


def _names(config, kind, hashes):
    if not hashes:
        return {}
    pattern = "{" + ",".join(sorted(hashes)) + "}" if 1 < len(hashes) <= 256 else (
        next(iter(hashes)) if len(hashes) == 1 else "*")
    run = subprocess.run([config["filediver"], "-g", config["game"], "-T", kind, "-i", pattern,
                          "-lf", "%n|%T|%N"], capture_output=True, check=True, timeout=120,
                         encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result = {}
    for line in run.stdout.splitlines():
        fields = line.split("|")
        if len(fields) == 3 and fields[1] == kind and "0x"+fields[0].lower() in hashes:
            result["0x"+fields[0].lower()] = fields[2]
    return result


def analyze(reference, generated, control=None, settings=None):
    a, b = Capture(reference), Capture(generated)
    pose = load(a.path/"scene.json")["camera"]
    if not pose or len(pose) != 16 or not np.isfinite(pose).all():
        raise ValueError("A reference camera is required")
    camera = pose[12:14]
    report = a.path/"report.json"
    materials = load(report).get("terrain_materials", {}) if report.is_file() else {}
    result = dict(reference_camera_xy_m=camera, coordinates="HD2 XY metres. Inclusive grid endpoints, row zero +Y.",
                  pose_tolerance=dict(translation_m=POSITION_M, max_basis_component=BASIS),
                  comparisons={})
    pairs = [("history_to_generated", a, b)]
    if control:
        c = Capture(control)
        pairs += [("history_to_control", a, c), ("generated_to_control", b, c)]
    unit_ids, tree_ids = set(), set()
    for label, before, after in pairs:
        scatter = {kind: _scatter_diff(p, q, camera)
                   for kind, p, q in zip(("procedural", "static_trees"), before.scatter(), after.scatter())}
        units = _unit_diff(before, after)
        unit_ids.update(row["hash"] for row in units["by_resource"])
        tree_ids.update(row["hash"] for part in scatter.values() for side in part.values() for row in side["examples"])
        result["comparisons"][label] = dict(before=before.info, after=after.info,
                                             terrain=_terrain(before, after, camera, materials),
                                             scatter=scatter, level_units=units)
    if settings:
        config = load(Path(settings))
        result["filediver_paths"] = dict(unit=_names(config, "unit", unit_ids),
                                         speedtree=_names(config, "speedtree", tree_ids))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("generated")
    parser.add_argument("--control", help="Second independently generated capture")
    parser.add_argument("--settings", help="Resolve labels with Filediver using the specified settings.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.dumps(analyze(args.reference, args.generated, args.control, args.settings), indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(data + "\n", encoding="utf-8")
    else:
        print(data)
