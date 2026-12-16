"""Read the actual terrain projector slot table and its packaged texture bindings."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

from assets import _cache_version
from generation_scatter_tables import scatter_rules_path
from stingray_hash import id_string64


_LOG = logging.getLogger(__name__)
_CONFIG = Path(__file__).resolve().parent / "build" / "independent-config"
_PROJECTORS = "content/env_shared/assets/terrain_projectors/"
_MISSING = "0xc91688bd05dc6ff1"  # m_missing_terrain, assigned to unused slots
_SHADING_SCALARS = {
    0x2c0e446c: "uv_mapping_technique",
    0x8499a8cd: "grading_group_id",
    0x160acf12: "grading_group_id_secondary_color",
    0xe954a6e2: "grading_group_id_masked_details",
    0xdf2483f0: "bomb_sharpen",
    0x63e8fb5f: "use_trample",
    0x7ed050fb: "subsurface_int",
    0xcba02151: "wetness_puddles",
    0x016ba55d: "snow_index",
    0xed8bddbe: "snow_tile",
    0x76a3727d: "snow_tile_01",
}

# These parameters also occur as unused defaults on ordinary IMP materials.
# Read them only for the programs which sample a snow mask.
COVERING_PROGRAMS = ("0x87c0fa70076258a0", "0xf3c4524650eca6f5")
SNOW_BLEND_PROGRAM = "0x0d646381cbbb56d7"
_COVER_SCALARS = {id_string64(name) >> 32: name for name in (
    "snow_amount", "snow_from_top", "snow_from_bottom", "snow_hardness_top",
    "snow_hardness_bottom", "snow_mask", "snow_mask_depth", "snow_mask_tile",
    "snow_mask_hardness", "snow_per_zone_disabling", "snow_normal_mask",
    "wetness", "wetness_bottom", "trample_make_wet_weight", "trample_puddle_weight",
)}

# 25480438. The two snow pixel programs use different sampling coordinates.
_SNOW_MATERIALS = {
    9: ("0xad5816e7fe1deae3", 3),
    12: ("0xa1783753a6a6560d", 1),
    13: ("0x798ff6c19c7e2d4e", 2),
    15: ("0xa1783753a6a6560d", 1),
    16: ("0x0a2dfd0f80f9cbe4", 3),
}


def _resource(name: str) -> str:
    """Stingray IdString64 (MurmurHash64A, seed zero), or an unnamed Filediver ID."""
    if re.fullmatch(r"0x[0-9a-fA-F]{16}", name):
        return name.lower()
    return f"0x{id_string64(name):016x}"


def _projector(data: bytes) -> dict[int, dict]:
    # Unit user data contains linked key/value tables. The material shader's
    # material_index is a different number from the layer packed in the splatmap.
    base = struct.unpack_from("<I", data, 76)[0] + 4
    end = base + struct.unpack_from("<I", data, base - 4)[0]
    if not 4 < base < end <= len(data):
        raise ValueError("Invalid unit data bounds")

    def fields(node):
        seen = set()
        while node != 0xffffffff:
            if node in seen or base + node + 16 > end:
                raise ValueError("Invalid projector field")
            seen.add(node)
            start = base + node
            key, node, kind, size = struct.unpack_from("<4I", data, start)
            if start + 16 + size > end:
                raise ValueError("Invalid projector field size")
            yield key, kind, data[start + 16:start + 16 + size]

    names = {0x84e2a9fa: "slot", 0xd26218f5: "material", 0x1c6b8264: "tile_m"}
    layers = defaultdict(dict)
    for key, kind, payload in fields(8):
        if key not in names or kind != 0xffffffff:
            continue
        for index, value_type, raw in fields(struct.unpack("<I", payload)[0]):
            if not index:
                continue
            if value_type == 2:
                layers[index][names[key]] = struct.unpack("<f", raw)[0]
            elif value_type == 0x6b:
                layers[index][names[key]] = f"0x{struct.unpack('<Q', raw)[0]:016x}"
    result = {}
    for row in layers.values():
        if (row.get("slot") in range(1, 32) and row.get("material") and
                0 < row.get("tile_m", 0) < 1024):
            result[int(row["slot"])] = dict(material=row["material"], tiling=1 / row["tile_m"])
    return result


def _material(data: bytes) -> dict:
    # The material resource stores parallel ThinHash usage and IdString64 texture arrays.
    n = struct.unpack_from("<I", data, 64)[0]
    if 136 + 12 * n > len(data):
        raise ValueError("Invalid material texture count")
    usages = struct.unpack_from(f"<{n}I", data, 136)
    ids = struct.unpack_from(f"<{n}Q", data, 136 + 4 * n)
    names = {0xdc88db85: "albedo", 0x1d6fe607: "nar"}  # albedo_blend_tex, nar_tex
    result = {names[k]: f"0x{v:016x}" for k, v in zip(usages, ids) if k in names and v}
    # Older builds used this scalar for packed IDs. Keep it alongside the current
    # user-data layer ID rather than conflating the two numbering schemes.
    count = struct.unpack_from("<I", data, 104)[0]
    start = 136 + 12 * n
    values = start + 20 * count
    if values > len(data):
        raise ValueError("Invalid material parameter count")
    base = struct.unpack_from("<Q", data, 24)[0]
    shading = {"base_material": f"0x{base:016x}"}
    cover = shading["base_material"] in (*COVERING_PROGRAMS, SNOW_BLEND_PROGRAM)
    scalars = _SHADING_SCALARS | _COVER_SCALARS if cover else _SHADING_SCALARS
    for key, ref in zip(usages, ids):
        if cover and key == 0x1e706dd3 and ref:
            shading["snow_mask_texture"] = f"0x{ref:016x}"
        if key == 0x09bdff27 and ref:  # displacement_tex, B/A are grading masks
            shading["displacement"] = f"0x{ref:016x}"
        if key in (0x213aa1e1, 0xacf10dd1) and ref:
            shading["glints"] = f"0x{ref:016x}"
    for kind, _, key, offset, _ in struct.iter_unpack("<5I", data[start:values]):
        if kind != 0 or (key != 0x51764e98 and key not in scalars):
            continue
        if values + offset + 4 > len(data):
            raise ValueError("Invalid material scalar offset")
        value = struct.unpack_from("<f", data, values + offset)[0]
        if not math.isfinite(value):
            raise ValueError("Invalid material scalar")
        if key == 0x51764e98:  # material_index
            if value in range(1, 32):
                result["material_index"] = int(value)
        else:
            shading[scalars[key]] = int(value) if value.is_integer() else value
    if base:
        result["shading"] = shading
    return result


def _run(game: Path, fd: Path, out: Path, kind: str, pattern: str, *options: str):
    result = subprocess.run([str(fd), "-g", str(game), "-T", kind, "-o", str(out),
                             "-i", pattern, *options], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=900, encoding="utf-8",
                            errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or "[ERROR]" in result.stdout:
        _LOG.warning("Filediver terrain %s: %s", kind, result.stdout[-600:])


def _pattern(ids):
    return next(iter(ids)) if len(ids) == 1 else "{" + ",".join(sorted(ids)) + "}"


def planet_tables(overrides):
    """Validate IDs before using them in cache paths or Filediver filters."""
    if not isinstance(overrides, dict):
        raise ValueError("Invalid planet resource table")
    materials = overrides.get("material", {})
    textures = overrides.get("texture", {})
    if not all(isinstance(table, dict) and all(isinstance(key, str) and re.fullmatch(r"0x[0-9a-f]{16}", key)
                                               for pair in table.items() for key in pair)
               for table in (materials, textures)):
        raise ValueError("Invalid planet resource IDs")
    return materials, textures


def _city_snow(row):
    # glacier_shared redirects this city slot to snow_tamped_cities. Its
    # material_index (16) is independent of both the projector slot (28)
    # and the slice in the environment's snow PNRB array (3).
    return (row["projector"] == "super_earth_city_scenario_projector"
            and row["projector_slot"] == 28
            and row.get("original_material") == "0x9a5cb3ffb2771740"
            and row["material"] == "0xc67989b95145d9ce"
            and row.get("material_index") == 16
            and row.get("shading") == dict(base_material="0x96eb0557e68fabdc",
                                           displacement="0x119fe03a8a7bd62f",
                                           glints="0x91a1cd28100d6a82", snow_index=3,
                                           snow_tile=.75, grading_group_id=0, uv_mapping_technique=0))


def _planet_materials(rows, overrides, game, fd, root):
    """Resolve a selected projector's material first, then its texture bindings."""
    materials, textures = planet_tables(overrides)
    ids = {materials[row["material"]] for row in rows.values() if row["material"] in materials}
    resolved = {}
    if ids:
        with TemporaryDirectory(dir=root) as directory:
            out = Path(directory)
            _run(game, fd, out, "material", _pattern(ids), "--material-format", "raw")
            for file in out.rglob("*.material.main"):
                name = file.relative_to(out).as_posix().removesuffix(".material.main")
                key = _resource(name)
                if key in ids:
                    resolved[key] = dict(name=name, **_material(file.read_bytes()))
    result = {}
    for slot, row in rows.items():
        target = materials.get(row["material"])
        if target:
            # Retain the projector slot and scale. Never mix the original
            # material's shader parameters with a replacement's textures.
            row = dict(resolved.get(target, {}), original_material=row["material"], material=target,
                       projector=row["projector"], projector_slot=row["projector_slot"],
                       tiling=row["tiling"], evidence=row["evidence"], baked=False)
        else:
            row = row.copy()
        for key in ("albedo", "nar"):
            if key in row:
                row[key] = textures.get(row[key], row[key])
        if "shading" in row:
            shading = row["shading"] = row["shading"].copy()
            for key in ("displacement", "glints", "snow_mask_texture"):
                if key in shading:
                    shading[key] = textures.get(shading[key], shading[key])
        if target and "albedo" not in row:
            if not _city_snow(row):
                _LOG.warning("No supported planet material %s for terrain layer %d", target, slot)
                continue
            row["snow"] = True
        result[slot] = row
    return result


