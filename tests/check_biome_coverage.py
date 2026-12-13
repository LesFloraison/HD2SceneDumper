"""Audit static planet/zone/faction combinations, with optional generated manifests.

No references or original scene generator are required. A validated output
only proves that an instance of that biome was generated and is intact.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generation_border import _zone_rule
from generation_config import GenerationConfig, _modes
from generation_scatter_tables import _FILENAME, _select, catalogue
from verify_independent import _validate_manifest


def coverage(directory, folders=()):
    config = GenerationConfig(directory / "data")
    library = catalogue(json.loads((directory / _FILENAME).read_bytes()))
    modes, generated = defaultdict(set), defaultdict(list)
    checked, errors = set(), []
    for planet, record in config.planets.items():
        biome = library[record.u32(0x2e8)][0]
        for branch in (0, 1):
            for variant, region in config.variants(planet, branch):
                if variant.f32(16) <= 0:
                    continue
                for mode in _modes(region):
                    if mode.f32(4) <= 0:
                        continue
                    kind = mode.u8(0x1d)
                    modes[biome].add(kind)
                    if kind not in (0, 1, 2, 3):
                        continue
                    for race in (2, 3, 4):
                        key = (planet, variant.u32(12), kind, race)
                        if key in checked:
                            continue
                        checked.add(key)
                        zones = sorted({rule.u32(4) for i in range(16)
                                        if (code := region.u32(0x238+68*i)) and
                                        (rule := _zone_rule(region, code, race)) and rule.u32(4)})
                        try:
                            _select(config, dict(planet_settings=planet, race=race), zones, library)
                        except ValueError as exc:
                            errors.append(dict(planet=planet, region=variant.text(0), map_type=kind,
                                               race=race, error=str(exc)))
    for folder in folders:
        seed = json.loads((folder / "independent.json").read_bytes())["seed"]
        scene = _validate_manifest(folder, seed, config)
        fields = scene["fields"]
        planet = fields["planet_settings"]
        biome = library[config.planet(planet).u32(0x2e8)][0]
        params = config.parameters(fields)
        if any(scene["parameters"][k] != params[k] for k in ("region_id", "region_name", "map_type")):
            raise ValueError(f"Incorrect static region in {folder}")
        generated[biome].append(dict(folder=str(folder), planet=planet, race=fields["race"],
                                     map_type=params["map_type"], region=params["region_name"],
                                     experimental=scene.get("experimental_structured", False),
                                     limitations=scene.get("structured_limitations", []),
                                     levels=scene["levels"], missing_models=scene.get("missing_model_instances"),
                                     missing_trees=scene.get("missing_species_instances")))
    names = {name for name, _ in library.values()}
    accessible = {name for name in modes if modes[name] & {0, 1, 3}}
    return dict(planets=len(config.planets), biomes=len(names), positive_weight=len(modes),
                ordinary_colony_hive=len(accessible), structured_only=sorted(modes.keys()-accessible),
                unused=sorted(names-modes.keys()), mode_types={k: sorted(v) for k, v in sorted(modes.items())},
                scatter_checks=len(checked), structured_scatter_checks=sum(k[2] == 2 for k in checked),
                errors=errors, generated=generated, untested=sorted(modes.keys()-generated.keys()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("folders", nargs="*", type=Path, help="Independent outputs to verify after generation")
    args = parser.parse_args()
    result = coverage(args.config, args.folders)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(f'{result["planets"]} planets, {result["positive_weight"]} positive-weight biomes, '
          f'{result["scatter_checks"]} scatter selections, {len(result["errors"])} errors')
    if args.folders:
        print("Biomes without a supplied output:", result["untested"])
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
