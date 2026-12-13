"""Audit action inputs across planet branches. No layout or live campaign data."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generation_config import GenerationConfig
from generation_seed import decode_seed, derive_fields, encode_seed


def primary_requirements(config, recipe, flags):
    """Explain an empty primary pool without changing or retrying the action."""
    rules = config.mission_rules
    mid, seed = rules.operation(recipe["operation_settings_id"], recipe["difficulty"],
                                recipe["operation_seed"], recipe["mission_index"], flags)
    mode = config.selection(dict(recipe, mission_id=mid, mission_seed=seed))[2]
    primary = [rules.objectives[oid] for oid, _, _, category, _, _ in rules.missions[mid]["slots"]
               if category == 0]
    return dict(mission_id=mid, selected_flag=mode.u8(0x1c),
                primary_flags={obj["name"]: obj["flags"] for obj in primary},
                no_matching_region=bool(primary) and all(obj["flags"] and flags.isdisjoint(obj["flags"])
                                                         for obj in primary))


def check(config, difficulty, seed):
    rules = config.mission_rules
    if not rules:
        raise ValueError("Prepare mission_rules.json before testing operation inputs")
    operations = {key: row for key, row in rules.operations.items()
                  if row["enabled"] and row["low"] <= difficulty <= row["high"]}
    branches, regions, factions = [], Counter(), Counter()
    resolved, rejected = 0, []
    for planet in config.planets:
        for branch in (0, 1):
            flags = config.region_flags(planet, branch, [])
            available = Counter()
            for key, op in operations.items():
                # Use only the broad eligibility filters here. Objective
                # restrictions and actual campaign availability can narrow them.
                if not any(m["enabled"] and m["race"] in (0, op["race"])
                           and m["low"] <= difficulty <= m["high"]
                           and flags.intersection(rules.region_flags(mid))
                           for mid, _ in op["entries"] for m in (rules.missions[mid],)):
                    continue
                recipe = dict(planet_settings=planet, operation_settings_id=key,
                              operation_seed=seed, difficulty=difficulty, mission_index=0,
                              flag_c5=branch, effect_ids=[])
                try:
                    fields = derive_fields(recipe, config=config)
                    if decode_seed(encode_seed(fields)) != fields or fields["race"] != op["race"]:
                        raise ValueError("Operation faction or F3FB round trip mismatch")
                    params = config.parameters(fields)
                except ValueError as exc:
                    item = dict(recipe=recipe, error=str(exc))
                    if str(exc) == "No primary objectives for the selected region":
                        item.update(primary_requirements(config, recipe, flags))
                    rejected.append(item)
                    continue
                available[fields["race"]] += 1
                regions[params["region_name"]] += 1
                resolved += 1
            factions.update(available.keys())
            branches.append(dict(planet=planet, branch=branch, flags=sorted(flags),
                                 resolved_by_faction=available))
    return dict(build=25480438, difficulty=difficulty, operation_seed=seed, mission_index=0,
                effect_ids=[], planets=len(config.planets), enabled_operations=len(operations),
                resolved=resolved, rejected=len(rejected), regions=regions,
                incompatible_primary_regions=sum(bool(item.get("no_matching_region")) for item in rejected),
                branches_with_input=sum(bool(b["resolved_by_faction"]) for b in branches),
                branches_by_faction=factions, branches=branches, rejections=rejected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--difficulty", type=int, default=7, choices=range(1, 12))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = check(GenerationConfig(args.config / "data"), args.difficulty, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, sort_keys=True)
        out.write("\n")
    print(f'{data["branches_with_input"]}/{len(data["branches"])} planet branches, '
          f'{data["resolved"]} inputs resolved, {data["rejected"]} rejected')
    return int(data["branches_with_input"] != len(data["branches"]) or data["rejected"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
