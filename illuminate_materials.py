"""Static terms of the five-layer Illuminate props shader."""

import logging
import math
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from glb import write_png


# Resource links verified for PS 0x4c37cea5 and emissive PS 0x00941364.
# Unrelated array materials need not share this blending or packing.
_ROOT = "content/env_illuminate/"
_LINKS = {
    # normal/AO/metallic, blend mask, emission mask
    "gameplay/materials/m_il_turret_01": ("0x2905ec35a6188be6", "0x5af9072fe531aebf", "0x9eb4c1e236ef41c2"),
    "gameplay/materials/m_il_teslatower": ("0xbe46efd860144e6a", "0xb047e690e9c5a5c2", "0x38e556ff63203fdb"),
    "props/materials/m_il_signpole": ("0xaadf5648bad5bce7", "0xc9ea1fe27cefc06b", "0xa09035477ceb726b"),
    "props/materials/m_il_container_02": ("0xad6ad8d7ba614458", "0x238090576ca8e8b7", "0x459507cfcb3800ab"),
    "props/materials/m_il_container_01": ("0xd26e608095cebd65", "0xec7ce7375f37a061", "0x059b89e5f55e43b7"),
    "props/materials/m_il_walkway_01": ("0x0f3d683d1bef4df5", "0x1cd779086d07f048", "0xf37a4e756300ab32"),
    "props/materials/m_il_mobile_cover": ("0x019c6928674ee632", "0x3fe7a2dcfa2bbc37", "0x78251dfef2ebfd7a"),
    "props/materials/m_il_canister": ("0x64b826cdf8b84756", "0x526ef01eeb9d160c", "0x1578c6f14c7ea621"),
}
_ALBEDO = "0x29fcad8a01135c7e"
_NORMAL = "0xcea2060b662fa45d"
_TURRET = "0x79fefaa140ef3fe4"


def _original(folder, resource):
    return Path(folder) / f"il_surface_{resource}.png"


def _requested(path):
    with Path(path).open("rb") as f:
        header = f.read(20)
        if len(header) != 20 or header[:4] != b"glTF" or header[16:] != b"JSON":
            return
        size = struct.unpack_from("<I", header, 12)[0]
        data = f.read(min(size, 64 << 20))
    if _ALBEDO.encode() in data:
        for name, (resource, _, _) in _LINKS.items():
            if (_ROOT + name).encode() in data and resource.encode() in data:
                yield resource


def prepare_illuminate(root, cfg, folder, resolved):
    """Fetch original packed maps in one batch. GLB normal maps overwrite B with Z."""
    from assets import _cache_version
    from terrain_materials import _run, _pattern, _resource

    try:
        resources = {k for (kind, _), path in resolved.items() if kind == "unit" for k in _requested(path)}
        if not resources:
            return False
        game, fd = Path(cfg["game"]), Path(cfg["filediver"])
        cache = Path(root) / ".cache" / "illuminate" / _cache_version(game, fd)
        cache.mkdir(parents=True, exist_ok=True)
        missing = {k for k in resources if not _original(cache, k).is_file()}
        if missing:
            with TemporaryDirectory(dir=cache) as tmp:
                out = Path(tmp)
                _run(game, fd, out, "texture", _pattern(missing), "--texture-format", "png")
                for path in out.rglob("*.png"):
                    key = _resource(path.relative_to(out).with_suffix("").as_posix())
                    if key in missing:
                        with Image.open(path) as im:
                            if im.mode != "RGBA" or im.size not in ((1024, 1024), (2048, 2048)):
                                continue
                            im.verify()
                        path.replace(_original(cache, key))
        ready = True
        for key in resources:
            src = _original(cache, key)
            if src.is_file():
                shutil.copyfile(src, _original(folder, key))
            else:
                logging.warning("Illuminate AO %s unavailable, using neutral base occlusion", key)
                ready = False
        return ready
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logging.warning("Cannot prepare Illuminate AO: %s", exc)
        return False


def _layers(pixels, directory):
    # Filediver stores five DDS slices stacked vertically. Separate textures
    # preserve wrap and mip filtering at each edge of the repeated tiles.
    if pixels.shape != (5120, 1024, 4) or pixels.dtype != np.uint8:
        raise ValueError("Unsupported Illuminate array")
    return [write_png(layer, directory) for layer in np.split(pixels, 5)]


def apply_illuminate(model, rec, extra, directory):
    name = extra.get("filediver_material_name", "")
    if not isinstance(name, str) or not name.startswith(_ROOT) or rec.get("source") != "constant":
        return False
    short = name[len(_ROOT):]
    if short not in _LINKS:
        return False
    try:
        def texture_id(key):
            idx = extra[key]
            if type(idx) is not int or idx < 0:
                raise ValueError("Invalid Illuminate texture")
            texture = model.doc["textures"][idx]
            return model.doc["images"][texture["source"]]["name"]

        resources = _LINKS[short]
        if (tuple(texture_id(k) for k in ("normal_map", "mask", "emissive")) != resources
                or texture_id("albedo_array") != _ALBEDO
                or texture_id("normal_array") != (_TURRET if short.endswith("turret_01") else _NORMAL)):
            return False
        tile, size, gradient, power, speed = (extra[k][0] for k in
            ("surface_tiling", "wave_size", "wave_gradient", "emissive_power", "wave_speed"))
        rgb = extra["emissive_color"]
        if (len(rgb) != 3 or not all(math.isfinite(x) for x in (tile, size, gradient, power, speed, *rgb))
                or min(tile, size) <= 0 or min(gradient, power, *rgb) < 0
                or (power and (extra["LocalSpace_direction"] != [0, 0, 1]
                               or extra["switch_UVspace_LocalSpace"] != [1]))):
            return False
        path = _original(directory, resources[0])
        original = path.is_file()
        base = str(path) if original else model.texture(extra["normal_map"], directory)
        mask = model.texture(extra["mask"], directory)
        with Image.open(base) as b, Image.open(mask) as m:
            if b.mode != "RGBA" or m.mode != "RGBA" or b.size != m.size:
                return False
        colors = _layers(model._read_image(extra["albedo_array"]), directory)
        normals = _layers(model._read_image(extra["normal_array"]), directory)
        data = dict(il_mask=mask, base=base, original_ao=original, colors=colors, normals=normals,
                    emission=model.texture(extra["emissive"], directory), radiance=[c * power for c in rgb],
                    tiling_size_gradient=[tile, size, gradient], wave_speed=speed,
                    instance_seed_captured=False, wave_time_captured=False, weather_applied=False)
        rec.update(albedo=colors[0], source="illuminate_array", approximate=True, illuminate=data)
        return True
    except (ValueError, KeyError, TypeError, IndexError, OSError, OverflowError) as exc:
        logging.warning("Unsupported Illuminate material %s: %s", name, exc)
        return False
