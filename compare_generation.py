"""Compare a historical F9 capture to independently generated raw scene files.

The static verdict covers terrain, scatter, level origins and level-associated
unit roots. Level 0 can contain both dynamic and static objects, so report it
separately. A match alone cannot establish the provenance of the second input.
"""
import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from check_capture import RECORD, grid, load
from environment_settings import resolve_environment, resolve_generated_environment


POSITION_M = 0.001
BASIS = 1e-5
SETTINGS = ("extent_m", "height_scale_m", "height_offset_m", "row_zero",
            "radius_squared", "filter", "density_tier", "zone_palette", "projectors")


def _pose(row):
    # The game writes float32 with nine significant digits. Compare the values
    # those decimals represent, even if another writer outputs more digits.
    pose = np.asarray(row["pose"], dtype="<f4")
    if pose.shape != (16,) or not np.isfinite(pose).all() or pose[3::4].tolist() != [0, 0, 0, 1]:
        raise ValueError("Invalid affine pose")
    resource = int(row["hash"], 16)
    if not 0 < resource < 2**64:
        raise ValueError("Invalid resource ID")
    return f"0x{resource:016x}", tuple(pose.tolist())


class Capture:
    def __init__(self, folder):
        self.path = Path(folder).resolve()
        scene = load(self.path / "scene.json")
        stamps = load(self.path / "stamps.json")
        self.meta = load(self.path / "terrain.json")
        self.stamps = [_pose(row) for row in stamps["levels"]]
        indices = {row["world_index"] for row in stamps["levels"]}
        if (not self.stamps or len(indices) != len(self.stamps) or
                len(self.stamps) != stamps["captured"] or
                len(self.stamps) + stamps["skipped"] != stamps["level_count"] or
                min(indices) < 0 or max(indices) >= stamps["level_count"]):
            raise ValueError(f"Invalid stamp table in {self.path}")
        self.level_units, self.unassociated_units = [], []
        for unit in scene["units"]:
            level = unit["level"]
            if not 0 <= level <= stamps["level_count"]:
                raise ValueError(f"Invalid unit level {level}")
            (self.level_units if level else self.unassociated_units).append(_pose(unit))
        self.info = dict(path=str(self.path), build=scene["build"], session=scene.get("session"),
                         mission_start=scene.get("mission_start"), unplaced=len(scene.get("unplaced", [])))
        issues = self.info["issues"] = []
        if not scene["terrain"] or scene.get("test_only") or not self.level_units:
            issues.append("missing mission terrain or level units")
        if stamps["skipped"] or not self.meta["levels_complete"]:
            issues.append("incomplete levels")
        if (not self.meta["scatter_complete"] or not self.meta["static_trees_complete"]
                or self.meta["missing_species"] or self.meta["invalid_instances"]):
            issues.append("incomplete scatter")
        if any(row["saturated_cells"] for row in self.meta["species"]):
            issues.append("saturated scatter cells")
        if scene.get("skipped", {}).get("invalid") or any(row["meshes"] for row in scene.get("unplaced", [])):
            issues.append("invalid units or unplaced meshes")

    def raster(self, name, dtype, prefix):
        return grid(self.path, name, dtype, self.meta[prefix+"width"], self.meta[prefix+"height"])

    def scatter(self):
        path = self.path / "scatter.bin"
        n, m = self.meta["procedural_count"], self.meta["static_tree_count"]
        if (min(n, m) < 0 or n + m != self.meta["scatter_count"] or
                path.stat().st_size != (n + m) * RECORD.itemsize):
            raise ValueError(f"Invalid scatter size in {self.path}")
        data = np.memmap(path, mode="r", dtype=RECORD) if n + m else np.empty(0, RECORD)
        return data[:n], data[n:]


def _pair(reference, generated):
    """Maximum one-to-one matching, including duplicates near tolerance boundaries."""
    buckets = defaultdict(list)
    for j, (asset, p) in enumerate(generated):
        buckets[asset, math.floor(p[12]/POSITION_M)].append(j)
    candidates = []
    for asset, p in reference:
        x = math.floor(p[12]/POSITION_M)
        matches = []
        for cell in (x, x-1, x+1):
            for j in buckets.get((asset, cell), ()):
                q = generated[j][1]
                if (math.dist(p[12:15], q[12:15]) <= POSITION_M and
                        all(abs(a-b) <= BASIS for a, b in zip(p[:12], q[:12]))):
                    matches.append(j)
        candidates.append(matches)

    # A greedy assignment (even exact matches first) can strand nearby copies.
    # Find an alternating path to a free generated item for each reference.
    left, right = {}, {}
    for start in range(len(reference)):
        queue, parent = deque([start]), {}
        while queue:
            i = queue.popleft()
            for j in candidates[i]:
                if j in parent:
                    continue
                parent[j] = i
                if j in right:
                    queue.append(right[j])
                    continue
                while j is not None:
                    i = parent[j]
                    old = left.get(i)
                    left[i], right[j] = j, i
                    j = old
                queue.clear()
                break
    return left, right


def _poses(reference, generated):
    exact = (Counter(reference) & Counter(generated)).total()
    left, right = _pair(reference, generated)

    def examples(rows, matched):
        return [dict(hash=asset, xyz_m=p[12:15]) for i, (asset, p) in enumerate(rows) if i not in matched][:3]

    return dict(reference=len(reference), generated=len(generated),
                exact_matches=exact, exact=exact == len(reference) == len(generated),
                matches_within_tolerance=len(left), within_tolerance=len(left) == len(reference) == len(generated),
                missing_examples=examples(reference, left), extra_examples=examples(generated, right))


