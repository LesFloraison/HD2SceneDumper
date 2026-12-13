"""Check already written independent predictions against optional SDK diagnostics."""
import argparse
import json
import math
from pathlib import Path
import struct

from generation_stamps import ordered_stamps


def _location(t):
    if len(t) == 9:
        return struct.pack("<I2B3fBBH", *t)
    if t[6] == 0:
        # Native satellite loc[0] is a pointer to another record rather than
        # a location-group object. Only compare its stable instance fields.
        t = [0, 0, 0, *t[3:]]
    return struct.pack("<I2B3fBBHQ3f", *t[:9], int(t[9], 16), *t[10:])


def _predicted(t):
    values = [t[k] for k in ("group", "category", "variant", "x", "y", "z", "kind",
                             "subregion", "flags", "stamp_id", "x", "y", "angle")]
    return _location(values if int(t["stamp_id"], 16) else values[:9])


def _cluster(t):
    return struct.pack("<fffB" + "H"*(len(t)-4), *t)


def _compare(expected, actual, key, observed_key=None):
    observed_key = observed_key or key
    bad = [i for i, (x, y) in enumerate(zip(expected, actual)) if key(x) != observed_key(y)]
    return dict(expected=len(expected), observed=len(actual),
                matching=min(len(expected), len(actual))-len(bad), differences=bad[:8],
                verified=len(expected) == len(actual) and not bad)


def _stamp(record):
    return struct.pack("<Q8f", int(record[0], 16), *record[1:])


def compare_levels(prediction, reference):
    """Compare by world index, resource ID and every float of each matrix, in order."""
    def level(record):
        pose = record["pose"]
        if len(pose) != 16 or not all(math.isfinite(v) for v in pose):
            raise ValueError("Expected a finite 4x4 level pose")
        # JSON integer -0 becomes 0. Both describe the same transform.
        return struct.pack("<IQ16f", record["world_index"], int(record["hash"], 16),
                           *(value or 0.0 for value in pose))

    for scene in prediction, reference:
        if not scene["levels"] or scene["level_count"] != len(scene["levels"]):
            raise ValueError("Missing levels or inconsistent count")
    return _compare(prediction["levels"], reference["levels"], level)


def _predicted_stamp(t):
    return _stamp([t["stamp_id"], t["x"], t["y"], t["yaw"], *t["bounds"], t["offset"]])


def _matches_origins(layout, generated):
    """Compare authored stamp IDs before any planet-specific level redirects."""
    row = layout["attempts"][-1]
    origins = ordered_stamps(row)
    levels = generated["levels"]
    structured = row.get("experimental_structured") and row.get("stage") == "structured_layout"
    return (bool(row.get("terrain_stamps") or structured and row.get("city_lots"))
            and row["seed"] == layout["effective_seed"] and not row["convoy"]["retry"]
            and len(levels) in (len(origins), len(origins)+1)
            and all((g.get("source_hash", g["hash"]), g["pose"]) == ("0x"+s["stamp_id"], s["pose"])
                    for g, s in zip(levels, origins)))