def _catalogue(game, fd, root):
    cache = root / "projectors-v6.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    projectors, materials = {}, {}
    with TemporaryDirectory(dir=root) as folder:
        out = Path(folder)
        _run(game, fd, out, "unit", _PROJECTORS + "*", "--model-format", "raw")
        for p in out.rglob("*_projector.unit.main"):
            try:
                rows = _projector(p.read_bytes())
                if rows:
                    projectors[p.name.removesuffix(".unit.main")] = rows
            except (ValueError, struct.error) as exc:
                _LOG.warning("Skipping projector %s: %s", p.name, exc)
        ids = {r["material"] for table in projectors.values() for r in table.values()} - {_MISSING}
        if not ids:
            return {}
        _run(game, fd, out, "material", _pattern(ids), "--material-format", "raw")
        for p in out.rglob("*.material.main"):
            name = p.relative_to(out).as_posix().removesuffix(".material.main")
            try:
                materials[_resource(name)] = dict(name=name, **_material(p.read_bytes()))
            except (ValueError, struct.error) as exc:
                _LOG.warning("Skipping material %s: %s", name, exc)
        result = {}
        for name, table in projectors.items():
            if name.startswith("minimap_"):
                continue
            rows = {}
            for slot, row in table.items():
                if row["material"] == _MISSING:
                    continue
                mat = materials.get(row["material"], {})
                if (name == "arctic_planet_specific_projector" and slot in _SNOW_MATERIALS
                        and row["material"] == _SNOW_MATERIALS[slot][0] and mat):
                    rows[str(slot)] = {**row, **mat, "baked": False, "snow": True}
                    continue
                # Use a matching minimap colour only as a marked approximation.
                baked = "albedo" not in mat
                if baked:
                    mini = projectors.get("minimap_" + name, {}).get(slot, {})
                    mat = materials.get(mini.get("material"), {})
                if "albedo" in mat:
                    rows[str(slot)] = {**row, **mat, "baked": baked}
            result[name] = rows
        if result and ids <= materials.keys():
            temp = out / "catalogue.json"
            temp.write_text(json.dumps(result, indent=2), encoding="utf-8")
            temp.replace(cache)
        return result


