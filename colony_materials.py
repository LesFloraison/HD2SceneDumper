"""Resolve the eight-slot colony trim shader without treating its LUT as UV art."""

from __future__ import annotations

import logging
import math
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image


_MATERIAL = "0xf2bf294bd4631250"
_BUILDINGS = "content/env_super_earth/colonies/buildings/materials/"
_PROPS = _BUILDINGS + "colonies_props_01"
_BASE = _BUILDINGS + "colonies_base_01"
_LUTS = {_PROPS: "0x9d136aadc5cfad5e", _PROPS + "_decal": "0x9d136aadc5cfad5e",
         _BASE: "0xe23ee59528a8ec8d"}
_MAPS = {"texture_lut": "0x69ceb0142594d01d", "NAC": "0xc685c77325d7f596",
         "Detail_Data": "0x52b7dfa8854a8a4a", "surface_data_array": "0x97ee41341417ad13"}
_NAC = "colony_nac_" + _MAPS["NAC"] + ".png"
_NAC_SIZE = (2048, 8192)

# Static constants compiled into ColonyProjection.inl. Reject a material with
# different settings (including an override with the same resource ID).
# Columns: roughness, metallic, tile, surface index, surface normal/value/
# roughness, wear/cavity/edge, four-channel roughness build-up.
_ROWS = (
    (.50, 0, 1,     2, .25, .1,   .35,  .25, -.5, .5,  .1,  -.1,     0,     .25),
    (.50, 0, 1,     2, .25, .1,   .35,  .5,  -.5, 1,   .1,  -.1,     0,     .25),
    (.52, 0, .5,    2, 1,   .2,   .15,  .5,  -1,  1,  -.25,  0,      .25,  -.25),
    (.38, 0, 1.754, 2, .25, .1,   .1,  -1,   -1,  .5,  .08,  .0574,  .1115, .215),
    (.37, 0, 1.25,  2, .25, .025, .01, -.75, -1,  1,   0,    .0109,  .055,  .16),
    (.29, 0, 2.75,  0, 0,   .05,  0,    1,   -1,  1,   0,    .045,   0,     .075),
    (.36, 1, 2,     2, .5,  0,    .15,  .5,   0,  1,   0,    0,      .25,  -.25),
    (.26, 0, 2,     0, 1,   0,    0,    .5,   0,  0,   .2,   0,      0,     .15),
)


def _uses_colony(path):
    # Search the GLB JSON only. The binary chunk can be much larger.
    with Path(path).open("rb") as src:
        header = src.read(20)
        if len(header) != 20 or header[:4] != b"glTF" or header[16:] != b"JSON":
            return False
        length = struct.unpack_from("<I", header, 12)[0]
        body = src.read(min(length, 64 << 20))
        return any(name.encode() in body for name in (_MATERIAL, *_LUTS))


def prepare_colony(root, cfg, folder, resolved):
    """Stage the original NAC. Filediver GLB normal maps replace AO with Z."""
    from assets import _cache_version
    from terrain_materials import _run

    try:
        if not any(_uses_colony(path) for (kind, _), path in resolved.items() if kind == "unit"):
            return False
        game, fd = Path(cfg["game"]), Path(cfg["filediver"])
        cache = Path(root) / ".cache" / "colony" / _cache_version(game, fd)
        cache.mkdir(parents=True, exist_ok=True)
        source = cache / _NAC
        if not source.is_file():
            with TemporaryDirectory(dir=cache) as tmp:
                out = Path(tmp)
                _run(game, fd, out, "texture", _MAPS["NAC"], "--texture-format", "png")
                files = list(out.rglob("*.png"))
                if len(files) != 1:
                    raise ValueError("Missing colonies_trim_nac texture")
                with Image.open(files[0]) as im:
                    if im.size != _NAC_SIZE or im.mode != "RGBA":
                        raise ValueError("Unexpected colonies_trim_nac texture layout")
                    im.verify()
                files[0].replace(source)
        shutil.copyfile(source, Path(folder) / _NAC)
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logging.warning("Original colony AO unavailable, using neutral occlusion: %s", exc)
        return False


