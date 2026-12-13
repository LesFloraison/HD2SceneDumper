"""Compare independently predicted CPU mesh hides with a historical F9 capture.

Only mesh-bearing roots with the same resource, level and near-equal pose are
paired. Also compare the level inventory without poses. A nonzero CPU mask
does not prove that the renderer drew the mesh.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from check_capture import load
from compare_generation import BASIS, POSITION_M, _pair, _pose
from generation_visibility import hidden_rows, load_visibility
from mod.read_nodes import BOUND, MASK_READ, NAME_READ, read_nodes
from unit_bindings import prepare_bindings


def _predict(generated, cfg):
    scene = load(generated/"scene.json")
    if (scene.get("source") != "independent_generation" or str(scene["build"]) != "25480438"
            or "nodes_file" in scene):
        raise ValueError("Expected an independent scene for build 25480438")
    units = [u for u in scene["units"] if u["meshes"]]
    by_key = defaultdict(list)
    for unit in units:
        by_key[unit["hash"]].append(unit)
    rules = load_visibility(cfg, load(generated/"stamps.json")["levels"], units)
    resources = prepare_bindings(cfg, set(by_key))
    predicted = {}
    for key, entries in by_key.items():
        if key not in resources:
            continue
        resource = resources[key]
        keys = [(m.key, m.node) for m in resource.meshes]
        if len(set(keys)) != len(keys):
            continue
        masks = hidden_rows(resource, entries, rules)
        for u in entries:
            if len(keys) == u["meshes"]:
                predicted[u["id"]] = dict.fromkeys(keys, False)
        for ordinal, indices in masks.items():
            for i in indices:
                uid = entries[i]["id"]
                if uid in predicted:
                    predicted[uid][keys[ordinal]] = True
    if not units or len({u["id"] for u in units}) != len(units):
        raise ValueError("Missing units or duplicate generated unit IDs")
    return units, predicted


def _key(unit):
    asset, pose = _pose(unit)
    return (asset, unit["level"]), pose


def _observed(rows):
    if any(r["flags"] != (BOUND | MASK_READ | NAME_READ) for r in rows):
        return None
    values = {(int(r["name_key"]), int(r["node"])): int(r["visibility_raw"]) == 0 for r in rows}
    return values if len(rows) == len(values) else None


def _inventory(units, masks):
    # Preserve each unit's entire mesh grouping and the multiplicity of copies.
    entries = Counter()
    for u in units:
        values = masks.get(u["id"])
        if u["level"] and values and len(values) == u["meshes"]:
            entries[u["level"], u["hash"], tuple(sorted(values.items()))] += 1
    return entries


def _measure(targets, units, predicted, nodes):
    left, _ = _pair(list(map(_key, targets)), list(map(_key, units)))
    observed = {u["id"]: _observed(nodes.unit_meshes(u["id"])) for u in targets}
    source, model = _inventory(targets, observed), _inventory(units, predicted)
    common = source & model
    inventory = dict(reference_resolved=sum(source.values()), generated_resolved=sum(model.values()),
                     matching_units=sum(common.values()),
                     matching_meshes=sum(n*len(m) for (_, _, m), n in common.items()),
                     matching_hides=sum(n*sum(hidden for key, hidden in m)
                                        for (_, _, m), n in common.items()))

    def empty():
        return Counter(reference_roots=0, generated_roots=0, paired_roots=0,
                       unresolved_roots=0, matching_roots=0, both_zero=0, both_nonzero=0,
                       missed_hides=0, extra_hides=0)
    levels = defaultdict(empty)
    mismatches = defaultdict(Counter)
    for u in units:
        levels[u["level"]]["generated_roots"] += 1
    for i, u in enumerate(targets):
        stats = levels[u["level"]]
        stats["reference_roots"] += 1
        if i not in left:
            continue
        stats["paired_roots"] += 1
        expected = observed[u["id"]]
        actual = predicted.get(units[left[i]]["id"])
        if (not expected or len(expected) != u["meshes"] or actual is None
                or expected.keys() != actual.keys()):
            stats["unresolved_roots"] += 1
            continue
        if expected == actual:
            stats["matching_roots"] += 1
        for key, hidden in expected.items():
            if hidden == actual[key]:
                stats["both_zero" if hidden else "both_nonzero"] += 1
            else:
                field = "missed_hides" if hidden else "extra_hides"
                stats[field] += 1
                mismatches[u["hash"]][field] += 1
    unassociated = levels.pop(0, empty())
    direct = empty()
    for stats in levels.values():
        direct.update(stats)
    return dict(level_units=direct, level_masks_ignoring_poses=inventory, unassociated_units=unassociated,
                mismatches_by_resource=dict(sorted(mismatches.items())),
                levels=dict(sorted(levels.items())))


def compare(reference, generated, cfg):
    # Finish predictions before opening anything in the reference directory.
    units, predicted = _predict(generated, cfg)
    scene = load(reference/"scene.json")
    nodes = read_nodes(reference, scene)
    if nodes is None or str(scene["build"]) != "25480438" or scene.get("source") == "independent_generation":
        raise ValueError("Expected a historical 25480438 scene with node and mesh tables")
    targets = [u for u in scene["units"] if u["meshes"]]
    result = _measure(targets, units, predicted, nodes)
    result.update(reference=str(reference.resolve()), generated=str(generated.resolve()),
                  pose_tolerance=dict(translation_m=POSITION_M, max_basis_component=BASIS))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("generated", type=Path)
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = compare(args.reference, args.generated, load(args.settings))
        data = json.dumps(result, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(data + "\n", encoding="utf-8")
        else:
            print(data)
    except (KeyError, OSError, TypeError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    # Require complete direct unit coverage even when all matched masks agree.
    direct = result["level_units"]
    complete = direct["matching_roots"] == direct["reference_roots"] == direct["generated_roots"] > 0
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
