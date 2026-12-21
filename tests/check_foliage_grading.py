"""Audit build 25480438 vegetation grading without running the game or UE.

By default the audit reads cached models. Pass --all-scatter to also extract
uncached species. Scatter registrations are candidates, not visible instances.
Each distinct grading entity is extracted once. Only representative materials
are converted to job records, in a temporary directory.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys
import tempfile
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from asset_grading import bind_grade, mesh_grades
from assets import _cache_version, glb_header, resolve_assets
from environment_settings import _BINDINGS
from generation_config import GenerationConfig
from generation_height import _extract
from generation_scatter_tables import catalogue
from glb import Model
from planet_materials import PlanetMaterials, _id, _material_header, _replacement_models
from speedtree_materials import material_family
from weathering_environment import decode_static_component
from weathering_resources import _chain, _data


class Slot(NamedTuple):
    kind: str
    path: Path
    index: int
    extra: dict


def _palettes(planets, settings):
    ids = Counter(p.u64(0xb0) for p in planets.values())
    if len(planets) != 438 or len(ids) != 30:
        raise ValueError("Expected 438 planets and 30 grading entities for build 25480438")
    palettes = {}
    disabled = 0
    for key, raw in sorted(_extract(set(ids), "entity", settings).items()):
        name = f"0x{key:016x}"
        row = decode_static_component(name, _BINDINGS["asset_color_grading"], raw)
        env = dict(source="planet_settings", asset_grading_entity=name,
                   components={"asset_color_grading": [row]})
        matrices = mesh_grades(dict(build=25480438, environment=env))
        captured = dict(source="main_world_shading_environment", components=env["components"])
        if matrices != mesh_grades(dict(build=25480438, environment=captured)):
            raise ValueError(f"F9 and independent grading disagree for {name}")
        enabled = row["values"]["asset_grade_enabled"]
        off = dict(row, values=dict(row["values"], asset_grade_enabled=False))
        if mesh_grades(dict(build=25480438, environment=dict(env, components={"asset_color_grading": [off]}))):
            raise ValueError(f"Disabled grading still produced matrices for {name}")
        if enabled is False:
            disabled += ids[key]
        # Group 0 bypasses grading. In this build grass3 (17) lacks hue.
        expected = set(range(1, 26)) - {17} if enabled else set()
        if set(matrices) != expected or any(
                len(m) != 4 or any(len(r) != 3 or not all(map(math.isfinite, r)) for r in m)
                for m in matrices.values()):
            raise ValueError(f"Invalid grading matrices for {name}")
        palettes[key] = matrices
    if not any(palettes.values()):
        raise ValueError("No enabled grading entity available for the material checks")
    return palettes, disabled


def _cached_models(cache):
    slots, trees, counts = {}, {}, Counter()
    for kind in ("speedtree", "unit"):
        for path in sorted(cache.glob(f"*.{kind}.glb")):
            doc = glb_header(path)
            if not doc:
                raise ValueError(f"Invalid cached GLB {path.name}")
            # The GLB also lists billboard materials with no triangle primitives.
            indices = {p["material"] for mesh in doc["meshes"] for p in mesh["primitives"]
                       if p.get("mode", 4) == 4 and "POSITION" in p["attributes"] and "material" in p}
            keys = set()
            for index in sorted(indices):
                material = doc["materials"][index]
                extra = material.get("extras", {})
                # Identify candidates independently of the dispatch table under test.
                if kind == "unit" and not (material.get("doubleSided") and material.get("alphaMode") == "MASK"
                                           and "ss_intensity_mult" in extra and "grading_group_id" in extra):
                    continue
                if "snow_index" in extra and "tex0" not in extra:
                    counts["snow_slots"] += 1
                    continue
                key = _id(material)
                if not key or not all(type(extra.get(f"tex{i}")) is int for i in range(3)):
                    raise ValueError(f"Unexpected {kind} material layout in {path.name} slot {index}")
                slots.setdefault(key, Slot(kind, path, index, extra))
                keys.add(key)
                counts[kind + "_slots"] += 1
            if kind == "speedtree":
                trees[int(path.name.split(".")[0], 16)] = keys
            if keys:
                counts[kind + "_models_with_candidates"] += 1
    return slots, trees, counts


def _redirects(planets, slots):
    # Check both base and city tables, including trees authored in levels that
    # never occur in the procedural scatter registrations.
    data = _data()
    chains, biomes = set(), Counter()
    for key, planet in planets.items():
        biome, name_id, chain = data["planets"][str(key)]
        if name_id != planet.u32(8):
            raise ValueError(f"Wrong planet in redirect catalogue for {key}")
        chains.add(tuple(map(tuple, chain)))
        biomes[biome] += 1
    redirects = {}
    for chain in sorted(chains):
        for city in (False, True):
            for (kind, source), target in _chain(data, chain, city).items():
                if kind == "material" and source in slots:
                    redirects[target] = source
    return redirects, biomes


def _add_targets(slots, redirects, cache, folder, game, fd):
    paths = {}
    for target in redirects:
        path = cache / "planet-v1" / (target + ".material.glb")
        if _material_header(path, target):
            paths[target] = path
    # Never populate or replace files in the user's GLB cache.
    missing = redirects.keys() - paths.keys()
    paths.update(_replacement_models(game, fd, folder, missing))
    if absent := redirects.keys() - paths.keys():
        raise ValueError(f"Missing replacement materials {sorted(absent)}")
    for target, path in paths.items():
        extra = glb_header(path)["materials"][0]["extras"]
        slots[target] = Slot(slots[redirects[target]].kind, path, 0, extra)
    return len(missing)


def _audit(slots, redirects, palettes, folder):
    families, examples, missing = Counter(), {}, []
    cases = Counter(graded=0, disabled=0, zero_group=0, unavailable_group=0)
    tinted = set()
    for key, slot in sorted(slots.items()):
        family = material_family(key)
        if not family or (family == "unit") != (slot.kind == "unit"):
            missing.append(key)
            continue
        families[family] += 1
        mat = glb_header(slot.path)["materials"][slot.index]
        pbr = mat["pbrMetallicRoughness"]
        samplers = [pbr["baseColorTexture"], mat["normalTexture"], pbr["metallicRoughnessTexture"]]
        if (any(slot.extra[f"tex{i}"] != ref["index"] for i, ref in enumerate(samplers))
                or mat["occlusionTexture"]["index"] != slot.extra["tex2"]):
            raise ValueError(f"Unexpected Filediver sampler mapping for {key}")
        if any(slot.extra.get(k, [1, 1, 1]) != [1, 1, 1] for k in ("top_color_tint", "bottom_color_tint")):
            tinted.add(key)
        secondary = "grading_group_id_trunk" if family in ("bush", "scatter_dual") else None
        groups = [slot.extra["grading_group_id"][0]]
        if secondary:
            groups.append(slot.extra[secondary][0])
        for entity, grades in palettes.items():
            binding = {}
            bind_grade(binding, grades, slot.extra, secondary)
            if not grades or not any(groups) or 17 in groups:
                cases["disabled" if not grades else "unavailable_group" if 17 in groups else "zero_group"] += 1
                if binding:
                    raise ValueError(f"Unexpected grade on bypassed material {key}")
            elif (binding.get("asset_grade_groups") != groups or
                  binding.get("color_grade") != [grades.get(i, []) for i in groups]):
                raise ValueError(f"Missing or wrong grade for {key}, groups {groups}, entity {entity:016x}")
            else:
                cases["graded"] += 1
        # Exercise the actual GLB conversion once per family and dispatch path.
        # Prefer a leaf over a trunk when both kinds share a program.
        category = (family, key in redirects, any(groups), key if key in tinted else None)
        if category not in examples or groups[0] == 11:
            examples[category] = key, groups, secondary
    grades = next(g for g in palettes.values() if g)
    for (family, redirected, _, tint), (key, groups, secondary) in examples.items():
        src = redirects[key] if redirected else key
        slot = slots[src]
        model = Model(slot.path)
        if redirected:
            planet = PlanetMaterials({src: key}, {}, {key: Model(slots[key].path)}, {})
            result = planet.material(model, slot.index, folder, {}, slot.kind, grades=grades)
            if result.get("material_override") != dict(source=src, target=key):
                raise ValueError(f"Lost planet override for {key}")
        else:
            result = model.material(slot.index, folder, grades=grades)
        expected = {}
        bind_grade(expected, grades, slots[key].extra, secondary)
        if (result.get("source") != slot.kind + "_srasm" or result.get("srasm_family") != family
                or bool(result.get("foliage_height_tint")) != bool(tint)
                or any(result.get(k) != expected.get(k) for k in ("color_grade", "asset_grade_groups"))):
            raise ValueError(f"Wrong GLB job binding for {key}, family {family}, groups {groups}")
    return dict(families=families, material_entity_pairs=cases, converted_samples=len(examples),
                height_tint_materials=len(tinted), missing_dispatch=missing)


def check(all_scatter=False):
    settings = json.loads((ROOT / "settings.json").read_bytes())
    game, fd = (Path(settings[k]).resolve() for k in ("game", "filediver"))
    cache = ROOT / ".cache/models" / _cache_version(game, fd)
    config = ROOT / "build/independent-config"
    planets = GenerationConfig(config / "data").planets
    rules = catalogue(json.loads((config / "all_biomes_scatter_rules.json").read_bytes()))
    palettes, disabled = _palettes(planets, settings)
    slots, trees, counts = _cached_models(cache)
    species = {name: {row[0] for preset in zones.values() for row in preset} for name, zones in rules.values()}
    registrations = set.union(*species.values())
    cached = set(trees)
    uncached = registrations - cached
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        if all_scatter and uncached:
            resolve_assets(set(), {f"0x{k:016x}" for k in uncached}, game, fd, folder)
            added, models, more = _cached_models(folder / cache.name)
            slots.update(added)
            trees.update(models)
            counts.update(more)
        if not trees or not slots:
            raise ValueError("No cached SpeedTree models. Export a vegetation scene or use --all-scatter.")
        redirects, biomes = _redirects(planets, slots)
        extracted = _add_targets(slots, redirects, cache, folder, game, fd)
        audit = _audit(slots, redirects, palettes, folder)
    coverage = {}
    for name, ids in species.items():
        checked = ids & trees.keys()
        coverage[name] = dict(registered=len(ids), cached=len(ids & cached), checked=len(checked),
                              unique_materials=len(set().union(*(trees[k] for k in checked))))
    # These two registrations are absent from the game archives. The production
    # scatter reader checks the same exceptions in generation_scatter_tables.
    absent = registrations - trees.keys() if all_scatter else set()
    unknown = absent - {0xa61ceaa04f134e7b, 0x9c8285c985ab6652}
    return dict(build=25480438, all_scatter=all_scatter, planets=len(planets), planet_biomes=biomes,
                grading_entities=len(palettes), disabled_planets=disabled,
                complete_matrices=sum(map(len, palettes.values())), scatter_biomes=coverage,
                registered_species=len(registrations), uncached_species=len(uncached),
                checked_species=len(registrations & trees.keys()), cached_speedtrees=len(cached),
                missing_species=[f"0x{k:016x}" for k in sorted(absent)],
                unexpected_missing_species=[f"0x{k:016x}" for k in sorted(unknown)],
                model_counts=counts, replacement_targets=len(redirects),
                extracted_targets=extracted, unique_materials=len(slots), **audit, rendering_checked=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-scatter", action="store_true", help="Also check uncached registered SpeedTrees")
    args = parser.parse_args()
    if args.all_scatter:
        work = ROOT / "build/foliage-research"
        work.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(work)
    report = check(args.all_scatter)
    print(json.dumps(report, indent=2))
    sys.exit(int(bool(report["missing_dispatch"] or report["unexpected_missing_species"])))
