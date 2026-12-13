"""Generate one layout per enabled city or factory mission without a reference."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generate_layout import level_origins
from generation_config import GenerationConfig, _modes
from generation_seed import derive_fields
from generation_terrain import structured_attempts


@lru_cache(maxsize=1)
def _config(path):
    cfg = GenerationConfig(path / "data")
    if not cfg.mission_rules:
        raise ValueError("Missing projected mission rules")
    return cfg


def inputs(cfg, seed, difficulty):
    """Prefer a planet with a single eligible region. Do not override the mode draw."""
    options = {}
    for planet in cfg.planets:
        for branch in (0, 1):
            variants = [(v, r) for v, r in cfg.variants(planet, branch) if v.f32(16) > 0]
            for _, region in variants:
                for mode in _modes(region):
                    if mode.u8(29) == 2 and mode.f32(4) > 0 and not mode.u32(8):
                        options.setdefault(mode.u8(28), []).append((len(variants), branch, planet))
    for key, m in cfg.mission_rules.missions.items():
        flags = set(m["flags"]).intersection(options)
        if not m["enabled"] or not flags:
            continue
        _, branch, planet = min(item for flag in flags for item in options[flag])
        yield dict(operation_seed=seed, mission_index=0 if m["kind"] == 3 else 1,
                   difficulty=max(m["low"], min(m["high"], difficulty)), mission_id=key,
                   planet_settings=planet, flag_c5=branch, effect_ids=[])


def check(args):
    directory, tools, recipe = args
    cfg = _config(directory)
    item = dict(recipe=recipe)
    try:
        fields = derive_fields(recipe, config=cfg)
        item.update(race=fields["race"], mission_kind=fields["mission_kind"])
        rows, _ = structured_attempts(cfg, fields, tools)
        row = rows[-1]
        levels = level_origins(cfg, fields, row)["levels"]
        lots = row["city_lots"]
        xy = np.array([(v["x"], v["y"]) for v in lots])
        if len(set(map(tuple, xy))) != len(lots):
            raise ValueError("Duplicate urban building center")
        if not np.isfinite(xy).all() or not np.all((xy >= 0) & (xy <= row["parameters"]["world"])):
            raise ValueError("Invalid urban building center")
        if not np.isfinite([s["pose"] for s in levels]).all():
            raise ValueError("Invalid level transforms")
        item.update(region=row["parameters"]["region_name"], levels=len(levels),
                    city_lots=len(lots), road_stamps=len(row["road_stamps"]),
                    wall_stamps=len(row["wall_stamps"]), natural_stamps=len(row["terrain_stamps"]),
                    attempts=len(rows), limitations=row["structured_limitations"])
    except Exception as exc:
        item["error"] = f"{type(exc).__name__}: {exc}"
    print(f'{recipe["mission_id"]:08x}', item.get("error", item.get("levels")), flush=True)
    return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--tools", type=Path, default=Path("build"))
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--difficulty", type=int, default=7, choices=range(1, 12))
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = list(inputs(_config(args.config), args.seed, args.difficulty))
    if not cases or args.workers < 1:
        parser.error("Need structured missions and a positive worker count")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output, ProcessPoolExecutor(args.workers) as pool:
        items = list(pool.map(check, [(args.config, args.tools, case) for case in cases]))
        passed = sum("error" not in item for item in items)
        json.dump(dict(total=len(items), passed=passed, cases=items), output, indent=2)
        output.write("\n")
    print(f"Generated {passed}/{len(items)} structured layouts")
    return int(passed != len(items))


if __name__ == "__main__":
    raise SystemExit(main())
