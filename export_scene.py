"""Convert a published HellForge snapshot into a UE 5.6 map and verify it."""

import argparse
from collections import Counter, defaultdict
import contextlib
import datetime
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import numpy as np
from PIL import Image

from assets import resolve_assets
from camera_projection import resolve_projection
from colony_materials import prepare_colony
from glb import Model, convert_model, normalize
from ground_blend import plan_arrays, prepare_blend
from helpers import classify
from environment_settings import resolve_lighting
from scene_lighting import configure_lighting
from mod.read_nodes import read_nodes
from terrain_shading import apply_shading

ROOT = Path(__file__).resolve().parent
DEFAULTS = {
    "game": r"D:\CDXrepo\HellForge\game",
    "filediver": r"D:\CDXrepo\HF_analysis\tools\filediver-v0.7.74\filediver-cli\filediver.exe",
    "engine": r"D:\Epic\UE_5.6",
}
SCATTER = np.dtype([("hash", "<u8"), ("instance", "<f4", (12,))])


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def positions(poses):
    # Stingray stores basis vectors as rows. Reflect the Y axis in *both* the
    # local and world bases, converting translation only from metres to cm.
    out = np.array(poses, dtype="<f4").reshape(-1, 4, 4)
    if not np.isfinite(out).all() or not np.allclose(out[:, :, 3], [0, 0, 0, 1], atol=1e-4):
        raise ValueError("Invalid world matrix")
    out[:, 1, :] *= -1
    out[:, :, 1] *= -1
    out[:, 3, :3] *= 100
    return out


def foliage(records):
    v = records["instance"]
    up = normalize(v[:, 4:7])
    forward = normalize(np.cross(up, v[:, 8:11]))
    right = np.cross(forward, up)
    if np.any(v[:, 3] <= 0) or np.any(np.linalg.norm(right, axis=1) < 0.99):
        raise ValueError("Degenerate SpeedTree basis")
    m = np.zeros((len(v), 4, 4), dtype="<f4")
    m[:, :3, :3] = np.stack((right, forward, up), axis=1) * v[:, 3, None, None]
    m[:, 3, :3] = v[:, :3]
    m[:, 3, 3] = 1
    return positions(m)


def camera(pose):
    if not pose or np.allclose(np.asarray(pose).reshape(4, 4), np.eye(4)):
        return None
    p = np.asarray(pose).reshape(4, 4)
    forward = p[1, :3] * [1, -1, 1]
    if not np.isfinite(p).all() or np.linalg.norm(forward) < 1e-6:
        return None
    x, y, z = forward
    return [*(p[3, :3] * [100, -100, 100]), math.degrees(math.atan2(z, math.hypot(x, y))),
            math.degrees(math.atan2(y, x)), math.degrees(math.atan2(-p[0, 2], p[2, 2]))]


def decal_frame(pose, diagnostics=None):
    """UE decal UV increases with local Z,Y. The source uses local X,-Z."""
    frame = positions([pose])[0].astype(float)
    frame[:3] = frame[[1, 2, 0]] * np.array([[-1], [-1], [1]])
    axes = normalize(frame[:3, :3])
    if np.linalg.det(axes) <= 0:
        return None
    if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-5):
        # UE's FTransform cannot encode shear. Keep each axis length and
        # choose the closest proper rotation, only for sub-mm deviations
        # across the entire 50 cm half-extent projection box.
        if not np.allclose(axes @ axes.T, np.eye(3), atol=1e-3):
            return None
        basis = frame[:3, :3]
        u, _, vt = np.linalg.svd(axes)
        corrected = (u @ vt) * np.linalg.norm(basis, axis=1, keepdims=True)
        corners = (np.indices((2, 2, 2)).reshape(3, -1).T * 2 - 1) * 500.
        error = float(np.linalg.norm(corners @ (corrected - basis), axis=1).max())
        if error > 1.:
            return None
        basis[:] = corrected
        if diagnostics is not None:
            diagnostics["max_corner_error_mm"] = error
    return frame.ravel().tolist()


