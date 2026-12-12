"""Compare independently built diagrams with optional native graph traces.

Generation inputs are command-line settings. Trace data is used only after
prediction, including the attempt seeds and the graph's array ordering.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

import numpy as np

from generation_config import GenerationConfig
from generation_grid import predict_grid
from generation_passes import retry_seed
from generation_routes import predict_routes
from generation_voronoi import build_diagram
from generation_voronoi_regions import basic_heights, paint_corners


def rows(diagram):
    """Diagnostic serialization with the same stable ordinal links as the mod."""
    return {
        "cells": [[*xy, *links] for xy, links in zip(diagram.sites, diagram.cells, strict=True)],
        "vertices": [[*xy, *links] for xy, links in zip(diagram.vertices, diagram.vertex_edges, strict=True)],
        "edges": [[*e.vertices, *e.cells, *e.points[0], *e.points[1]] for e in diagram.edges],
    }


def _pack(key, row):
    if not isinstance(row, list):
        raise ValueError("Expected a graph row")
    if key == "edges":
        if len(row) != 8:
            raise ValueError("Expected four links and two XY pairs")
        return struct.pack("<4i4f", *row)
    if not 2 <= len(row) <= 18:
        raise ValueError("Expected XY and at most sixteen incident edge links")
    return struct.pack("<2fI" + "i" * (len(row) - 2), *row[:2], len(row) - 2, *row[2:])


def fingerprint(record):
    """Digest the ordered float32 geometry and every signed graph index."""
    digest = hashlib.sha256()
    for key in ("cells", "vertices", "edges"):
        digest.update(struct.pack("<I", len(record[key])))
        for row in record[key]:
            digest.update(_pack(key, row))
    return digest.hexdigest()


def compare(diagram, sample):
    """Check bit-exact geometry, order, connectivity and all link multiplicities."""
    predicted = rows(diagram)
    result = dict(verified=True)
    for key in predicted:
        expected, observed = predicted[key], sample[key]
        summary = dict(expected=len(expected), observed=len(observed), matching=0)
        for i, (a, b) in enumerate(zip(expected, observed)):
            if _pack(key, a) == _pack(key, b):
                summary["matching"] += 1
            elif "first_difference" not in summary:
                summary["first_difference"] = dict(index=i, expected=a, observed=b)
        if not (len(expected) == len(observed) == summary["matching"]):
            result["verified"] = False
        result[key] = summary
    result["predicted_sha256"] = fingerprint(predicted)
    result["observed_sha256"] = fingerprint(sample)
    return result


def compare_regions(seed, grid, routes, region, samples):
    """Check ops 117, first 121 and 116. The first observation after op 116
    must precede changes to height groups by later passes.
    """
    boxes, owners = paint_corners(grid, routes)
    heights = basic_heights(seed, grid, routes, region)
    result = dict(verified=True, draws=heights["draws"], end_state=heights["end_state"])
    first = next((s for s in samples if s["seed"] == seed and "owners" in s and s["progress"] < 37), None)
    basic = next((s for s in samples if s["seed"] == seed and "noise" in s), None)
    if not first or not basic:
        return dict(verified=False, issue="Missing initial owner or noise sample")
    result.update(owner_progress=first["progress"], height_progress=basic["progress"])
    for name, pred, observed, dtype in (
            ("bounds", boxes, [r[5:9] for r in first["regions"]], "<f4"),
            ("owners", owners, first["owners"], "<u2"),
            ("noise", heights["noise"], basic["noise"], "<f4"),
            ("groups", heights["groups"], [r[1] for r in basic["regions"]], "<i4")):
        a, b = np.asarray(pred, dtype), np.asarray(observed, dtype)
        matching = sum(x.tobytes() == y.tobytes() for x, y in zip(a, b))
        result[name] = dict(expected=len(a), observed=len(b), matching=matching)
        result["verified"] &= len(a) == len(b) == matching
    return result


def verify(folder, *, seed, attempts, mission_fraction, margin,
           world=2048, fraction=680/1024, grid_spacing=16, route_spacing=40,
           region_config=None, region_index=None):
    """Check both graph traces with explicit seed, restart count and settings."""
    if not 1 <= attempts <= 128:
        raise ValueError("Expected 1..128 generation attempts")
    bounds, points = predict_grid(world, grid_spacing, fraction)
    grid = build_diagram(points, bounds)
    if (region_config is None) != (region_index is None):
        raise ValueError("Specify both region_config and region_index")
    if region_config is not None:
        if region_index < 0:
            raise ValueError("Use a zero-based region settings index")
        region = GenerationConfig(region_config).records("region_settings")[region_index]
        with (folder / "region_trace.jsonl").open(encoding="utf-8") as f:
            region_trace = [r for r in map(json.loads, f) if "owners" in r or "noise" in r]
    results = []
    with (folder / "grid_voronoi.jsonl").open(encoding="utf-8") as grids, (
            folder / "route_voronoi.jsonl").open(encoding="utf-8") as routes:
        for _ in range(attempts):
            p = predict_routes(seed, world=world, spacing=route_spacing, fraction=fraction,
                               mission_fraction=mission_fraction, margin=margin)
            route_graph = build_diagram(p["sites"], p["bounds"], routes=True)
            check = dict(seed=seed, verified=True)
            if region_config is not None:
                check["regions"] = compare_regions(seed, grid, route_graph, region, region_trace)
                check["verified"] &= check["regions"]["verified"]
            for name, stream, diagram in (("grid", grids, grid), ("route", routes, route_graph)):
                line = stream.readline()
                if not line:
                    check[name] = dict(verified=False, issue="Missing attempt")
                else:
                    sample = json.loads(line)
                    outcome = compare(diagram, sample)
                    outcome.update(observed_seed=sample["seed"], progress=sample["progress"])
                    outcome["verified"] &= sample["seed"] == seed
                    check[name] = outcome
                check["verified"] &= check[name]["verified"]
            results.append(check)
            seed = retry_seed(seed)
        extra = bool(grids.readline() or routes.readline())
    return dict(verified=not extra and all(r["verified"] for r in results),
                extra_samples=extra, attempts=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", type=lambda s: int(s, 0), required=True)
    parser.add_argument("--attempts", type=int, required=True)
    parser.add_argument("--mission-fraction", type=float, required=True)
    parser.add_argument("--margin", type=float, required=True)
    parser.add_argument("--region-config", type=Path, help="Directory of unpacked source dl_bin tables")
    parser.add_argument("--region-index", type=int, help="Zero-based GenerationRegionSettings row")
    result = verify(**vars(parser.parse_args()))
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