def _material_rows(model, extra):
    name = extra.get("filediver_material_name")
    if not isinstance(name, str) or (name != _MATERIAL and name not in _LUTS):
        return None
    for key, resource in _MAPS.items():
        if key == "texture_lut":
            resource = _LUTS.get(name, resource)
        index = extra.get(key)
        if type(index) is not int or not 0 <= index < len(model.doc["textures"]):
            return None
        source = model.doc["textures"][index]["source"]
        if model.doc["images"][source].get("name") != resource:
            return None
    if (extra.get("global_surface_tile") != [2] or extra.get("global_detail_tile") != [4]
            or extra.get("wear_multiply") != [0] or extra.get("wear_shift") != [0]):
        return None
    rows = []
    for i, expected in enumerate(_ROWS, 1):
        prefix = f"material_{i}_"
        keys = (prefix + "roughness_base", prefix + "metallic", f"material_{i:02}_tile_multiplier",
                prefix + "surface", prefix + "surface_normal", prefix + "surface_value",
                prefix + "surface_roughness", prefix + "wear_cavity_edge", prefix + "roughness_build_up")
        values = [extra.get(key) for key in keys]
        if any(not isinstance(v, list) or len(v) != size
               for v, size in zip(values, (1, 1, 1, 1, 1, 1, 1, 3, 4))):
            return None
        row = [x for v in values for x in v]
        if any(type(x) not in (float, int) or not math.isfinite(x) for x in row):
            return None
        if row[3] not in (0, 1, 2) or (name == _MATERIAL and tuple(row) != expected):
            return None
        rows.append(row)
    return rows


def apply_colony(model, rec, extra, directory):
    """Attach the verified projection inputs, leaving unrelated materials alone."""
    if "albedo" in rec:
        return False
    rows = _material_rows(model, extra)
    if rows is None:
        return False
    name = extra["filediver_material_name"]
    layered = name in _LUTS
    lut = model._read_image(extra["texture_lut"])
    # PS 0x51d7439b samples columns based on instance XY. All four trim
    # and prop columns are identical. The base palette varies in rows 0..2.
    width = 32 if name == _BASE else 4
    first_fixed = 3 if name == _BASE else 0
    if lut.shape not in ((8, width, 3), (8, width, 4)) or not np.all(
            lut[first_fixed:] == lut[first_fixed:, :1]):
        return False
    directory = Path(directory)
    # Filediver vertically stacks array slices. The legacy trim uses only
    # surface 2 (slice 1), while the other variants also use surface 1.
    surface = directory / ("colony_surface_" + _MAPS["surface_data_array"] + "_1.png")
    surface0 = directory / ("colony_surface_" + _MAPS["surface_data_array"] + "_0.png")
    if not surface.is_file() or (layered and not surface0.is_file()):
        stack = model._read_image(extra["surface_data_array"])
        if stack.ndim != 3 or stack.shape[2] != 4 or stack.shape[0] != 2 * stack.shape[1]:
            return False
        if not surface.is_file():
            Image.fromarray(stack[stack.shape[1]:]).save(surface, compress_level=1)
        if layered and not surface0.is_file():
            Image.fromarray(stack[:stack.shape[1]]).save(surface0, compress_level=1)
    nac = directory / _NAC
    original_ao = nac.is_file()
    if not original_ao:
        nac = directory / ("colony_no_ao_" + _MAPS["NAC"] + ".png")
        if not nac.is_file():
            data = model._read_image(extra["NAC"]).copy()
            if data.ndim != 3 or data.shape[2] != 4:
                return False
            data[:, :, 2] = 255
            Image.fromarray(data).save(nac, compress_level=1)
    palette = model.texture(extra["texture_lut"], directory)
    maps = dict(lut=palette, nac=str(nac), detail=model.texture(extra["Detail_Data"], directory),
                surface=str(surface), original_ao=original_ao)
    if layered:
        maps.update(rows=rows, surface0=str(surface0))
    if name == _BASE:
        # Retain all columns for future instance selection. The preview
        # averages in linear space instead of assuming a specific colorway.
        maps["palette_selection"] = "column_mean"
    # The decal variant shares the same base layer. The second-UV decal,
    # scene-dependent weather and dirt are not reproduced.
    rec.update(source="colony_trim", approximate=True, albedo=palette, normal=str(nac), colony=maps)
    return True