def _textures(ids: set[str], game: Path, fd: Path, root: Path) -> dict[str, str]:
    paths = {key: root / f"{key}.png" for key in ids}
    remaining = {key for key, path in paths.items() if not path.is_file()}
    if remaining:
        # Decode top-mip DDS locally. Pillow's BC7 decoder matches Filediver PNG
        # for these assets, and avoids re-encoding each source at a high compression level.
        try:
            from PIL import Image
        except ImportError:
            Image = None
        for fmt in (["dds", "png"] if Image else ["png"]):
            with TemporaryDirectory(dir=root) as folder:
                out = Path(folder)
                _run(game, fd, out, "texture", _pattern(remaining), "--texture-format", fmt)
                for p in out.rglob("*." + fmt):
                    key = _resource(p.relative_to(out).with_suffix("").as_posix())
                    if key not in remaining:
                        continue
                    if fmt == "dds":
                        try:
                            with Image.open(p) as img:
                                img.save(p.with_suffix(".png"), compress_level=1)
                            p = p.with_suffix(".png")
                        except (ValueError, OSError, NotImplementedError) as exc:
                            _LOG.info("Retrying texture %s via Filediver PNG: %s", key, exc)
                            continue
                    p.replace(paths[key])
                    remaining.remove(key)
            if not remaining:
                break
    if remaining:
        _LOG.warning("Terrain textures unavailable: %s", ", ".join(sorted(remaining)))
    return {key: str(p) for key, p in paths.items() if key not in remaining}


