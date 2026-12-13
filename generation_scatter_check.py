"""Check procedural SpeedTrees and optional authored branch coverage.

Rasters are the output of prior terrain passes. They need not be in a capture.
Only the comparison opens terrain.json and scatter.bin.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from generation_scatter import RECORD, generate


def from_rasters(directory, *, pixels=4096, **settings):
    def load(name, dtype):
        path = directory / name
        if path.stat().st_size != pixels*pixels*np.dtype(dtype).itemsize:
            raise ValueError(f"Unexpected raster size for {name}")
        return np.memmap(path, mode="r", dtype=dtype, shape=(pixels, pixels))

    return generate(load("height.u16", "<u2"), load("material.u32", "<u4"),
                    load("zone.u32", "<u4"), **settings)


def compare(predicted, directory):
    info = json.loads((directory / "terrain.json").read_text(encoding="utf-8"))
    count = info["procedural_count"]
    path = directory / "scatter.bin"
    if (type(count) is not int or count < 0 or count > info["scatter_count"]
            or path.stat().st_size != info["scatter_count"] * RECORD.itemsize):
        raise ValueError("Invalid capture scatter counts or size")
    observed = np.fromfile(path, dtype=RECORD, count=count)
    n = min(count, len(predicted))
    a, b = predicted[:n], observed[:n]
    changed = a["v"].view("<u4") != b["v"].view("<u4")
    by_id = a["id"] != b["id"]
    different = np.flatnonzero(by_id | changed.any(axis=1))
    matching = n - len(different)
    result = dict(stage="procedural", predicted=len(predicted), observed=count, matching=matching,
                  verified=matching == count == len(predicted),
                  predicted_sha256=hashlib.sha256(predicted).hexdigest(),
                  observed_sha256=hashlib.sha256(observed).hexdigest(),
                  id_differences=int(by_id.sum()), component_differences=changed.sum(axis=0).tolist())
    if not result["verified"]:
        result["first_difference"] = int(different[0]) if len(different) else n
    return result


def _matches(tree, row):
    if tree.resource != row["id"]:
        return False
    v = row["v"]
    if abs(tree.scale-float(v[3])) > 1e-6:
        return False
    if tree.pivot_xy:
        # Validation only. Recover the fixed pivot after the game rotates
        # the entire prefab using its own ground normal.
        right, up = v[8:11], v[4:7]
        axes = np.stack((right, np.cross(up, right), up))
        actual = v[:2] - (tree.local_offset_in_tree_axes @ axes)[:2]
        return np.linalg.norm(actual-tree.pivot_xy) < .001
    return math.hypot(tree.xyz[0]-v[0], tree.xyz[1]-v[1]) < .001


def static_coverage(placements, observed):
    """Test whether the observed order is reachable by a legal sequence of choices.

    Track only possible prefix lengths. Never serialize a branch selected by
    looking at the reference, or treat coverage as an exact generation test.
    """
    lengths = {0}
    summary = dict(placements=len(placements), observed=len(observed),
                   fixed_records=sum(len(p.branches[0].trees) for p in placements if len(p.branches) == 1),
                   candidate_records=sum(len(b.trees) for p in placements for b in p.branches))
    for p in placements:
        lengths = {i+len(b.trees) for i in lengths for b in p.branches
                   if i+len(b.trees) <= len(observed)
                   and all(_matches(t, observed[i+j]) for j, t in enumerate(b.trees))}
        if not lengths:
            summary.update(first_unreachable_stamp=p.stamp, root_offset=p.root)
            break
    summary.update(order_and_xy_covered=len(observed) in lengths)
    return summary


def check_static(stamps, cfg, level_dir, reference):
    from generation_scatter_static import expand, load_assets

    levels, external = load_assets(stamps, cfg, level_dir)
    predicted = list(expand(stamps, levels, external))
    info = json.loads((reference / "terrain.json").read_text(encoding="utf-8"))
    count = info["procedural_count"]
    if count < 0 or count + info["static_tree_count"] != info["scatter_count"]:
        raise ValueError("Invalid static tree counts")
    observed = np.fromfile(reference / "scatter.bin", dtype=RECORD, offset=count*RECORD.itemsize)
    if len(observed) != info["static_tree_count"]:
        raise ValueError("Wrong static tree record length")
    return static_coverage(predicted, observed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rasters", type=Path)
    parser.add_argument("--reference", type=Path, help="Check the predicted prefix against this capture")
    parser.add_argument("--output", type=Path, help="New file for the procedural prefix only")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sandy", type=Path, help="Use raw build-specific rules instead of bundled constants")
    source.add_argument("--seed", help="Recipe or descriptor for the planet and faction")
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--palette", nargs="+", type=int, help="Ordered IDs from the preceding zone pass")
    parser.add_argument("--density-tier", type=int, choices=range(4), default=2)
    parser.add_argument("--radius-m", type=float, help="Override radius from generation settings")
    parser.add_argument("--stamps", type=Path, help="Also test authored branch coverage for these stamp poses")
    parser.add_argument("--levels", type=Path, help="Raw level directory with hash filenames")
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    args = parser.parse_args()
    if not args.output and not args.reference:
        parser.error("Specify --output, --reference or both")
    if args.stamps and not args.reference:
        parser.error("--stamps requires --reference")
    if (args.palette is None) != (args.seed is None):
        parser.error("Provide --seed and --palette together")
    settings = dict(density_tier=args.density_tier)
    if args.seed is not None:
        from generation_config import GenerationConfig
        from generation_scatter_tables import rules_for
        from generation_seed import decode_seed, load_seed
        config = GenerationConfig(args.config / "data")
        fields = decode_seed(load_seed(args.seed, config=config))
        cfg = json.loads(args.settings.read_text(encoding="utf-8-sig"))
        rules = rules_for(config, fields, args.palette, cfg)
        params = config.parameters(fields)
        settings.update(zone_palette=args.palette, active_filter=fields["race"], species_rules=rules,
                        radius_m=params["world"] * params["fraction"] * .5)
    if args.radius_m is not None:
        settings["radius_m"] = args.radius_m
    if args.sandy:
        from generation_scatter_tables import from_binary
        settings["species_rules"] = from_binary(args.sandy.read_bytes())
    predicted = from_rasters(args.rasters, **settings)
    if args.output:
        with args.output.open("xb") as stream:
            predicted.tofile(stream)
    if args.reference:
        if args.stamps:
            stamps = json.loads(args.stamps.read_text(encoding="utf-8"))["levels"]
            cfg = json.loads(args.settings.read_text(encoding="utf-8-sig"))
            coverage = check_static(stamps, cfg, args.levels, args.reference)
        result = compare(predicted, args.reference)
        ok = result["verified"]
        if args.stamps:
            result = dict(procedural=result, static_branch_coverage=coverage)
            ok &= coverage["order_and_xy_covered"]
        print(json.dumps(result, indent=2))
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
