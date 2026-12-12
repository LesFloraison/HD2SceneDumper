"""Partition a unit's GLB primitives into disjoint rigid instance groups."""

from collections import Counter
import numpy as np

from unit_bindings import compile_parts, resolve_parts


def partition(model, resource, entries, nodes, key, hidden=None, display_parts=()):
    # Each group carries *all* instances in the original scene order. A missing
    # binding for just one instance must fall back to that instance's own root.
    roots = np.asarray([u["pose"] for u in entries], "<f4").reshape(-1, 4, 4)
    names = [name for name, _, _ in model.parts("unit")]
    compiled = compile_parts(model, resource)
    placements = {}
    verified = {}
    changed = 0
    hierarchy_checked = False
    for index, unit in enumerate(entries):
        hierarchy_names = set()
        for name, pose in resolve_parts(compiled, unit, nodes, hierarchy_names).items():
            if name not in verified:
                hash_key, node, parent, inverse = compiled.parts[name]
                verified[name] = dict(name_key=hash_key, node=node, parent=parent,
                                      bind=resource.bind[node].ravel().tolist(), indices=[])
            verified[name]["indices"].append(index)
            if name in hierarchy_names:
                verified[name].setdefault("graph_indices", []).append(index)
                hierarchy_checked = True
            # Single precision world matrices near the map edge have ~0.1 mm
            # spacing. Keep the original root for roundoff in bind cancellation.
            delta = np.abs(pose - roots[index])
            if delta[:3].max() <= 1e-6 and delta[3].max() <= 1e-4:
                continue
            if name not in placements:
                placements[name] = roots.copy()
            placements[name][index] = pose
            changed += 1

    # Pose and visibility both belong to instances. The same mesh may be
    # intact in one building, and replaced by a rubble mesh in another.
    hidden = hidden or {}
    groups = {}
    for name in sorted(set(names)):
        matrices = placements.get(name, roots)
        signature = (name in display_parts, frozenset(hidden.get(name, ())), matrices.tobytes())
        groups.setdefault(signature, (set(), matrices))[0].add(name)
    batches = []
    for i, (members, transforms) in enumerate(sorted(groups.values(), key=lambda g: g[1] is not roots)):
        asset = key if i == 0 else f"{key}_part{i:03}"
        batches.append((asset, members, transforms))
    evidence = dict(unit_ids=[u["id"] for u in entries], parts=names, bindings=verified,
                    assets=[g[0] for g in batches])
    if hierarchy_checked:
        evidence["disk_parents"] = list(compiled.parents)
    if hidden:
        evidence["mask_zero"] = {k: sorted(v) for k, v in hidden.items()}
    if display_parts:
        evidence["display_parts"] = sorted(display_parts)
    stats = dict(disk=compiled.reasons, runtime=compiled.runtime, changed=changed,
                 candidates=len(compiled.parts), extra_assets=max(len(batches)-1, 0),
                 parts=len(set(names)), part_instances=len(entries)*len(set(names)))
    return batches, evidence, stats


def record_partition(job, report, key, evidence, stats):
    job.setdefault("unit_components", {})[key] = evidence
    totals = report.setdefault("rigid_parts", {})
    for k, value in stats.items():
        if k in ("disk", "runtime"):
            totals[k] = dict(Counter(totals.get(k, {})) + value)
        else:
            totals[k] = totals.get(k, 0) + value