def _mission_planet(scene, game):
    session, start = scene.get("session", ""), scene.get("mission_start", "")
    if not (isinstance(session, str) and isinstance(start, str) and
            re.fullmatch(r"[0-9a-fA-F-]+", session) and
            re.fullmatch(r"[0-9]+-Operation_Mission_Start\.json", start)):
        return None
    path = game.parent / "logs" / "sessions" / session / "backend" / "mission-bodies" / start
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))["planetIndex"]
    except (OSError, KeyError, ValueError):
        return None


def _biome(scene, terrain, game, *, scatter_rules=None):
    """Estimate missing context only. The campaign index is not a projector ID."""
    if terrain.get("biome"):
        return terrain["biome"]
    observed = {sp["id"].lower() for sp in terrain.get("species", []) if sp.get("id")}
    if len(observed) < 3:
        return None
    analysis = game.parent.parent / "HF_analysis" / "out"
    index = _mission_planet(scene, game)
    hint = None
    zones = set(terrain.get("zone_palette", []))
    try:
        table = json.loads((analysis / "zones_and_planets_dump.json").read_text(encoding="utf-8"))
        # Palette entries are indices into zone_data, not the rules' name hashes.
        zones |= {z["scatter_a8_hash"] for z in table.get("zones", [])
                  if z["idx"] in zones and z.get("scatter_a8_hash")}
        if index is not None:
            for planet in table["planets"]:
                if planet["idx"] == index:
                    hint = planet["scatter_planet_name"]
                    if planet["short"] == "planet_desert_sandy_mineral":
                        hint = "sandy_mineral"
                    break
    except (OSError, ValueError, KeyError):
        pass
    path = scatter_rules_path(_CONFIG, {"game": game, "scatter_rules": scatter_rules})
    try:
        rules = json.loads(path.read_text(encoding="utf-8-sig"))
        if rules.get("build") and scene.get("build") and str(rules["build"]) != str(scene["build"]):
            _LOG.warning("Scatter rules %s are for build %s, capture is %s", path, rules["build"], scene["build"])
            return None
        scores = {}
        for name, record in rules["biomes"].items():
            active = [zone for zone in record["zones"].values()
                      if int(zone["zone_hash"], 16) in zones]
            species = [sp for zone in (active or record["zones"].values()) for sp in zone["species"]]
            expected = {sp["speedtree_id"] for sp in species}
            native = {sp["speedtree_id"] for sp in species if any(r["filter"] == 0 for r in sp["rules"])}
            scores[name] = max(len(s & observed) / len(s | observed) for s in (expected, native))
        best = max(scores.values(), default=0)
        if best < 0.85:
            return None
        if hint and scores.get("sandy" if hint == "sandy_mineral" else hint) == best:
            return hint
        winners = [name for name, score in scores.items() if best - score < 0.05]
        return winners[0] if len(winners) == 1 else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        _LOG.warning("Cannot infer biome from scatter rules %s: %s", path, exc)
        return None