def project_decals(cfg, folder, decals, job, report):
    from decal_materials import prepare_decals
    materials = prepare_decals(cfg, folder, decals)
    projected = []
    adjusted, rejected = {}, []
    for row in decals["bindings"]:
        mat = materials.get(row["material"])
        if mat is None:
            continue
        diagnostics = {}
        pose = decal_frame(row["pose"], diagnostics)
        if pose is not None:
            projected.append(dict(label="Decal_" + str(row["id"]), pose=pose,
                                  hash=row["material"], material=mat))
            if diagnostics:
                adjusted[str(row["id"])] = diagnostics["max_corner_error_mm"]
        else:
            rejected.append(row["id"])
    if projected:
        job["decals"] = projected
    report["decals"].update(projected_in_ue=len(projected),
                            projection_corner_errors_mm=adjusted, rejected_poses=rejected,
                            missing_or_empty_materials=sorted(set(decals["material_counts"]) - materials.keys()),
                            projections_by_material=dict(Counter(row["hash"] for row in projected)),
                            runtime_material_verified=False)


def unpack_material(words):
    ids = tuple(((words >> shift) & 31).astype("u1") for shift in (26, 21, 16))
    b = (words >> 8).astype("u1")
    c = words.astype("u1")
    a = np.maximum(255 - b.astype("i2") - c, 0).astype("u1")
    return ids, (a, b, c)


def weight_maps(words, folder):
    ids, weights = unpack_material(words)
    active = sorted(set(int(i) for idx, w in zip(ids, weights) for i in np.unique(idx[w > 0])))
    layers = []
    for start in range(0, len(active), 4):
        rgba = np.zeros((*words.shape, 4), dtype="u1")
        path = folder / f"blend_{start:02}.png"
        for channel, slot in enumerate(active[start:start+4]):
            # Multiple candidates can refer to the same slot.
            for idx, w in zip(ids, weights):
                rgba[:, :, channel] += np.where(idx == slot, w, 0)
            layers.append(dict(slot=slot, weight=str(path), channel=channel))
        Image.fromarray(rgba).save(path, compress_level=2)
    return layers


def validate_grid(path, w, h, stride):
    if not (2 <= w <= 8192 and 2 <= h <= 8192) or path.stat().st_size != w*h*stride:
        raise ValueError(f"Unexpected grid size: {path.name}")


def ground(scene, source, folder, cfg, report, *, resources=None):
    data = read(source / "terrain.json")
    if resources and "resource_overrides" not in data and (resources.materials or resources.textures):
        # The F9 snapshot only stores projector names. Apply the same planet
        # redirects as independent generation before resolving surface masks.
        data["resource_overrides"] = dict(material=resources.materials, texture=resources.textures)
    w, h = data["width"], data["height"]
    mw, mh = data["material_width"], data["material_height"]
    validate_grid(source / "height.u16", w, h, 2)
    validate_grid(source / "material.u32", mw, mh, 4)
    validate_grid(source / "zone.u32", data["zone_width"], data["zone_height"], 4)
    words = np.memmap(source / "material.u32", "<u4", mode="r", shape=(mh, mw))
    invalid = ((words >> 8) & 255) + (words & 255) > 255
    report["invalid_material_weights"] = int(invalid.sum())
    layers = weight_maps(words, folder)
    data["active_slots"] = [layer["slot"] for layer in layers]
    try:
        if (source / "terrain_materials.json").is_file():
            materials = {int(k): v for k, v in read(source / "terrain_materials.json").items()}
        else:
            from terrain_materials import resolve_terrain
            materials = resolve_terrain(scene, data, cfg["game"], cfg["filediver"], ROOT/".cache"/"terrain",
                                        source=source, scatter_rules=cfg.get("scatter_rules"))
    except Exception as exc:
        logging.exception("Terrain texture resolution failed")
        report["terrain_resolution_error"] = str(exc)
        materials = {}
    report["terrain_materials"] = {str(k): v for k, v in materials.items()}
    report["unresolved_layers"] = []
    report["unverified_layers"] = []
    for layer in layers:
        item = materials.get(layer["slot"], {})
        if not item or not Path(item["albedo"]).is_file():
            report["unresolved_layers"].append(layer["slot"])
            continue
        layer["tiling"] = float(item["tiling"])
        for key in ("albedo", "nar"):
            if not item.get(key) or not Path(item[key]).is_file():
                continue
            image = Path(item[key])
            target = folder / (hashlib.sha256(image.read_bytes()).hexdigest()[:32]+image.suffix)
            if not target.exists():
                shutil.copyfile(image, target)
            layer[key] = str(target)
        apply_shading(layer, item, cfg, folder, report)
        if not item.get("verified") or not item.get("tiling_verified"):
            report["unverified_layers"].append(layer["slot"])
    prepare_blend(layers, cfg, folder, report)
    report["terrain_grid"] = [w, h]
    report["scatter_complete"] = data.get("scatter_complete", False)
    for field in ("static_tree_count", "static_trees_complete", "procedural_count",
                  "invalid_instances", "levels_complete", "missing_species", "missing_species_instances",
                  "missing_models", "missing_model_instances", "static_cell_occupancy_included",
                  "experimental_structured", "structured_limitations", "city_models"):
        if field in data:
            report[field] = data[field]
    report["scatter_count"] = data["scatter_count"]
    count = data["scatter_count"]
    if (source/"scatter.bin").stat().st_size != count * SCATTER.itemsize:
        raise ValueError("Truncated scatter file")
    scatter = np.fromfile(source/"scatter.bin", SCATTER)
    terrain = dict(width=w, height=h, height_file=str(source/"height.u16"),
                   material_width=mw, material_height=mh, layers=layers)
    plan_arrays(terrain, report)
    return terrain, scatter