def _raster(a, b, name, dtype, prefix):
    x, y = (capture.raster(name, dtype, prefix) for capture in (a, b))
    result = dict(reference_shape=x.shape, generated_shape=y.shape,
                  reference_sha256=hashlib.sha256(x).hexdigest(), generated_sha256=hashlib.sha256(y).hexdigest(),
                  exact=False)
    if x.shape != y.shape:
        return result
    changed = 0
    total = maximum = 0.
    for first in range(0, len(x), 128):
        u, v = x[first:first+128], y[first:first+128]
        changed += int(np.count_nonzero(u != v))
        if name == "height.u16":
            def meters(values, meta):
                return values.astype(float) * (meta["height_scale_m"] / 65535.) + meta["height_offset_m"]
            delta = np.abs(meters(u, a.meta) - meters(v, b.meta))
            total += float(delta.sum())
            maximum = max(maximum, float(delta.max()))
    result.update(samples=x.size, different_samples=changed, exact=changed == 0)
    if name == "height.u16":
        result.update(max_abs_m=maximum, mean_abs_m=total/x.size)
    return result


def _scatter_keys(records):
    # Keep the uint64 resource ID and ten float32 components. upPad and
    # rightPad at offsets 36 and 52 are not part of an instance transform.
    words = records.view("<u4").reshape(-1, 14)
    packed = np.empty((len(records), 12), "<u4")
    packed[:, :9] = words[:, :9]
    packed[:, 9:] = words[:, 10:13]
    values = packed[:, 2:].view("<f4")
    if (not np.isfinite(values).all() or np.any(values[:, 3] <= 0) or np.any(records["id"] == 0)):
        raise ValueError("Invalid scatter record")
    return packed.view("V48").ravel()


def _scatter(a, b):
    x, y = _scatter_keys(a), _scatter_keys(b)
    if np.array_equal(x, y):
        matches = len(x)
    else:
        # A sorted multiset intersection preserves duplicate counts without
        # expanding hundreds of thousands of records into Python objects.
        u, nu = np.unique(x, return_counts=True)
        v, nv = np.unique(y, return_counts=True)
        j = np.searchsorted(v, u)
        i = np.flatnonzero(j < len(v))
        i = i[u[i] == v[j[i]]]
        matches = int(np.minimum(nu[i], nv[j[i]]).sum())
    return dict(reference=len(a), generated=len(b), exact_matches=matches,
                exact=matches == len(a) == len(b), reference_sha256=hashlib.sha256(a).hexdigest(),
                generated_sha256=hashlib.sha256(b).hexdigest())


def _sun(folder):
    """Solar axis before UE conversion. Never assume noon if unavailable."""
    env = resolve_generated_environment(folder) or resolve_environment(folder, None)
    rows = env.get("components", {}).get("time_of_day_utility", [])
    if len(rows) != 1:
        return None
    values = rows[0]["values"]
    direction = values.get("sun_light_direction")
    if (not isinstance(direction, list) or len(direction) != 3
            or not all(type(x) in (float, int) and math.isfinite(x) for x in direction)
            or not math.isclose(math.hypot(*direction), 1., abs_tol=1e-4)):
        return None
    x, y, z = direction
    return dict(elevation_degrees=math.degrees(math.atan2(-z, math.hypot(x, y))),
                direction=direction, color=values.get("sun_light_color"),
                sunset_amount=values.get("sunset_amount"), night_amount=values.get("night_amount"))


def compare(reference, generated):
    """Return the same JSON-compatible report written by the CLI."""
    a, b = Capture(reference), Capture(generated)
    terrain = dict(height=_raster(a, b, "height.u16", "<u2", ""),
                   material=_raster(a, b, "material.u32", "<u4", "material_"),
                   zone=_raster(a, b, "zone.u32", "<u4", "zone_"))
    settings = {k: [a.meta[k], b.meta[k]] for k in SETTINGS if a.meta[k] != b.meta[k]}
    scatter = {key: _scatter(x, y) for key, x, y in zip(("procedural", "static_trees"), a.scatter(), b.scatter())}
    stamps = _poses(a.stamps, b.stamps)
    units = _poses(a.level_units, b.level_units)
    base = (not a.info["issues"] and not b.info["issues"] and a.info["build"] == b.info["build"]
            and not settings and all(r["exact"] for r in (*terrain.values(), *scatter.values())))
    return dict(reference=a.info, generated=b.info, same_directory=a.path == b.path,
                static_exact=base and stamps["exact"] and units["exact"],
                static_within_tolerance=base and stamps["within_tolerance"] and units["within_tolerance"],
                pose_tolerance=dict(translation_m=POSITION_M, max_basis_component=BASIS),
                settings_differences=settings, terrain=terrain, scatter=scatter,
                time_of_day=dict(reference=_sun(a.path), generated=_sun(b.path)),
                stamps=stamps, level_units=units,
                unassociated_units=_poses(a.unassociated_units, b.unassociated_units))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("generated", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSON here instead of stdout")
    args = parser.parse_args()
    try:
        report = compare(args.reference, args.generated)
        data = json.dumps(report, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(data + "\n", encoding="utf-8")
        else:
            print(data)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    return 0 if report["static_within_tolerance"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
