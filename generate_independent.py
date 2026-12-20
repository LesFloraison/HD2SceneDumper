"""Generate an offline mission scene from static resources and optionally import it with the existing UE commandlet."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from generate_layout import _json, attempts
from generation_config import COMPONENT_MISSIONS, GenerationConfig, LAYOUT_MISSIONS
from generation_entities import _models, cull_units, level_units, prefab_scene, scene_layers
from generation_markers import MARKER_QUOTA_LEVELS, marker_units
from generation_material_patch import merge_materials
from generation_material_weights import material_weights, route_distance
from generation_mission_rules import MISSION_DELTAS_SHA256
from generation_scatter import CELL, generate
from generation_scatter_tables import rules_for
from generation_seed import decode_seed, load_seed
from generation_sky import sky_scene
from generation_terrain import structured_attempts, synthesize, write_rasters
from generation_visibility import annotate_visibility
from generation_vista import vista_water_height
from operation_source import read_requests, request_options
from prepare_generation import verify_inputs
from generation_projectors import projectors


def _write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, default=_json, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def sky_inputs(config, fields, context):
    """Convert the optional campaign clock and territory into planetary inputs."""
    if context is None:
        return {}
    if isinstance(context, dict) and "frame_seconds" in context:
        from generation_clock import clock_times
        keys = {"war_time_at_start", "frame_seconds", "syncs",
                "first_sky_frame", "synchronized_from_frame"}
        if (set(context)-keys-{"territory_index", "active_sky_slots"} or
                not (keys-{"synchronized_from_frame"}) <= context.keys()):
            raise ValueError("Invalid frame clock fields")
        times = clock_times(**{k: v for k, v in context.items() if k in keys})
    else:
        keys = {"war_time_at_start", "mission_start_elapsed_ms", "view_elapsed_ms", "territory_index"}
        if (not isinstance(context, dict) or set(context) - {"active_sky_slots"} != keys or
                any(type(context[k]) is not int or not 0 <= context[k] <= 0xffffffff for k in keys)):
            raise ValueError("Expected uint32 territory, session war time and two elapsed millisecond values")
        if context["view_elapsed_ms"] < context["mission_start_elapsed_ms"]:
            raise ValueError("View precedes the requested mission")
        origin = context["war_time_at_start"]
        times = dict(war_seconds=origin+context["view_elapsed_ms"]/1000,
                     sky_start_seconds=origin+context["mission_start_elapsed_ms"]/1000)
    slots = context.get("active_sky_slots", [])
    if (not isinstance(slots, list) or any(type(n) is not int or n not in range(4) for n in slots)
            or len(set(slots)) != len(slots)):
        raise ValueError("Expected unique background player slots in the range 0 to 3")
    index = context.get("territory_index")
    if type(index) is not int or not 0 <= index <= 0xffffffff:
        raise ValueError("Expected a uint32 territory index")
    if int(config.territory(fields["planet_settings"], index).u32(0x78) != 0) != fields["flag_c5"]:
        raise ValueError("Territory disagrees with F3FB region flag")
    return dict(territory_index=index, **times)


def _water(config, fields, row, settings):
    region = config.region(fields)
    vista = vista_water_height(config, fields, settings)
    return dict(version=1, status="ok", source="selected_region_settings",
                region_index=row["parameters"]["region_id"], water_level_m=region.f32(0x44),
                water_cutoff_ridge_level_m=region.f32(0x34),
                vista_water_level_m=vista)


def _species(records, species, missing=()):
    ids, counts = np.unique(records["id"], return_counts=True)
    totals = dict(zip(ids.tolist(), counts.tolist(), strict=True))
    result = []
    for key, active in species:
        count = totals.pop(key, 0)
        if count and not active:
            raise ValueError("Species disabled by scatter filter")
        # One pass over a fixed 16x16 candidate set with a single species
        # selected per candidate. There is no truncation in this generator.
        row = dict(id=f"0x{key:016x}", cell_m=CELL, count=count, saturated_cells=0,
                   status="ok" if active else "filtered")
        if key in missing:
            row.update(status="missing", cell_size_assumed=True)
        result.append(row)
    if totals:
        raise ValueError("Unknown procedural species")
    return result


def _metadata(config, fields, row, terrain, procedural, static, density_tier, rules):
    p = row["parameters"]
    active_filter = fields["race"]
    species = _species(procedural, rules.species, getattr(rules, "missing", ()))
    upright = {key for rows in getattr(rules, "presets", ())
               for key, _, _, _, _, rotation in rows if rotation == 1}
    for item in species:
        if int(item["id"], 16) in upright:
            item["rotation_mode"] = 1
    active = sum(r["status"] != "filtered" for r in species)
    missing = [r for r in species if r["status"] == "missing"]
    return dict(width=4096, height=4096, material_width=4096, material_height=4096,
                zone_width=4096, zone_height=4096, extent_m=p["world"], height_scale_m=1000,
                height_offset_m=-500, row_zero="+Y", biome=rules.biome,
                radius_squared=(p["fraction"]*p["world"]*.5)**2,
                filter=active_filter, density_tier=density_tier, zone_palette=sorted(set(terrain.labels)),
                projectors=projectors(config, fields), scatter_count=len(procedural)+len(static),
                resource_overrides={kind: {f"0x{k:016x}": f"0x{v:016x}" for k, v in ids.items()}
                                    for kind, ids in config.resource_overrides(fields).items()
                                    if kind in ("material", "texture")},
                scatter_complete=not missing, procedural_count=len(procedural), static_tree_count=len(static),
                static_trees_complete=True, levels_complete=True, species_count=len(species),
                active_species=active, species_exported=active-len(missing), missing_species=len(missing),
                missing_species_instances=sum(r["count"] for r in missing), invalid_instances=0,
                scatter_source="independent_pcg_and_authored_prefabs", cell_cap=CELL*CELL,
                static_cell_occupancy_included=False, species=species)


def material_field(config, settings, row, terrain, tools):
    distance = route_distance(row)
    weights = material_weights(config, settings, terrain.grid, terrain.labels, terrain.local_heights,
                               distance, tools / "generation_material_weights_gpu.exe")
    return merge_materials(weights, terrain.patches, tools / "generation_height_patch_gpu.exe")


def master_projector(config, settings, unit_id):
    generation, = config.records("generation_settings")
    key = generation.u64(0x58)
    nodes, meshes = _models({key}, settings)[key]
    return dict(id=unit_id, hash=f"0x{key:016x}", unit_id="0x0000000000000000",
                meshes=meshes, nodes=nodes, terrains=0, level=0, pose=np.eye(4).ravel().tolist())


def snapshot(config, fields, row, terrain, material, settings, output, *, density_tier=2,
             sky_args=None, active_sky_slots=(), forge_credits_chance=30):
    """Write the UE importer's interchange files, without simulating a live registry."""
    params = row["parameters"]
    palette = sorted(set(terrain.labels))
    rules = rules_for(config, fields, palette, settings)
    procedural = generate(terrain.height, material, terrain.zone,
                          radius_m=params["fraction"]*params["world"]*.5, density_tier=density_tier,
                          active_filter=fields["race"], zone_palette=palette, species_rules=rules)
    levels = terrain.levels["levels"]
    directory = config.directory.parent / "levels"
    payloads, extra = scene_layers(config, fields, row, levels, settings, directory)
    direct = list(level_units(levels, settings, directory, terrain.placement,
                              fields=fields, locations=row["locations"], config=config,
                              payloads=payloads, extra_layers=extra))
    tree_stats = {}
    nested, static, draws = prefab_scene(levels, settings, row["seed"], directory, terrain.placement,
                                         fields=fields, locations=row["locations"], first_id=len(direct)+1,
                                         config=config, payloads=payloads, extra_layers=extra, tree_stats=tree_stats)
    del payloads
    direct, nested = cull_units(config, fields, row, levels, settings, direct, nested)
    units = direct + nested
    if row.get("experimental_structured"):
        from generation_city_models import city_models
        street, models = city_models(config, fields, row, terrain.routes, terrain.city.heights,
                                     terrain.city.quarter, settings,
                                     first_id=max((u["id"] for u in units), default=0)+1)
        units.extend(street)
    entities = config.directory.parent/"visibility"/"generated_entities.dl_bin"
    missing_models = [unit["hash"] for unit in units if unit.get("missing_model")]
    available = [unit for unit in units if not unit.get("missing_model")]
    markers = marker_units(settings, available, height=terrain.height, fields=fields, seed=row["seed"],
                           first_id=max((u["id"] for u in units), default=0)+1,
                           entities=entities, generation_settings=config.records("generation_settings")[0],
                           sample_kinds=tuple(v.u32(0) for v in config.planet(fields["planet_settings"]).array(0x328, 4)),
                           levels=levels, level_dir=directory,
                           forge_credits_chance=forge_credits_chance)
    units.extend(markers)
    first_id = 1 + max((u["id"] for u in units), default=0)
    environment, sky = sky_scene(config, fields, settings, row["seed"], first_id, **(sky_args or {}))
    for unit in sky:
        if "sky_slot" in unit:
            unit["sky_active"] = unit["sky_slot"] in active_sky_slots
    units.extend(sky)
    units.append(master_projector(config, settings, first_id+len(sky)))
    annotate_visibility(config, environment["weather"], units, entities)
    _write(output / "sky.json", environment)
    scene = dict(version=1, build="25480438", test_only=False, source="independent_generation",
                 world_count=len(units), terrain=True, units=units, unplaced=[], skipped={})
    meta = _metadata(config, fields, row, terrain, procedural, static, density_tier, rules)
    meta.update(tree_stats)
    if row.get("experimental_structured"):
        meta.update(experimental_structured=True, city_models=models,
                    structured_limitations=row["structured_limitations"] + models.get("limitations", []),
                    levels_complete=row["walls"]["complete"])
    if missing_models:
        scene["skipped"]["missing_models"] = len(missing_models)
        meta["levels_complete"] = False
        meta["missing_model_instances"] = len(missing_models)
        meta["missing_models"] = sorted(set(missing_models))
    # These are separate planet entities. The environment can have zero
    # coverage while rock or bark shaders still use the asset grading LUT.
    planet = config.planet(fields["planet_settings"])
    for field, offset in (("asset_grading_entity", 0xb0), ("weathering_entity", 0x360)):
        key = planet.u64(offset)
        if key not in (0, 0xffffffffffffffff):
            meta[field] = f"0x{key:016x}"
    _write(output / "terrain.json", meta)
    _write(output / "stamps.json", dict(terrain.levels, captured=len(levels), skipped=0))
    _write(output / "water.json", _water(config, fields, row, settings))
    with (output / "scatter.bin").open("xb") as stream:
        procedural.tofile(stream)
        static.tofile(stream)
    _write(output / "scene.json", scene)
    return dict(direct_units=len(direct), prefab_units=len(nested), prefab_draws=draws,
                additional_exploration_layers=len(extra),
                missing_model_instances=len(missing_models), missing_models=sorted(set(missing_models)),
                scatter_complete=meta["scatter_complete"], missing_species=meta["missing_species"],
                missing_species_instances=meta["missing_species_instances"],
                marker_units=len(markers), sky_units=len(sky), projector_units=1,
                procedural=len(procedural), static_trees=len(static), **tree_stats,
                **({k: meta[k] for k in ("city_models", "structured_limitations")}
                   if row.get("experimental_structured") else {}))


