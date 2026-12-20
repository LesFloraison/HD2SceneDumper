"""Resolve planet environment components and cache unmodified weathering textures."""
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from arctic_weather import _BINDING, _NAMES
from assets import _cache_version
from environment_settings import _BINDINGS, _decode, _number, _vector
from terrain_materials import _pattern, _resource, _run

_FIELDS = (_BINDING[0], _BINDING[1], {
    **_BINDING[2],
    "weathering_grading_index": (0x7cebf6bb,),
    "dirt_power": (0x11a12d47,), "dirt_roughness": (0x333512a4,),
    "dirt_detailing": (0x4b0c985d,), "dirt_amount": (0xc3c28ad9,),
    "dirt_globalroughness": (0x67e2be55,), "dirt_color": (0xdfa6ceb0, 0xae93973b),
})
_ID = re.compile("0x[0-9a-f]{16}")
_ERRORS = (OSError, KeyError, AttributeError, TypeError, ValueError, subprocess.SubprocessError)


def static_component(key, binding, cfg):
    """Decode the same property IDs from a planet entity as from an F9 snapshot."""
    from generation_height import _extract
    if not isinstance(key, str) or not _ID.fullmatch(key):
        raise ValueError("Invalid shading environment ID")
    source = _extract({int(key, 16)}, "entity", cfg)[int(key, 16)]
    return decode_static_component(key, binding, source)


def decode_static_component(key, binding, source):
    """Decode one component from a Filediver entity, including tagged categories."""
    name, template, _ = binding
    category = ["shading_environment", template.rsplit("/", 1)[1]]
    rows = [c for info in json.loads(source[".json"])["infos"] for c in info["components"]
            if c.get("categories", [])[:2] == category]
    if len(rows) != 1:
        raise ValueError(f"Expected one {name} component in {key}")
    types = {"SettingType_U32": 1, "SettingType_F32": 2, "SettingType_String": 3, "SettingType_Vector": 4}
    props = []
    for k, item in rows[0]["data"].items():
        value = item["data"]
        kind = types.get(item["type"])
        if kind == 1:
            if value not in (0, 1):
                raise ValueError("Invalid boolean")
            value = bool(value)
        elif kind == 3:
            value = value.rstrip("\0")
        elif kind is None:
            continue
        # Filediver expands known thin hashes such as mktg_done to names.
        prop = k if re.fullmatch("0x[0-9a-fA-F]{8}", k) else _resource(k)[:10]
        props.append(dict(key=prop, type=kind, value=value))
    row, _ = _decode(dict(template=template, component_hash=_resource(name)[:10],
                          entity=0, properties=props), binding)
    return dict(row, entity=key)


def planet_entities(source, terrain, report):
    """Earlier independent snapshots only saved a grading ID for Arctic."""
    keys = {k: terrain[k] for k in ("asset_grading_entity", "weathering_entity") if terrain.get(k)}
    path = source / "independent.json"
    if len(keys) == 2 or not path.is_file():
        return keys
    from generation_config import GenerationConfig
    try:
        metadata = json.loads(path.read_bytes())
        if str(metadata["build"]) != "25480438" or metadata["sha256"]["terrain.json"] != (
                hashlib.sha256((source / "terrain.json").read_bytes()).hexdigest()):
            raise ValueError("Independent metadata does not match the terrain snapshot")
        fields = metadata["fields"]
        config = GenerationConfig(Path(__file__).resolve().parent / "build/independent-config/data")
        planet = config.planet(fields["planet_settings"])
        if planet.u32(8) != fields["planet_name_id"]:
            raise ValueError("Independent planet does not match generation fields")
        inferred = dict(asset_grading_entity=f"0x{planet.u64(0xb0):016x}",
                        weathering_entity=f"0x{planet.u64(0x360):016x}")
        if any(inferred[k] != v for k, v in keys.items()):
            raise ValueError("Conflicting independent planet entities")
        report["weathering_entity_source"] = "checked_independent_metadata"
        return inferred
    except _ERRORS as exc:
        report.setdefault("weathering_errors", {})["planet_entities"] = str(exc)
        return keys