def stamp_origins(source, cfg, report):
    """Keep stamp anchors for inspection without spawning their meshes a second time."""
    data = read(source / "stamps.json")
    names = {}
    try:
        listing = subprocess.run([str(cfg["filediver"]), "-g", str(cfg["game"]), "-T", "level",
                                  "-i", "*", "-lf", "%n|%T|%N"], capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=120,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in listing.stdout.splitlines():
            parts = line.split("|")
            if len(parts) == 3 and parts[1] == "level" and parts[2]:
                names["0x" + parts[0].lower()] = parts[2]
    except (OSError, subprocess.TimeoutExpired):
        logging.warning("Could not name level stamps", exc_info=True)
    stamps = []
    for level in data["levels"]:
        res = level["hash"]
        name = names.get(res, res)
        label = Path(name).name + "_" + str(level["world_index"])
        stamps.append(dict(hash=res, path=name, label=label, pose=positions([level["pose"]]).ravel().tolist()))
    report["stamp_origins"] = len(stamps)
    report["stamp_origins_skipped"] = data["level_count"] - len(stamps)
    return stamps


def prepare(scene, source, folder, cfg, report, level):
    historical = (scene.get("test_only") and scene.get("source") == "run37"
                  and str(scene.get("build")) == "24826606")
    if scene.get("version") != 1 or (str(scene.get("build")) != "25480438" and not historical):
        raise ValueError("Unsupported capture version")
    folder.mkdir(parents=True, exist_ok=True)
    result = dict(folder="/Game/Captures/" + level, assets=[])
    nodes = None
    generated = scene.get("source") == "independent_generation"
    try:
        if not generated:
            nodes = read_nodes(source, scene)
        report["node_capture"] = nodes.summary() if nodes is not None else None
    except (ValueError, OSError) as exc:
        logging.exception("Optional node tables failed validation")
        report["node_capture"] = None
        report["node_capture_error"] = str(exc)
    report["lighting"], report["environment"] = resolve_lighting(source, scene)
    if scene["terrain"] and not historical:
        from weathering_environment import prepare_environment
        prepare_environment(source, cfg, report, generated)
    view = camera(scene.get("camera"))
    if view:
        result["camera"] = view
        projection = report["camera_projection"] = resolve_projection(scene, nodes)
        if "vertical_fov_degrees" in projection:
            vfov = result["vertical_fov"] = projection["vertical_fov_degrees"]
            if "aspect_ratio" in projection:
                aspect = result["aspect_ratio"] = projection["aspect_ratio"]
                result["horizontal_fov"] = math.degrees(2*math.atan(math.tan(math.radians(vfov)/2)*aspect))
    configure_lighting(result, report)
    if "clouds" in result:
        from cloud_rendering import bind_cloud_pattern
        bind_cloud_pattern(result["clouds"], report["environment"], cfg, ROOT/".cache"/"terrain", folder)
    units = defaultdict(list)
    missing = Counter()
    for u in scene["units"]:
        if u.get("missing_model"):
            missing[u["hash"].lower()] += 1
        elif u["meshes"] > 0:
            units[u["hash"].lower()].append(u)
    report.update(test_only=bool(scene.get("test_only")), build=scene["build"], world_count=scene["world_count"],
                  captured_units=len(scene["units"]), skipped=scene.get("skipped", {}),
                  meshed_units=sum(map(len, units.values())), unmapped=[], asset_errors=[],
                  imported_instances=0, imported_units=0, imported_trees=0, materials_without_albedo=[],
                  approximated_materials=[], hidden_helpers=[], hidden_instances=0,
                  terrain=scene["terrain"], full_fidelity_verified=False)
    report["unmapped"].extend(dict(type="unit", hash=key, instances=count)
                              for key, count in sorted(missing.items()))
    scatter = np.empty(0, SCATTER)
    from weathering_resources import WeatheringResources
    resources = WeatheringResources(source, report, cfg)
    if scene["terrain"]:
        result["terrain"], scatter = ground(scene, source, folder, cfg, report, resources=resources)
        from scene_lighting import bind_ground_mist
        if "mist" in result.get("fog", {}):
            volume = None
            if report["lighting"].get("atmosphere_lookup"):
                from zone_fog import prepare_zone_fog
                volume = prepare_zone_fog(source, folder, cfg, report)
            bind_ground_mist(result, report, volume)
        if (source/"stamps.json").exists():
            result["stamps"] = stamp_origins(source, cfg, report)
            try:
                from decal_bindings import resolve_decals
                decals = resolve_decals(scene, source, cfg)
                write(folder/"decals.json", decals)
                report["decals"] = {k: decals[k] for k in
                                    ("total", "matched", "unresolved", "level_zero", "material_counts")}
                report["decals"]["projected_in_ue"] = 0
                if decals["matched"]:
                    project_decals(cfg, folder, decals, result, report)
            except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
                logging.warning("Unable to match level decals: %s", exc)
                report["decal_error"] = str(exc)
    trees = {f"0x{i:016x}" for i in np.unique(scatter["hash"])}
    resolved = resolve_assets(set(units), trees, cfg["game"], cfg["filediver"], ROOT/".cache"/"models")
    report["colony_ao_ready"] = prepare_colony(ROOT, cfg, folder, resolved)
    from illuminate_materials import prepare_illuminate
    report["illuminate_ao_ready"] = prepare_illuminate(ROOT, cfg, folder, resolved)
    report.update(colony_instances=0, vista_instances=0, speedtree_srasm_instances=0,
                  foliage_ss_instances=0, platform_instances=0, illuminate_instances=0)
    helpers = classify(cfg["game"], cfg["filediver"], ROOT/".cache"/"models") if units else {}
    from rock_materials import resolve_rocks
    rocks = resolve_rocks(ROOT, cfg, folder, report, resources=resources)
    from weathering_environment import environment_resources
    from weathering import Weathering, summarize
    if resources.origin == "unresolved" and report.get("rock_binding"):
        resources = WeatheringResources(source, report, cfg)
    planet = None
    if scene["terrain"] and not historical:
        from planet_materials import prepare_planet_materials
        planet = prepare_planet_materials(source, cfg, ROOT/".cache"/"models", resolved, rocks, report,
                                          resources=resources)
    weather = environment_resources(report, resources.textures, cfg, ROOT/".cache"/"terrain")
    from speedtree_materials import prepare_snow_scatter, bind_snow_scatter
    snow = prepare_snow_scatter(source, cfg, ROOT/".cache"/"terrain", report)
    from terrain_weathering import prepare_terrain_weathering
    zone = prepare_terrain_weathering(source, folder, cfg, report, result.get("terrain"), weather, snow)
    if snow and zone and "g" in zone["channels"]:
        snow = dict(snow, zone=zone["path"])
        if "arctic_weathering" in report:
            report["arctic_weathering"]["rock_zone_snow_weight"] = "inferred" if zone["inferred"] else "provided"
    weathering = Weathering(resources, resolved.values(), cfg, ROOT/".cache"/"terrain", report, weather, snow, zone)
    report.update(rock_overridden_instances=0, rock_parameter_instances=0, unresolved_rocks=[])
    from asset_grading import mesh_grades
    grades = mesh_grades(report)
    foliage_cache = {}
    bindings = {}
    if generated:
        from city_road_import import bake_road_mesh
        from generation_visibility import load_visibility, partition as generated_partition
        visibility = load_visibility(cfg, read(source/"stamps.json")["levels"], scene["units"])
        visible_light_units = set()
        report["generated_visibility"] = dict(source="unit_bitset_and_geleta_v7",
                                              destructible_units=len(visibility.destructibles),
                                              marker_units=len(visibility.markers),
                                              masked_resources=0)
    if nodes is not None or generated:
        from unit_bindings import prepare_bindings
        try:
            bindings = prepare_bindings(cfg, units)
        except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
            logging.exception("Unable to read disk bind tables")
            report["bindings_error"] = str(exc)
        report["unit_bind_resources"] = len(bindings)
    if nodes is not None:
        from pose_groups import partition, record_partition
        from mesh_visibility import visibility_rows, extra_display_parts
        from skinned_parts import skin_candidate, compile_skin, bake_skin, skin_links
        links = skin_links(bindings, units, nodes)
    conversion_errors = (ValueError, TypeError, KeyError, IndexError, OSError, np.linalg.LinAlgError)
    for kind, hashes in (("unit", units), ("speedtree", trees)):
        for resource in sorted(hashes):
            path = resolved.get((kind, resource))
            matches = None if kind == "unit" else scatter[scatter["hash"] == int(resource, 16)]
            count = len(units[resource]) if kind == "unit" else len(matches)
            if path is None:
                report["unmapped"].append(dict(type=kind, hash=resource, instances=count))
                continue
            key = f"SM_{kind}_{resource[2:]}"
            try:
                model = Model(path)
                evidence = None
                predicted = None
                mask_zero = {}
                display_parts = set()
                batches = [(key, None, [u["pose"] for u in units[resource]] if kind == "unit" else None)]
                if generated and kind == "unit" and resource not in helpers:
                    batches, mask_zero, predicted = generated_partition(
                        model, bindings.get(resource), units[resource], key, visibility)
                if kind == "unit" and nodes is not None:
                    disk = bindings.get(resource)
                    try:
                        if resource not in helpers:
                            mask_zero = visibility_rows(model, disk, units[resource], nodes)
                            display_parts = extra_display_parts(model, disk, units[resource], nodes)
                        batches, evidence, stats = partition(model, disk, units[resource], nodes, key,
                                                               mask_zero, display_parts)
                    except conversion_errors as exc:
                        logging.exception("No validated part groups for %s", key)
                        report.setdefault("partition_errors", {})[key] = str(exc)
                    if disk and evidence:
                        try:
                            if skin_candidate(model, disk, units[resource], nodes, links=links):
                                skin = compile_skin(cfg, model, disk)
                                posed = bake_skin(skin, units[resource][0], nodes, links=links)
                                report.setdefault("skin_baking", {})[key] = skin.stats
                                if posed is not None:
                                    if set(skin.evidence["parts"]).intersection(evidence["bindings"]):
                                        raise ValueError("Cannot apply skin and rigid transform to the same part")
                                    evidence["skin"] = skin.evidence
                                    model = posed
                        except conversion_errors + (subprocess.SubprocessError, RuntimeError) as exc:
                            logging.exception("Unable to apply skin for %s", key)
                            report.setdefault("skin_errors", {})[key] = str(exc)
                items = []
                for asset, members, poses in batches:
                    transforms = positions(poses) if kind == "unit" else foliage(matches)
                    item = convert_model(path, kind, asset, folder, rocks, model=model, part_names=members,
                                         planet=planet, grades=grades, weathering=weathering,
                                         foliage_cache=foliage_cache)
                    if generated and kind == "unit" and resource not in helpers:
                        transforms = bake_road_mesh(item, units[resource], transforms, model, folder,
                                                    report, partitioned=bool(predicted))
                    if kind == "speedtree" and snow:
                        bind_snow_scatter(item, snow, count, report)
                    masked = mask_zero.get(item["parts"][0])
                    if masked and (evidence or predicted):
                        item["masked_rows"] = sorted(masked)
                    item["instances"] = str(folder/(asset+".transforms"))
                    transforms.tofile(item["instances"])
                    items.append(item)
                if evidence or predicted:
                    inventory = Counter((evidence or predicted)["parts"])
                    if not items or Counter(p for item in items for p in item["parts"]) != inventory:
                        raise ValueError("Incomplete GLB component partition")
                    if predicted:
                        result.setdefault("generated_visibility", {})[key] = predicted
                        report["generated_visibility"]["masked_resources"] += 1
                    else:
                        record_partition(result, report, key, evidence, stats)
            except conversion_errors as exc:
                logging.exception("Error processing %s", key)
                report["asset_errors"].append(dict(asset=key, error=str(exc), instances=count))
                continue
            for item in items:
                if kind == "unit" and count == 1 and helpers.get(resource) == "planet_ring_pass":
                    from planet_ring import bind_ring
                    if bind_ring(item, model, scene, source, cfg, ROOT, resolved, folder, report):
                        helpers.pop(resource)
                if item.get("masked_rows"):
                    n = len(item["masked_rows"])
                    report["hidden_instances"] += n
                    report["masked_instances"] = report.get("masked_instances", 0) + n
                    report["masked_part_instances"] = report.get("masked_part_instances", 0) + n * len(set(item["parts"]))
                if any(mat.get("planet_override") for mat in item["materials"]):
                    report["rock_overridden_instances"] += count
                if any(mat.get("rock_override_material") for mat in item["materials"]):
                    report["rock_parameter_instances"] += count
                if any(mat.get("unresolved_rock") for mat in item["materials"]):
                    report["unresolved_rocks"].append(dict(hash=resource, instances=count))
                for shader, field in (("colony_trim", "colony_instances"), ("vista", "vista_instances"),
                                      ("platform_pattern", "platform_instances"),
                                      ("illuminate_array", "illuminate_instances"),
                                      ("speedtree_srasm", "speedtree_srasm_instances")):
                    if any(m["source"] == shader for m in item["materials"]):
                        report[field] += count
                if any(m.get("foliage_ss") for m in item["materials"]):
                    report["foliage_ss_instances"] += count
                extra = evidence and display_parts and set(item["parts"]) <= display_parts
                if kind == "unit" and (resource in helpers or extra):
                    helper = "display_variants" if extra else helpers[resource]
                    item.update(group="Hidden helpers", helper=True,
                                label=Path(helper).name + "_" + item["key"][-10:])
                    report["hidden_helpers"].append(dict(hash=resource, name=helper, instances=count))
                    report["hidden_instances"] += count
                    if extra:
                        report.setdefault("preview_hidden_parts", {})[item["key"]] = sorted(display_parts)
                elif all("sky_scale" in mat for mat in item["materials"]):
                    item.update(group="Sky", sky=True)
                    report["lighting"].setdefault("sky_instances", {})[resource] = count
                    # The game can draw its solar disc several degrees away
                    # from the light axis. Suppress UE's additional disc only
                    # if the matched emissive sphere actually made it through.
                    if ("sun_angle" in result and not result.get("suppress_sun_disc")
                            and resource == "0xe6beed40eb8deb78"
                            and all(m["source"] == "sun_disc" and max(m.get("emissive", [0])) > 0
                                    for m in item["materials"])
                            and any(u["id"] == report["lighting"].get("sun_unit")
                                    and i not in item.get("masked_rows", [])
                                    for i, u in enumerate(units[resource]))):
                        result["mesh_sun_disc"] = report["lighting"]["mesh_sun_disc"] = True
                for mat in ([] if item.get("helper") or len(item.get("masked_rows", [])) == count else item["materials"]):
                    if "albedo" not in mat:
                        report["materials_without_albedo"].append([item["key"], mat["name"]])
                    if mat.get("approximate") or mat["source"] != "pbr":
                        report["approximated_materials"].append([item["key"], mat["name"], mat["source"]])
                if (generated and kind == "unit" and not item.get("helper")
                        and not item.get("sky") and "road_source_units" not in item):
                    hidden = set(item.get("masked_rows", ()))
                    visible_light_units.update(u["id"] for i, u in enumerate(units[resource]) if i not in hidden)
                result["assets"].append(item)
                report["imported_instances"] += 1 if "road_source_units" in item else count
            report["imported_units" if kind == "unit" else "imported_trees"] += count
    if not result["assets"] and "terrain" not in result:
        raise ValueError("No importable meshes or terrain in snapshot")
    if trees:
        from scatter_visibility import bind_scatter_visibility
        bind_scatter_visibility(result, cfg, report)
    if generated or nodes is not None:
        from local_lights import build_local_lights, build_static_lights
        if generated:
            lights, stats = build_static_lights(scene, bindings, visibility, visible_light_units, cfg)
        else:
            lights, stats = build_local_lights(scene, nodes, bindings)
        report["lighting"]["local_lights"] = stats
        if lights:
            from scene_lighting import local_light_preview
            result["local_lights"] = local_light_preview(lights, result.get("sky_colors", {}))
    report["mesh_assets"] = len(result["assets"])
    if "glb_overrides" in report:
        slots = [m for item in result["assets"] for m in item["materials"]]
        redirects = [m["material_override"] for m in slots if "material_override" in m]
        report["glb_overrides"].update(
            material_slots=len(redirects),
            texture_slots=sum("texture_overrides" in m for m in slots),
            applied_materials=sorted({row["target"] for row in redirects}),
            material_redirects={row["source"]: row["target"] for row in redirects},
            texture_redirects={k: v for m in slots for k, v in m.get("texture_overrides", {}).items()})
    report["meshes_with_vertex_colors"] = sum(bool(a.get("vertex_colors")) for a in result["assets"])
    report["meshes_with_secondary_uv"] = sum(a.get("uv_channels", 1) > 1 for a in result["assets"])
    report["tangents"] = dict(sum((Counter(a.get("tangent_stats", {})) for a in result["assets"]), Counter()))
    visible = [m for item in result["assets"] if not item.get("helper")
               and (not item.get("masked_rows") or len(item["masked_rows"])*64 < Path(item["instances"]).stat().st_size)
               for m in item["materials"]]
    report["visible_material_slots"] = len(visible)
    srasm = [m for m in visible if "srasm_family" in m]
    report["foliage_grading"] = dict(families=dict(Counter(m["srasm_family"] for m in srasm)),
                                      graded_slots=sum("color_grade" in m for m in srasm),
                                      main_world_only_slots=sum(bool(m.get("main_world_grade_only")) for m in srasm))
    report["graded_mesh_slots"] = sum(bool(m.get("color_grade") or m.get("rock", {}).get("color_grade"))
                                      for m in visible)
    report["averaged_palette_slots"] = sum(m.get("colony", {}).get("palette_selection") == "column_mean"
                                           for m in visible)
    report["static_emissive_slots"] = sum("emissive" in m for m in visible)
    report["uv_repairs"] = {item["key"]: item["repaired_uv_vertices"] for item in result["assets"]
                            if item.get("repaired_uv_vertices")}
    report["visible_instances"] = report["imported_instances"] - report["hidden_instances"]
    if scene["terrain"] and (not historical or (source/"water.json").is_file()):
        from water_preview import prepare_water, bind_local_water
        try:
            prepare_water(scene, source, cfg, folder, result, report)
            bind_local_water(result, report)
        except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            logging.exception("Unable to reconstruct water surface")
            report["water_error"] = str(exc)
    report["material_sources"] = dict(Counter(m["source"] for m in visible))
    summarize(visible, report)
    report["materials_with_constant_color"] = sum(not {"albedo", "platform", "illuminate", "snow_scatter"}.intersection(m)
                                                 and m["source"] not in ("constant", "local_water") for m in visible)
    return result


def unreal(cfg, job, verify, *, apply_reference=False):
    exe = cfg["engine"]/"Engine/Binaries/Win64/UnrealEditor-Cmd.exe"
    project = ROOT/"UE/SceneDumper.uproject"
    cmd = [str(exe), str(project), "-run=ImportScene", "-Job="+str(job), "-unattended",
           "-nullrhi", "-NoShaderCompile", "-nosplash", "-NoSound", "-NoSourceControl",
           "-stdout", "-FullStdOutLogOutput", "-NoCrashDialog", "-NoLogTimes", "-NoLiveCoding"]
    if verify:
        cmd.append("-Verify")
    if apply_reference:
        cmd.append("-ApplyReference")
    log = job.parent / ("apply-reference.log" if apply_reference else "verify.log" if verify else "import.log")
    with log.open("wb") as stream:
        ret = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if ret.returncode:
        raise RuntimeError(f"UE 5.6 returned {ret.returncode}, see {log}")


@contextlib.contextmanager
def queue():
    # Windows releases this byte-range lock even on process termination.
    import msvcrt
    (ROOT/".cache").mkdir(exist_ok=True)
    with (ROOT/".cache"/"import.lock").open("a+b") as lock:
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(2)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _match_reference(cfg, folder, data, report, output):
    """Only called for a map newly created under the conversion lock."""
    from reference_alignment import match_reference
    lighting = report.get("lighting", {})
    try:
        metrics = match_reference(cfg, ROOT, folder, data)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError,
            SyntaxError, Image.DecompressionBombError, subprocess.SubprocessError) as exc:
        logging.warning("Skipping optional reference calibration: %s", exc)
        metrics = dict(status="skipped", reason=str(exc))
    if not metrics:
        return
    lighting["reference"] = metrics
    if metrics["status"] != "accepted":
        return
    # Render probes never save. Apply only after validation in both tile sets.
    # Preserve the original until the reloaded level has passed the normal audit.
    baseline = folder/"unmatched.umap.bak"
    job = folder/"job.json"
    original = data["sky_colors"]
    try:
        shutil.copyfile(output, baseline)
    except OSError as exc:
        metrics.update(status="skipped", reason=str(exc))
        return
    try:
        band = {k: metrics[k] for k in ("highlight_start", "highlight_end") if k in metrics}
        data["sky_colors"] = dict(original, gain=metrics["gain"], baseline_gain=original["gain"],
                                  highlight_gain=metrics["highlight_gain"], **band)
        write(job, data)
        unreal(cfg, job, False, apply_reference=True)
        unreal(cfg, job, True)
        lighting["sky_colors_preview"] = data["sky_colors"]
        metrics["status"] = "applied"
    except (RuntimeError, OSError) as exc:
        logging.warning("Restoring uncalibrated import: %s", exc)
        baseline.replace(output)
        data["sky_colors"] = original
        write(job, data)
        metrics.update(status="restored", reason=str(exc))
    else:
        with contextlib.suppress(OSError):
            baseline.unlink()
        return True