def _select(catalogue, scene, terrain, game, *, scatter_rules=None):
    live = {u.get("hash") for field in ("units", "unplaced") for u in scene.get(field, [])}
    present = {name for name in catalogue if _resource(_PROJECTORS + name) in live}
    loaded = set(terrain.get("projectors", []))
    overrides = set(terrain.get("projector_overrides", []))
    unknown = (loaded | overrides) - catalogue.keys()
    if unknown:
        _LOG.warning("Unknown terrain projectors: %s", sorted(unknown))
    hints = set()
    biome = _biome(scene, terrain, game, scatter_rules=scatter_rules)
    if biome:
        biome = {"primordial_blue": "primordial", "primordial_purple": "primordial",
                 "superearth": "super_earth"}.get(biome, biome)
        generic = {"deciduous_autumn": "deciduous", "moor_red": "moor",
                   "moor_tundra": "moor", "primordial_dead": "primordial",
                   "sandy_moon": "sandy"}.get(biome, biome)
        hints.update((generic + "_planet_generic_projector", biome + "_planet_specific_projector"))
    if terrain.get("filter") == 2:
        hints.add("bugs_enemy_faction_projector")
    if str(scene.get("build")) == "24826606":
        active = set(terrain.get("active_slots", []))
        if {11, 12, 13} <= active:
            hints.add("bots_enemy_faction_projector")
        if {8, 9, 10} <= active:
            hints.add("bugs_enemy_faction_projector")
    hints.add("default_se_faction_projector")

    for group in ("planet_generic", "planet_specific", "se_faction", "enemy_faction", "scenario"):
        allowed = {name for name in catalogue if name.endswith("_" + group + "_projector")}
        for candidates, reason in ((overrides, "override"), (present, "world"),
                                   (loaded, "loaded"), (hints, "inferred")):
            matches = allowed & candidates
            if len(matches) == 1:
                yield matches.pop(), reason
                break
            if len(matches) > 1:
                _LOG.warning("Ambiguous %s %s: %s", reason, group, sorted(matches))
                allowed = matches


def _snow_maps(pnrb, shader, root):
    """Pack the direct diffuse term and local normals into the shared UE arrays."""
    from PIL import Image

    color, roughness = shader["snow_base_color"], shader["snow_roughness"]
    key = hashlib.sha256(Path(pnrb).read_bytes() + json.dumps([color, roughness]).encode()).hexdigest()[:32]
    albedo, nar = [root / f"snow-v1-{key}-{name}.png" for name in ("albedo", "nar")]
    if not (albedo.is_file() and nar.is_file()):
        def srgb(c):
            return round(255 * (12.92*c if c <= .0031308 else 1.055*c**(1/2.4)-.055))

        with Image.open(pnrb) as img, TemporaryDirectory(dir=root) as tmp:
            x, y, brightness, mask = img.split()
            # PS +18512/+18664: saturate(snow_base_color * pnrb.b + glint).
            # Preserve pnrb.a for the two rotated samples' crossfade, not AO.
            rgb = [brightness.point([srgb(c*i/255) for i in range(256)]) for c in color]
            diffuse = Image.merge("RGBA", (*rgb, mask))
            ao = Image.new("L", img.size, 255)
            rough = Image.new("L", img.size, round(255*min(1, max(.2, roughness))))
            normal = Image.merge("RGBA", (x, y, ao, rough))
            for image, target in ((diffuse, albedo), (normal, nar)):
                path = Path(tmp) / target.name
                image.save(path, compress_level=1)
                path.replace(target)
    return str(albedo), str(nar)


def _snow_layer(row, snow, root):
    slot, data = row["projector_slot"], row.get("shading", {})
    windswept = slot == 13
    base = "0x856baaff700e93ce" if windswept else "0x96eb0557e68fabdc"
    tile = data.get("snow_tile_01" if windswept else "snow_tile")
    index = data.get("snow_index")
    arctic = (row["projector"] == "arctic_planet_specific_projector"
              and _SNOW_MATERIALS.get(slot) == (row["material"], index))
    if not (arctic or _city_snow(row)):
        return None
    if (data.get("base_material") != base or data.get("uv_mapping_technique") != 0
            or data.get("glints") != "0x91a1cd28100d6a82"
            or not math.isclose(tile or 0, .2 if windswept else .75, abs_tol=1e-6)):
        return None
    albedo, nar = _snow_maps(snow["pnrb"][int(index)], snow["shader"], root)
    details = {k: snow[k] for k in ("texture", "control_entity", "resource_entity", "glints", "shader")}
    details.update(slice=index, rotated=not windswept, repeats_per_metre=tile if windswept else .1875*tile)
    return dict(albedo=albedo, nar=nar, snow=details)