def run(seed, config_dir, settings, tools, output, *, intermediates=False, density_tier=2, context=None,
        forge_credits_chance=30, operation=None, experimental_structured=False):
    fields = decode_seed(seed)
    inventory = verify_inputs(config_dir)
    config = GenerationConfig(config_dir / "data")
    params = config.parameters(fields)
    sky_args = sky_inputs(config, fields, context)
    if output.exists():
        raise FileExistsError(output)
    structured = experimental_structured and params.get("map_type") == 2
    if (fields["race"] not in (2, 3, 4) or fields["mission_kind"] not in LAYOUT_MISSIONS
            or (params.get("map_type") not in (0, 1, 3) and not structured)
            or (structured and fields["mission_kind"] not in (1, 2, 3, 6))):
        raise ValueError(f"Unsupported pipeline for {params['region_name']}, "
                         f"map type {params.get('map_type')}, mission kind {fields['mission_kind']}")
    if config.planet(fields["planet_settings"]).u32(8) != fields["planet_name_id"]:
        raise ValueError("F3FB disagrees with static planet name")
    if type(density_tier) is not int or not 0 <= density_tier <= 3:
        raise ValueError("Expected density tier 0 to 3")
    if type(forge_credits_chance) is not int or not 0 <= forge_credits_chance <= 100:
        raise ValueError("Expected a Forge Credits chance from 0 to 100")
    output.mkdir(parents=True)
    print("Generating layout from the operation input", flush=True)
    city = None
    if structured:
        rows, city = structured_attempts(config, fields, tools)
    else:
        rows = list(attempts(config, fields, include_levels=True, all_sites=intermediates))
    row = rows[-1]
    if intermediates:
        _write(output / "layout.json", dict(build=25480438, fields=fields, attempts=rows,
                                            stage=row.get("stage", "convoy_layout"), effective_seed=row["seed"]))
    print(f"Generating height and zone maps after {len(rows)} layout attempts", flush=True)
    terrain = synthesize(config, fields, row, settings, tools, city=city)
    hashes = write_rasters(terrain, output, intermediates=intermediates)
    print("Rendering road and material layers", flush=True)
    material = material_field(config, settings, row, terrain, tools)
    with (output / "material.u32").open("xb") as stream:
        material.tofile(stream)
    hashes["material.u32"] = hashlib.sha256(material).hexdigest()
    print("Placing authored units and generating scatter", flush=True)
    counts = snapshot(config, fields, row, terrain, material, settings, output,
                      density_tier=density_tier, sky_args=sky_args,
                      active_sky_slots=(context or {}).get("active_sky_slots", ()),
                      forge_credits_chance=forge_credits_chance)
    for name in ("scene.json", "stamps.json", "terrain.json", "sky.json", "water.json", "scatter.bin"):
        with (output/name).open("rb") as fp:
            hashes[name] = hashlib.file_digest(fp, "sha256").hexdigest()
    report = dict(build=25480438, source="independent_generation", seed=seed, fields=fields,
                  static_inputs=inventory, parameters=row["parameters"],
                  mission_rules_sha256=config.mission_rules.sha256 if config.mission_rules else None,
                  context=context, forge_credits_chance=forge_credits_chance,
                  attempts=[r["seed"] for r in rows], effective_seed=row["seed"], density_tier=density_tier,
                  sha256=hashes, terrain_patches=len(terrain.patches), levels=terrain.levels["level_count"],
                  **counts)
    if terrain.vista and len(terrain.vista) > 3:
        report.update(vista_triangles=len(terrain.vista[3]), vista_projection="opaque_glb_approximation")
    if operation is not None:
        report["operation"] = operation
    if structured:
        report.update(experimental_structured=True,
                      road_stamps=len(row["road_stamps"]), city_lots=len(row["city_lots"]),
                      wall_stamps=len(row["wall_stamps"]), natural_stamps=len(row["terrain_stamps"]),
                      full_fidelity_verified=False)
    if fields["difficulty"] > MARKER_QUOTA_LEVELS:
        report["experimental_difficulty"] = True
        report["sample_and_prop_quota_difficulty"] = MARKER_QUOTA_LEVELS
    if fields["mission_kind"] in COMPONENT_MISSIONS:
        # GenerationConfig.parameters has already pinned the exact input bytes.
        report["mission_deltas_sha256"] = MISSION_DELTAS_SHA256
    _write(output / "independent.json", report)
    return report


