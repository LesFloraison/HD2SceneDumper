"""Read live or static snow bindings and split the four full-resolution PNRB slices."""

import json
import logging
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from assets import _cache_version
from environment_settings import _CORE, _decode, _number, _vector
from terrain_materials import _pattern, _resource, _run


# Local 25480438 shading_environment_mapping resources, indexed by shader name.
_CONTROL = ("Snow Control", _CORE + "snow_control", {
    "snow_roughness": (0x53bc3379,),
    "snow_subsurface_wrap": (0x658c897d,),
    "snow_glint_roughness": (0x5b1a6511,),
    "snow_specular": (0x13d275fb,),
    "snow_subsurface_thickness": (0xf19237d6,),
    "snow_glint_size": (0xab5e95d0,),
    "snow_glint_intensity": (0xdc3ee79e,),
    "snow_subsurface_diffusion": (0xdb84d0ba,),
    "snow_subsurface_color": (0xee1e0913, 0x9f2b5098),
    "snow_glint_amount": (0xfa38e01b,),
    "snow_base_color": (0xd2887768, 0xa3bd2ee3),
    "snow_fuzz_color": (0x534e0545, 0x227b5cce),
    "snow_subsurface_intensity": (0x3372ca97,),
})
_RESOURCES = ("Snow Resources", _CORE + "snow_resources", {
    "snow_pnrb_array": (0x165e6210,), "snow_glints_tiler": (0xcd13232f,),
})
_PNRB = "content/env_shared_arctic/assets/textures/snow_pnrb_array"
_GLINTS = "content/art_shared/textures/glitter_tiler"


def _bindings(environment):
    if environment.get("status") != "ok" or environment.get("version") != 1:
        return None
    groups = []
    for binding in (_CONTROL, _RESOURCES):
        rows = [c for c in environment["components"] if c["template"] == binding[1]]
        if len(rows) != 1 or rows[0].get("skipped_properties"):
            return None
        row, _ = _decode(rows[0], binding)
        if row["values"].keys() != binding[2].keys():
            return None
        groups.append(row)
    control, resources = groups
    if resources["values"] != dict(snow_pnrb_array=_PNRB, snow_glints_tiler=_GLINTS):
        return None
    # c_snow declares float3 colors. The paired CPU scalars are retained
    # independently, without applying an unverified intensity transform.
    shader = {}
    for name, value in control["values"].items():
        if name.endswith("_color"):
            if not _vector(value, 4) or not 0 <= min(value[:3]) <= max(value[:3]) <= 1:
                return None
            shader[name] = value[:3]
        elif _number(value) and 0 <= value <= 16:
            shader[name] = value
        else:
            return None
    settings = {p["key"]: p["value"] for c in environment["components"]
                if c["template"] == _CONTROL[1] for p in c["properties"]}
    return dict(shader=shader, settings=settings, texture=_PNRB,
                control_entity=control["entity"], resource_entity=resources["entity"])


def _images(game, fd, folder):
    layers = [folder / f"snow_pnrb_{i}.png" for i in range(4)]
    glints = folder / "snow_glints.png"
    if not all(f.is_file() for f in [*layers, glints]):
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            out = Path(tmp)
            _run(game, fd, out, "texture", _pattern({_PNRB, _GLINTS}), "--texture-format", "png")
            # Filediver vertically stacks all slices. Pillow's default DDS
            # reader would silently keep only slice zero.
            with Image.open(out / (_PNRB + ".png")) as im:
                if im.size != (2048, 8192) or im.mode != "RGBA":
                    raise ValueError("Unsupported snow PNRB array")
                for i, target in enumerate(layers):
                    im.crop((0, i*2048, 2048, (i+1)*2048)).save(out / target.name, compress_level=1)
            glitter = out / (_GLINTS + ".png")
            with Image.open(glitter) as im:
                if im.size != (256, 256) or im.mode not in ("RGB", "RGBA"):
                    raise ValueError("Unsupported snow glint tile")
                im.verify()
            for target in layers:
                (out / target.name).replace(target)
            glitter.replace(glints)
    return dict(pnrb=list(map(str, layers)), glints=str(glints))


def _static_bindings(grading, game, fd):
    """Resolve the planet grading asset and the full-resolution snow texture set."""
    from generation_height import _extract
    from stingray_hash import id_string64
    resources = id_string64("content/art_shared/shading_environments/snow_resources_fullres")
    keys = (int(grading, 16), resources)
    data = _extract(set(keys), "entity", dict(game=game, filediver=fd))
    components = []
    types = {"SettingType_F32": 2, "SettingType_String": 3, "SettingType_Vector": 4}
    for key, (name, template, _) in zip(keys, (_CONTROL, _RESOURCES), strict=True):
        infos = json.loads(data[key][".json"])["infos"]
        matches = [(i, c["data"]) for info in infos for i, c in enumerate(info["components"])
                   if c.get("categories") == ["shading_environment", template.rsplit("/", 1)[1]]
                   and name in c["thin_hashes"]]
        if len(matches) != 1:
            raise ValueError(f"Expected one {name} in entity {key:016x}")
        index, properties = matches[0]
        props = []
        for p, item in properties.items():
            kind, value = types[item["type"]], item["data"]
            if kind == 3:
                value = value.rstrip("\0")
            props.append(dict(key=p, type=kind, value=value))
        components.append(dict(entity=index, component_hash=_resource(name)[:10],
                               template=template, properties=props))
    snow = _bindings(dict(version=1, status="ok", components=components))
    if snow:
        # Record source asset hashes. A generated scene has no runtime entity IDs.
        snow.update(control_entity=grading, resource_entity=f"0x{resources:016x}")
    return snow


def _snow_biome(terrain, confirmed=()):
    # Snow Control can be present in a non-snow environment. A grading
    # entity alone is likewise insufficient evidence for a PNRB binding.
    biome = terrain.get("biome")
    if biome:
        return biome in ("arctic", "arctic_coldrocky", "cyberstan")
    for group in ("_planet_specific_projector", "_planet_generic_projector"):
        for rows in (terrain.get("projector_overrides", []), confirmed, terrain.get("projectors", [])):
            planets = [p for p in rows if isinstance(p, str) and p.endswith(group)]
            if planets:
                return all(p.startswith(("arctic_planet_", "arctic_coldrocky_planet_")) for p in planets)
    return False


def resolve_snow(source, game, fd, cache, *, confirmed=()):
    """Resolve either a live environment or the independent planet configuration."""
    try:
        snapshot = Path(source) / "terrain.json"
        terrain = json.loads(snapshot.read_bytes()) if snapshot.is_file() else {}
        if not _snow_biome(terrain, confirmed):
            return None
        path = Path(source) / "environment.json"
        if path.is_file():
            snow = _bindings(json.loads(path.read_bytes()))
        else:
            grading = terrain.get("asset_grading_entity")
            if not grading and (Path(source) / "independent.json").is_file():
                from weathering_environment import planet_entities
                grading = planet_entities(Path(source), terrain, {}).get("asset_grading_entity")
            if not grading:
                return None
            snow = _static_bindings(grading, game, fd)
        if not snow:
            return None
        game, fd = Path(game).resolve(), Path(fd).resolve()
        folder = Path(cache).resolve() / _cache_version(game, fd) / "snow"
        snow.update(_images(game, fd, folder))
        return snow
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as exc:
        logging.warning("Snow resource bindings unavailable: %s", exc)
        return None