def resolve_terrain(scene: dict, terrain: dict, game: Path, filediver: Path,
                    cache: Path, source: Path | None = None, *, scatter_rules=None) -> dict[int, dict]:
    """Resolve terrain layer IDs to PNGs, repeat rates and identification evidence.

    'verified' refers to the projector/slot/material binding, not shader equivalence.
    'nar' keeps the original packed normal XY, ambient occlusion and roughness.
    """
    game, filediver = Path(game).resolve(), Path(filediver).resolve()
    if not (game / "data").is_dir() or not filediver.is_file():
        _LOG.warning("Cannot read terrain material resources without game data and Filediver")
        return {}
    try:
        root = Path(cache).resolve() / _cache_version(game, filediver) / "terrain"
        root.mkdir(parents=True, exist_ok=True)
        catalogue = _catalogue(game, filediver, root)
        rows = {}
        # In 25480438, all 984 native scatter rules in slots 9..16 across
        # matching biome projectors refer to these user-data slot IDs. None
        # match material_index. The archived run37 fixture instead paints the
        # corresponding grass at layer 17 (23.6% weight) and bots at 11..13.
        legacy = str(scene.get("build")) == "24826606"
        active = set(terrain.get("active_slots", []))
        ambiguous = set()
        for name, reason in _select(catalogue, scene, terrain, game, scatter_rules=scatter_rules):
            for slot, row in catalogue[name].items():
                layer = row.get("material_index") if legacy else int(slot)
                if not layer or (active and layer not in active):
                    continue
                if layer in rows:
                    if rows[layer]["material"] != row["material"]:
                        ambiguous.add(layer)
                    continue
                rows[layer] = dict(row, projector=name, projector_slot=int(slot), evidence=reason)
        for layer in sorted(ambiguous):
            _LOG.warning("Ambiguous terrain material binding for layer %d", layer)
            del rows[layer]
        if not legacy and terrain.get("resource_overrides"):
            rows = _planet_materials(rows, terrain["resource_overrides"], game, filediver, root)
        if not rows:
            _LOG.warning("No terrain projector bindings available")
            return {}
        ids = {row[k] for row in rows.values() for k in ("albedo", "nar") if k in row}
        images = _textures(ids, game, filediver, root)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        _LOG.warning("Terrain resolution failed: %s", exc)
        return {}

    snow = None
    if (source is not None and str(scene.get("build")) == "25480438"
            and any(row.get("snow") for row in rows.values())):
        from snow_resources import resolve_snow
        confirmed = {v["projector"] for v in rows.values() if v["evidence"] in ("world", "loaded")}
        snow = resolve_snow(source, game, filediver, cache, confirmed=confirmed)
    result = {}
    for slot, row in rows.items():
        verified = not legacy and row["evidence"] in {"loaded", "world"} and not row["baked"]
        if row.get("snow"):
            try:
                maps = _snow_layer(row, snow, root) if snow and verified else None
            except (OSError, ValueError) as exc:
                _LOG.warning("Snow layer %d unavailable: %s", slot, exc)
                continue
            if not maps:
                continue
        elif row["albedo"] in images:
            maps = dict(albedo=images[row["albedo"]])
        else:
            continue
        result[slot] = dict(**maps, tiling=row["tiling"],
                            source=row["name"], material=row["material"],
                            projector=row["projector"], evidence=row["evidence"],
                            projector_slot=row["projector_slot"], shader_material_index=row.get("material_index"),
                            indexing="legacy_material_index" if legacy else "projector_slot",
                            verified=verified, tiling_verified=False, minimap=row["baked"])
        if row.get("nar") in images:
            result[slot]["nar"] = images[row["nar"]]
        if row.get("shading"):
            result[slot]["shading"] = row["shading"]
        if "original_material" in row:
            result[slot]["original_material"] = row["original_material"]
    return result
