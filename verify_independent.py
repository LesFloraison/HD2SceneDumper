"""Compare an already generated scene with an early native control or an F9 snapshot.

Run only after generation. No reference input is forwarded to the generator.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from subprocess import SubprocessError

from compare_generation import Capture, compare, _pose
from generation_config import COMPONENT_MISSIONS
from generation_mission_rules import MISSION_DELTAS_SHA256, MISSION_MODIFIERS_SHA256, STRUCTURED_DISTANCES_SHA256
from generation_seed import decode_seed, derive_fields, load_seed


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _units(path):
    # Level numbers refer to the ordered stamp table. Zero includes objects
    # that never belonged to a level and objects added by the simulation.
    return Counter((u["level"], *_pose(u)) for u in _read(path/"scene.json")["units"])


def _totals(first, second):
    count = (first & second).total()
    return dict(reference=first.total(), generated=second.total(), exact_matches=count,
                exact=count == first.total() == second.total())


def _counts(reference, generated):
    def by_level(rows):
        counts = Counter()
        for (level, resource, _), n in rows.items():
            if level:
                counts[level, resource] += n
        return counts
    return _totals(by_level(reference), by_level(generated))


def _stable(reference, control, generated):
    stable = reference & control
    result = {}
    for key, numbered in (("level_units", True), ("unassociated_units", False)):
        subset = Counter({k: n for k, n in stable.items() if bool(k[0]) == numbered})
        result[key] = dict(shared_by_both_references=subset.total(),
                           also_in_generated=(subset & generated).total())
    return result


def _contact_errors(reference, generated, resources):
    """Measure Z only for unique, otherwise bit-exact grounded placements."""
    def index(rows):
        values = defaultdict(list)
        for (level, resource, pose), count in rows.items():
            if not level and resource in resources:
                values[resource, pose[:14]].extend([pose[14]]*count)
        return values
    a, b = index(reference), index(generated)
    errors = [abs(heights[0]-b[k][0]) for k, heights in a.items()
              if len(heights) == 1 and len(b.get(k, ())) == 1]
    return dict(reference=sum(map(len, a.values())), generated=sum(map(len, b.values())),
                unique_pairs=len(errors), exact_heights=errors.count(0),
                max_error_mm=max(errors)*1000 if errors else None)


def _validate_manifest(folder, seed, config=None):
    manifest = _read(folder/"independent.json")
    request = decode_seed(seed)
    if (manifest.get("source") != "independent_generation" or manifest["build"] != 25480438 or
            manifest["seed"] != seed or manifest["fields"] != request or
            manifest["attempts"][0] != request["mission_seed"] or
            manifest["effective_seed"] != manifest["attempts"][-1]):
        raise ValueError("Generation manifest does not match the requested operation")
    params = manifest.get("parameters", {})
    # Older manifests predate these two projections. A null fingerprint marks
    # a run made with equivalent built-in tables for the same game version.
    for key, digest in (("mission_modifiers_sha256", MISSION_MODIFIERS_SHA256),
                        ("structured_distances_sha256", STRUCTURED_DISTANCES_SHA256)):
        if key in params and params[key] not in (None, digest):
            raise ValueError(f"Unexpected generation table fingerprint: {key}")
    if config is not None and ("mission_modifiers_sha256" in params or "structured_distances_sha256" in params):
        expected = config.parameters(request, restarts=len(manifest["attempts"])-1)
        if any(params.get(k) != expected[k] for k in ("region_id", "map_type", "mission_fraction")):
            raise ValueError("Mission radius or region disagrees with the static configuration")
        for key in ("mission_modifiers_sha256", "structured_distances_sha256"):
            if (key in params) != (key in expected):
                raise ValueError(f"Unexpected generation table selection: {key}")
    if request["mission_kind"] in COMPONENT_MISSIONS:
        if manifest.get("mission_deltas_sha256") != MISSION_DELTAS_SHA256:
            raise ValueError("Unexpected mission delta fingerprint")
        if config is not None:
            expected = config.parameters(request)["mission_fraction"]
            if manifest.get("mission_rules_sha256") != config.mission_rules.sha256:
                raise ValueError("Unexpected mission rule fingerprint")
            if params.get("mission_fraction") != expected:
                raise ValueError("Mission radius disagrees with the mission components")
            boundary = params.get("boundary_fraction", expected)
            if type(boundary) not in (int, float) or not expected <= boundary <= 1:
                raise ValueError("Invalid final mission boundary")
    if "operation" in manifest:
        op = manifest["operation"]
        context = manifest.get("context")
        if (derive_fields(op["recipe"], config=config) != request or
                (context is not None and context["territory_index"] != op["territory_index"])):
            raise ValueError("Operation recipe or territory disagrees with the generated scene")
    files = ["height.u16", "zone.u32", "material.u32"]
    if "static_inputs" in manifest:
        files.extend(("scene.json", "stamps.json", "terrain.json", "sky.json", "water.json", "scatter.bin"))
    for name in files:
        with (folder/name).open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != manifest["sha256"][name]:
                raise ValueError(f"Generated field changed after generation: {name}")
    return manifest


def _compare(folder, reference, generated):
    if reference.resolve() == folder.resolve():
        raise ValueError("The generated scene cannot be its own reference")
    raw = compare(reference, folder)
    a, b = Capture(reference), Capture(folder)
    ordered = a.stamps == b.stamps
    units = _units(reference)
    same_scatter = all(row["reference_sha256"] == row["generated_sha256"] for row in raw["scatter"].values())
    exact_fields = (ordered and same_scatter and not raw["settings_differences"] and
                    not a.info["issues"] and not b.info["issues"] and a.info["build"] == b.info["build"] and
                    all(row["exact"] for row in raw["terrain"].values()))
    numbered = _counts(units, generated)
    from generation_markers import _PAIRS
    contacts = {f"0x{resource:016x}" for resource, ground in _PAIRS.values() if ground}
    summary = dict(ordered_stamps_exact=ordered, scatter_bytes_exact=same_scatter,
                   terrain_stamps_scatter_exact=exact_fields, level_resource_counts=numbered,
                   contact_heights=_contact_errors(units, generated, contacts),
                   all_placed_unit_roots=_totals(units, generated),
                   all_compared_raw_records_exact=exact_fields and units == generated)
    return dict(summary=summary, raw=raw), units


def verify(folder, seed, control, history=None, *, ue=False, physics_settings=None, repeat=None, config=None):
    if control is None and (history is None or repeat is not None):
        raise ValueError("Supply --control or --history. A repeated control requires --control")
    manifest = _validate_manifest(folder, seed, config)
    generated = _units(folder)
    if physics_settings is not None:
        from compare_physics import audit, resource_classes
        units = _read(folder/"scene.json")["units"]
        classes, physics = resource_classes({k[1] for k in generated}, _read(physics_settings))
    if control is not None:
        request = _read(control.parent/"input.json")
        if request["seed"] != seed:
            raise ValueError("Native control has a different F3FB input")
    if repeat is not None:
        if (repeat.resolve() in {p.resolve() for p in (control, history) if p is not None}
                or repeat.parent.resolve() == control.parent.resolve()):
            raise ValueError("Use a separate run for the repeated native control")
        other = _read(repeat.parent/"input.json")
        if any(request[k] != other[k] for k in ("seed", "delay_ms", "drop")):
            raise ValueError("Repeated native control has a different F3FB, delay or drop")
    report = dict(manifest=manifest, initial_control_available=control is not None)
    references = {}
    if control is not None:
        report["control"], references["control"] = _compare(folder, control, generated)
    if history is not None:
        if control is not None and history.resolve() == control.resolve():
            raise ValueError("Use a separate F9 snapshot for the historical comparison")
        report["history"], references["history"] = _compare(folder, history, generated)
        if control is not None:
            report["shared_roots"] = _stable(references["history"], references["control"], generated)
        else:
            report["limitation"] = ("F9 only. The seed was checked against the generated scene only. "
                                    "The snapshot can include changes after deployment.")
    if repeat is not None:
        report["repeat"], references["repeat"] = _compare(folder, repeat, generated)
        report["repeat"]["matched_inputs"] = {k: request[k] for k in ("seed", "delay_ms", "drop")}
    ok = all(report[key]["summary"]["all_compared_raw_records_exact"] for key in references)
    if physics_settings is not None:
        report["physics"] = dict(resources=physics, comparisons=audit(units, classes, references))
    if ue:
        from compare_imports import compare as compare_imports
        report["ue"] = compare_imports(history if history is not None else control, folder)
        ok = ok and report["ue"]["inputs_exact"]
    report.update(all_compared_records_exact=ok,
                  scope="Raw terrain, ordered level poses, scatter bytes and placed unit roots. "
                  "Shared roots are a multiset intersection. Actor classifications do not waive mismatches. "
                        "Lighting, animations and visual appearance are outside this verdict.")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--control", type=Path, help="Native scene under its input.json run")
    parser.add_argument("--history", type=Path, help="F9 snapshot, usable independently of an initial control")
    parser.add_argument("--repeat", type=Path, help="Another native control with the same input, delay and drop")
    parser.add_argument("--physics-settings", type=Path, help="Classify root actor bindings using settings.json")
    parser.add_argument("--ue", action="store_true", help="Compare both verified UE jobs as well")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        from generation_config import GenerationConfig
        config = GenerationConfig(args.config / "data")
        report = verify(args.folder, load_seed(args.seed, config=config), args.control, args.history,
                        ue=args.ue, config=config,
                        physics_settings=args.physics_settings, repeat=args.repeat)
        args.output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    except (KeyError, IndexError, TypeError, ValueError, OSError, SubprocessError) as exc:
        parser.error(str(exc))
    if "limitation" in report:
        print(report["limitation"])
    for key in ("control", "history", "repeat"):
        if key in report:
            print(key, json.dumps(report[key]["summary"]))
    if "shared_roots" in report:
        print("shared", json.dumps(report["shared_roots"]))
    if "physics" in report:
        print("physics", json.dumps(report["physics"]["resources"]["by_class"]))
    return 0 if report["all_compared_records_exact"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