def verify(layout, folder, stamp_folder=None):
    def read(name, source=folder):
        with (source / f"{name}_trace.jsonl").open(encoding="utf-8") as stream:
            return list(map(json.loads, stream))

    layouts, clusters, regions = map(read, ("layout", "cluster", "region"))
    if stamp_folder:
        stamps = read("stamp", stamp_folder)
        oriented = read("layout", stamp_folder)
        roads = read("road", stamp_folder)
        detailed_regions = read("region", stamp_folder)
        paths = read("segment", stamp_folder)
        heights = read("height", stamp_folder)
    runs = []
    for pred in layout["attempts"]:
        seed = pred["seed"]
        result = dict(seed=seed)
        runs.append(result)

        def sample(rows, start, stop, key):
            return next((row for row in rows if row["seed"] == seed and key in row and
                         start <= row["progress"] <= stop), None)

        for name, start, stop in (("initial", 17, 18), ("spread", 21, 28), ("exploration", 33, 33),
                                  ("locations", 36, 38)):
            row = sample(layouts, start, stop, "locations")
            result[name] = _compare(pred[name], row["locations"] if row else [], _predicted, _location)
        row = sample(clusters, 18, 28, "clusters")
        expected = [[g["x"], g["y"], g["radius"], g["subregion"], *g["members"]] for g in pred["clusters"]]
        result["clusters"] = _compare(expected, row["clusters"] if row else [], _cluster)
        row = sample(regions, 9, 36, "owners")
        result["route_owners"] = _compare(pred["route_owners"], row["owners"] if row else [], int)
        result["route_bounds"] = _compare(pred["route_bounds"],
                                          [r[5:9] for r in row["regions"]] if row else [],
                                          lambda q: struct.pack("<4f", *q))
        row = sample(regions, 23, 36, "noise")
        result["grid_noise"] = _compare(pred["grid_noise"], row["noise"] if row else [],
                                        lambda x: struct.pack("<f", x))
        for col, name in enumerate(("subregion_ids", "height_groups", "special_indices", "cell_types")):
            # The second attachment (index 39) is the next pass that
            # writes these columns. Exploration only consults them.
            row = sample(regions, 27, 39, "regions")
            values = [t[col] for t in row["regions"]] if row else []
            result[name] = _compare(pred[name], values, int)
        row = sample(layouts, 36, 176, "states")
        slots = {7: 5, 22: 13, 6: 14, 23: 15, 139: 18, 118: 21, 116: 22, 120: 24, 124: 26,
                 "mandatory": 28, "secondary": 31, "optional": 32, 142: 33, 133: 34, 40: 35}
        result["state_mismatches"] = [op for op, pos in slots.items()
                                      if not row or row["states"][pos] != pred["states"][str(op)]]
        if stamp_folder:
            row = sample(stamps, 51, 88, "stamps")
            result["location_stamps"] = _compare(
                pred["location_stamps"], row["stamps"] if row else [], _predicted_stamp, _stamp)
            origins = ordered_stamps(pred)
            if len(origins) > len(pred["location_stamps"]):
                row = sample(stamps, 92, 104, "stamps")
                result["all_stamps"] = _compare(
                    origins, row["stamps"] if row else [],
                    _predicted_stamp, _stamp)
            row = sample(oriented, 51, 88, "connection_counts")
            result["connections"] = _compare(
                [0] * len(pred["locations"]), row["connection_counts"] if row else [], int)
            result["orientation"] = _compare(
                pred["location_stamps"], [r for r in row["locations"] if len(r) > 9] if row else [],
                lambda s: struct.pack("<3f", s["x"], s["y"], s["yaw"]),
                lambda r: struct.pack("<3f", *r[10:13]))
            row = sample(detailed_regions, 40, 48, "regions")
            for col, name in ((0, "final_subregion_ids"), (1, "final_height_groups"), (3, "final_cell_types")):
                result[name] = _compare(pred[name], [t[col] for t in row["regions"]] if row else [], int)
            for name, start, stop in (("edge_flags", 40, 47), ("priority_flags", 48, 57),
                                      ("merged_flags", 58, 88), ("road_flags", 89, 89)):
                row = sample(roads, start, stop, "roads")
                result[name] = _compare(pred[name], [t[6] for t in row["roads"]] if row else [], int)
            result["road_widths"] = _compare(pred["road_widths"], [r[4] for r in row["roads"]] if row else [],
                                              lambda x: struct.pack("<f", x))
            row = sample(paths, 63, 75, "segments")
            result["merged"] = _compare(pred["merged"], row["merged"] if row else [], tuple)
            expected = [[kind, flag, *(q for p in pred["road_segments"].get(str(i), []) for q in p)]
                        for i, (kind, flag) in enumerate(zip(pred["road_types"], pred["merged_flags"]))]
            result["segments"] = _compare(expected, row["segments"] if row else [],
                                          lambda t: struct.pack("<BB" + "f"*(len(t)-2), *t))
            later_slots = {"reattach": 39, 8: 42, 134: 47, 19: 57, 9: 71, 135: 88}
            if pred.get("terrain_stamps"):
                later_slots[43] = 91
            if pred["height_sites"]:
                row = sample(heights, 67, 76, "cells")
                result["height_sites"] = _compare(
                    [xy for group in pred["height_sites"] for xy in group], row["cells"] if row else [],
                    lambda t: struct.pack("<2f", *t[:2]))
                later_slots[3] = 66
            row = sample(oriented, max(later_slots.values())+1, 176, "states")
            result["state_mismatches"].extend(op for op, pos in later_slots.items()
                                              if not row or row["states"][pos] != pred["states"][str(op)])
        result["verified"] = not result["state_mismatches"] and all(
            v["verified"] for v in result.values() if isinstance(v, dict))
    seeds = list(dict.fromkeys(row["seed"] for row in layouts))
    attempts_match = (seeds == [p["seed"] for p in layout["attempts"]] and bool(seeds) and
                      layout["effective_seed"] == seeds[-1] and
                      [p["convoy"]["retry"] for p in layout["attempts"]] == [True]*(len(seeds)-1)+[False])
    return dict(stage=layout["stage"], attempts=runs, attempts_match=attempts_match,
                verified=attempts_match and all(r["verified"] for r in runs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("diagnostics", type=Path, nargs="?")
    parser.add_argument("--stamps", type=Path, help="Optional run with stamp and orientation samples")
    parser.add_argument("--levels", type=Path, nargs=2, metavar=("PREDICTED", "REFERENCE"),
                        help="Compare two stamps.json files in world order")
    args = parser.parse_args()
    if not args.diagnostics and (args.stamps or not args.levels):
        parser.error("Supply a diagnostics directory or --levels PREDICTED REFERENCE")
    layout = json.loads(args.prediction.read_text(encoding="utf-8"))
    result = verify(layout, args.diagnostics, args.stamps) if args.diagnostics else {"verified": True}
    if args.levels:
        generated, observed = (json.loads(p.read_text(encoding="utf-8")) for p in args.levels)
        if not _matches_origins(layout, generated):
            parser.error("Predicted levels do not correspond to the accepted layout")
        result["levels"] = compare_levels(generated, observed)
        result["verified"] &= result["levels"]["verified"]
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["verified"] else 1)