def scene_inputs(args):
    context = json.loads(args.context.read_bytes()) if args.context else None
    if args.seed is not None:
        if any(v is not None for v in (args.war, args.effects, args.mission_ms, args.view_ms, args.active_slots)):
            raise ValueError("War and request options require --requests")
        return load_seed(args.seed, config=GenerationConfig(args.config/"data")), context, None
    inputs, origin = read_requests(*args.requests, args)
    if args.context is not None:
        if "context" in inputs:
            raise ValueError("Supply either --context or the elapsed time options")
        if (not isinstance(context, dict) or context.get("territory_index") != inputs["territory_index"]
                or context.get("war_time_at_start") != origin):
            raise ValueError("Clock context disagrees with the request territory or war time")
    else:
        context = inputs.get("context")
    # Allowlist only derived public mission parameters. Never copy request bodies.
    operation = {k: inputs[k] for k in ("recipe", "effects_source", "planet_index", "territory_index")}
    return inputs["seed"], context, operation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--seed", help="Operation recipe JSON, F3FB string or fields JSON")
    source.add_argument("--requests", nargs=2, type=Path, metavar=("CREATE", "START"),
                        help="Operation_Create and Operation_Mission_Start JSON bodies")
    request_options(parser.add_argument_group("Options for --requests"))
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--context", type=Path, help="Optional territory and clock input JSON for the sky")
    parser.add_argument("--tools", type=Path, default=Path("build"))
    parser.add_argument("--output", type=Path, required=True, help="A new directory for this scene")
    parser.add_argument("--intermediates", action="store_true", help="Retain layout and intermediate R32 maps")
    parser.add_argument("--experimental-structured", action="store_true",
                        help="Allow unverified type 2 cities and factories with reported omissions")
    parser.add_argument("--density-tier", type=int, choices=range(4), default=2)
    parser.add_argument("--forge-credits-chance", type=int, default=30, metavar="PERCENT",
                        help="HellForge cache credit setting from 0 to 100 (local default 30)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ue", action="store_true", help="Import and verify a uniquely named UE level")
    mode.add_argument("--prepare-only", action="store_true", help="Build the UE import job without running UE")
    args = parser.parse_args()
    settings = json.loads(Path(__file__).with_name("settings.json").read_text(encoding="utf-8-sig"))
    output = args.output.resolve()
    if output.exists():
        parser.error("Choose a new output directory")
    try:
        seed, context, operation = scene_inputs(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    report = run(seed, args.config, settings, args.tools, output,
                 intermediates=args.intermediates, density_tier=args.density_tier,
                 forge_credits_chance=args.forge_credits_chance,
                 context=context, operation=operation, experimental_structured=args.experimental_structured)
    print(json.dumps(report, indent=2))
    if args.ue or args.prepare_only:
        from export_scene import run as export
        imported = export(output, prepare_only=args.prepare_only, independent_config=args.config)
        print(imported["status"], imported["level"])
        if args.ue and not imported.get("verified"):
            raise RuntimeError("UE import was not verified")


if __name__ == "__main__":
    main()