def prepare_environment(source, cfg, report, generated):
    """Load static grading before ground blending. Never substitute a biome-wide tint."""
    env = report["environment"]
    components = env.setdefault("components", {})
    if generated:
        terrain = planet_entities(source, json.loads((source / "terrain.json").read_bytes()), report)
        for field, group, binding in (("asset_grading_entity", "asset_color_grading", _BINDINGS["asset_color_grading"]),
                                      ("weathering_entity", "weathering_resources", _FIELDS)):
            if not terrain.get(field):
                continue
            try:
                components[group] = [static_component(terrain[field], binding, cfg)]
                env[field] = terrain[field]
                env.setdefault("source", "planet_settings")
            except _ERRORS as exc:
                report.setdefault("weathering_errors", {})[group] = str(exc)
    else:
        path = source / "environment.json"
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_bytes())
            if data.get("status") != "ok" or data.get("version") != 1:
                return
            rows = [x for x in data["components"] if x["template"] == _FIELDS[1]]
            if len(rows) == 1 and not rows[0].get("skipped_properties"):
                components["weathering_resources"] = [_decode(rows[0], _FIELDS)[0]]
        except _ERRORS as exc:
            report.setdefault("weathering_errors", {})["weathering_resources"] = str(exc)


def _valid(path):
    try:
        with Image.open(path) as im:
            if im.format != "PNG" or im.mode not in ("L", "RGB", "RGBA") or min(im.size) < 4:
                return False
            im.verify()
        return True
    except (OSError, SyntaxError, ValueError):
        return False


def texture_files(requested, cfg, cache, report):
    """PNG import keeps raw RGBA channels (GLB normal conversion would destroy NAR)."""
    requested = {x for x in requested if isinstance(x, str) and _ID.fullmatch(x)}
    if not requested:
        return {}
    images = {}
    try:
        game, fd = (Path(cfg[k]).resolve() for k in ("game", "filediver"))
        root = Path(cache).resolve() / _cache_version(game, fd) / "weathering-v2"
        root.mkdir(exist_ok=True, parents=True)
        images = {x: str(root / (x + ".png")) for x in requested if _valid(root / (x + ".png"))}
        pending = sorted(requested - images.keys())
        for start in range(0, len(pending), 128):
            batch = pending[start:start+128]
            with TemporaryDirectory(dir=root) as tmp:
                out = Path(tmp)
                _run(game, fd, out, "texture", _pattern(batch), "--texture-format", "png")
                for file in out.rglob("*.png"):
                    key = _resource(file.relative_to(out).with_suffix("").as_posix())
                    if key in batch and _valid(file):
                        dest = root / (key + ".png")
                        file.replace(dest)
                        images[key] = str(dest)
    except _ERRORS as exc:
        logging.warning("Weathering textures unavailable: %s", exc)
        report.setdefault("weathering_errors", {})["textures"] = str(exc)
    if requested - images.keys():
        report.setdefault("weathering_missing_textures", []).extend(sorted(requested - images.keys()))
    return images


def environment_resources(report, overrides, cfg, cache):
    components = report["environment"].get("components", {})
    values = {}
    lighting = components.get("global_lighting", [])
    if len(lighting) == 1:
        wet = lighting[0]["values"].get("material_wetness")
        if _number(wet) and 0 <= wet <= 1:
            values["material_wetness"] = wet
    rows = components.get("weathering_resources", [])
    if len(rows) != 1:
        return values
    data = rows[0]["values"]
    refs = {}
    for k, v in data.items():
        if k in _NAMES:
            if isinstance(v, str) and v and "dummy" not in v.lower():
                h = _resource(v)
                refs[k] = overrides.get(h, h)
        elif k == "dirt_color":
            if _vector(v, 4) and 0 <= min(v) <= max(v) <= 16:
                values[k] = v[:3]
        elif _number(v) and 0 <= v <= 32:
            values[k] = v
    files = texture_files(refs.values(), cfg, cache, report)
    if values.get("weathering_tile"):
        values.update({name: files[h] for name, h in refs.items() if h in files})
    report["weathering_environment"] = dict(entity=rows[0]["entity"], textures=refs,
                                             available=sorted(files), wetness=values.get("material_wetness"))
    if all(data.get(k) == name for k, name in _NAMES.items()):
        report["arctic_weathering"] = dict(**rows[0], approximate=True, rock_zone_snow_weight="unavailable")
    return values
