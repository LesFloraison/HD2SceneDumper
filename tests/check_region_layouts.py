"""Exercise configured region variants without captures or UE.

This is a coverage check, not an accuracy claim. Keep the selected inputs in
the report so an individual case can also be run by generate_independent.py.
Type 2 requires the GPU helpers for its terrain-dependent lot placement.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generate_layout import attempts, level_origins
from generation_config import GenerationConfig, _modes
from generation_seed import derive_fields, encode_seed


@lru_cache(maxsize=1)
def config_for(directory):
    config = GenerationConfig(directory / "data")
    if config.mission_rules is None:
        raise ValueError("Run prepare_mission_rules.py first")
    return config


def recipes(config, difficulty, seed, map_types=(0, 1)):
    """Find one deterministic input per requested region and positive-weight map type."""
    targets = {}
    for planet in config.planets:
        for branch in (0, 1):
            for variant, region in config.variants(planet, branch):
                if variant.f32(0x10) <= 0:
                    continue
                for mode in _modes(region):
                    kind = mode.u8(0x1d)
                    if kind in map_types and mode.f32(4) > 0 and not mode.u32(8):
                        targets.setdefault((variant.text(0), kind), (planet, branch, mode.u8(0x1c)))
    # Regular three-faction action sets. Vary the faction and the seed while
    # retaining every other input, without overriding the region draw.
    operations = (0x8c136427, 0xa7508e58, 0xa6b6b774)
    for i, ((name, kind), (planet, branch, flag)) in enumerate(targets.items()):
        target = dict(region=name, map_type=kind)
        if kind in (2, 3):
            # Prefer an ordinary mission restricted to this region flag. The
            # generator still selects the actual region and pattern by weight.
            choices = sorted((len(m["flags"]), mid) for mid, m in config.mission_rules.missions.items()
                             if m["enabled"] and m["kind"] == 1 and flag in m["flags"]
                             and m["low"] <= difficulty <= m["high"])
            if not choices:
                yield dict(target, error="No enabled ordinary mission for this difficulty and region")
                continue
        for j in range(360):
            recipe = dict(operation_seed=(seed + j*173) & 0xffffffff, mission_index=0,
                          difficulty=difficulty, planet_settings=planet, flag_c5=branch, effect_ids=[])
            if kind in (2, 3):
                recipe["mission_id"] = choices[j % len(choices)][1]
            else:
                recipe["operation_settings_id"] = operations[(i+j) % len(operations)]
            try:
                fields = derive_fields(recipe, config=config)
                params = config.parameters(fields)
            except ValueError:
                continue
            if (params["region_name"], params["map_type"]) == (name, kind):
                yield dict(target, recipe=recipe, race=fields["race"], seed=encode_seed(fields))
                break
        else:
            yield dict(target, error="No matching action among 360 candidate inputs")


def check(directory, case, limit, tools=Path("build")):
    if "error" in case:
        return case
    config = config_for(directory)
    fields = derive_fields(case["recipe"], config=config)
    if case["map_type"] == 2:
        from generation_terrain import structured_attempts
        rows, _ = structured_attempts(config, fields, tools, count=limit)
        row = rows[-1]
        levels = level_origins(config, fields, row)
        return dict(case, levels=levels["level_count"], attempts=len(rows), effective_seed=row["seed"],
                    city_lots=len(row["city_lots"]), wall_stamps=len(row["wall_stamps"]),
                    limitations=row["structured_limitations"])
    for row in attempts(config, fields, count=limit, include_levels=True):
        if not row["convoy"]["retry"]:
            levels = level_origins(config, fields, row)
            return dict(case, levels=levels["level_count"], attempts=row["index"]+1,
                        effective_seed=row["seed"])
    raise RuntimeError("No accepted layout")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--map-types", nargs="+", type=int, choices=range(4), default=(0, 1))
    parser.add_argument("--tools", type=Path, default=Path("build"))
    parser.add_argument("--difficulty", type=int, default=7, choices=range(1, 12))
    parser.add_argument("--seed", type=int, default=234561234)
    parser.add_argument("--max-attempts", type=int, default=128)
    args = parser.parse_args()
    config = config_for(args.config)
    cases = list(recipes(config, args.difficulty, args.seed, args.map_types))
    if not cases or args.workers < 1 or not 1 <= args.max_attempts <= 128:
        parser.error("Need configured regions, positive worker count and 1–128 attempts")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as out, ProcessPoolExecutor(args.workers) as pool:
        jobs = {pool.submit(check, args.config, case, args.max_attempts, args.tools): i
                for i, case in enumerate(cases)}
        for job in as_completed(jobs):
            i = jobs[job]
            try:
                cases[i] = job.result()
            except Exception as exc:
                cases[i]["error"] = f"{type(exc).__name__}: {exc}"
            case = cases[i]
            print(case["region"], case["map_type"], case.get("error") or case["levels"], flush=True)
        passed = sum("error" not in case for case in cases)
        json.dump(dict(total=len(cases), passed=passed, cases=cases), out, indent=2)
        out.write("\n")
    print(f"Generated {passed}/{len(cases)} layouts")
    return int(passed != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