def finish_import(cfg, folder, report):
    """Import an already decoded job while the caller holds the conversion lock."""
    level = report["level"]
    job = folder / "job.json"
    if not re.fullmatch(r"(?:Mission|Test)_[a-zA-Z0-9_]+", level) or folder.name != level:
        raise ValueError("Invalid prepared scene path")
    data = read(job)
    if data["folder"] != "/Game/Captures/" + level:
        raise ValueError("Job output doesn't match its level")
    output = ROOT/"UE"/"Content"/"Captures"/level/"Scene.umap"
    if output.exists():
        raise FileExistsError(output)
    status = folder.parent / "report.json"
    report.update(status="importing", verified=False)
    write(status, report)
    try:
        unreal(cfg, job, False)
        if not output.is_file():
            raise RuntimeError("Unreal did not write Scene.umap")
        calibrated = False
        if level.startswith("Mission_") and data.get("sky_colors", {}).get("model") == "captured_surface_v1":
            report.update(status="matching_reference", map=str(output))
            write(status, report)
            calibrated = _match_reference(cfg, folder, data, report, output)
        report.update(status="verifying", map=str(output))
        write(status, report)
        if not calibrated:
            unreal(cfg, job, True)
        report.update(status="verified_import", verified=True)
        logging.info("Verified saved level %s", output)
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        write(folder/"report.json", report)
        write(status, report)


def run(source, allow_test=False, prepare_only=False, *, independent_config=None):
    settings = ROOT/"settings.json"
    cfg = {k: Path(v) for k, v in (DEFAULTS | (read(settings) if settings.exists() else {})).items()}
    if independent_config is not None:
        cfg["independent_config"] = Path(independent_config).resolve()
    if "scatter_rules" in cfg:
        cfg["scatter_rules"] = ROOT / cfg["scatter_rules"]
    scene = read(source/"scene.json")
    if scene.get("test_only") and not allow_test:
        raise ValueError("Diagnostic capture requires --allow-test")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefix = "Test" if scene.get("test_only") else "Mission"
    level = f"{prefix}_{re.sub('[^0-9a-zA-Z_]', '_', source.name)[:40]}_{stamp[-13:]}"
    folder = source/level
    report = dict(status="queued", level=level, verified=False)
    status = source/"report.json"
    write(status, report)
    try:
        with queue():
            report["status"] = "decoding"
            write(status, report)
            result = prepare(scene, source, folder, cfg, report, level)
            job = folder/"job.json"
            write(job, result)
            if scene["terrain"] and not scene.get("test_only"):
                from check_capture import check
                report["status"] = "checking"
                write(status, report)
                try:
                    audit = check(source)
                except Exception as exc:
                    logging.exception("Snapshot audit failed")
                    audit = dict(issues=[str(exc)])
                write(source/"check.json", audit)
                write(folder/"check.json", audit)
                report["snapshot_check_issues"] = audit["issues"]
                report["snapshot_check_passed"] = not audit["issues"]
            report["missing_capture_data"] = [k for k in
                ("terrain", "scatter_complete", "levels_complete", "static_trees_complete")
                if not report.get(k)]
            if prepare_only:
                report["status"] = "prepared"
            else:
                finish_import(cfg, folder, report)
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        logging.exception("Export failed")
        raise
    finally:
        if folder.is_dir():
            write(folder/"report.json", report)
        write(status, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--allow-test", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    logging.basicConfig(filename=source/"export.log", level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    outcome = run(source, args.allow_test, args.prepare_only)
    if sys.stdout:
        print(outcome.get("map", outcome["status"]))
