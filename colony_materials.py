"""Resolve the eight-slot colony and city trim shaders from the local materials."""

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
_CITY = "content/env_super_earth/cities/materials/cities_base_001"
_LUTS = {_PROPS: "0x9d136aadc5cfad5e", _PROPS + "_decal": "0x9d136aadc5cfad5e",
         _BASE: "0xe23ee59528a8ec8d", _CITY: "0xe01bc6da4363fc85"}
_MAPS = {"texture_lut": "0x69ceb0142594d01d", "NAC": "0xc685c77325d7f596",
         "Detail_Data": "0x52b7dfa8854a8a4a", "surface_data_array": "0x97ee41341417ad13"}
_NAC = "colony_nac_" + _MAPS["NAC"] + ".png"
_NAC_SIZE = (2048, 8192)
_CITY_NAC = "0xefc703114bb487f5"
_CITY_NAC_SIZE = (1024, 4096)
_RUIN_MASK = "0xc3eade135b53a48f"
_SCRAP_HEAPS = {"0x8129ebed6765f2d5.unit", "0x82ec46e6ea6dedc6.unit",
                "0xa1487aefe56b125e.unit", "0xfe97176089102b9c.unit"}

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


def _required_nacs(path):
    # Search the GLB JSON only. The binary chunk can be much larger.
    with Path(path).open("rb") as src:
        header = src.read(20)
        if len(header) != 20 or header[:4] != b"glTF" or header[16:] != b"JSON":
            return
        length = struct.unpack_from("<I", header, 12)[0]
        body = src.read(min(length, 64 << 20))
        if any(name.encode() in body for name in (_MATERIAL, _BASE, _PROPS)):
            yield _MAPS["NAC"]
        if _CITY.encode() in body:
            yield _CITY_NAC


def _stage_nac(game, fd, cache, folder, resource):
    from terrain_materials import _run

    size = _CITY_NAC_SIZE if resource == _CITY_NAC else _NAC_SIZE
    source = cache / f"colony_nac_{resource}.png"
    if not source.is_file():
        with TemporaryDirectory(dir=cache) as tmp:
            out = Path(tmp)
            _run(game, fd, out, "texture", resource, "--texture-format", "png")
            files = list(out.rglob("*.png"))
            if len(files) != 1:
                raise ValueError(f"Missing trim NAC {resource}")
            with Image.open(files[0]) as im:
                if im.size != size or im.mode != "RGBA":
                    raise ValueError(f"Unexpected trim NAC layout for {resource}")
                im.verify()
            files[0].replace(source)
    shutil.copyfile(source, Path(folder) / source.name)


def prepare_colony(root, cfg, folder, resolved):
    """Stage the original NAC. Filediver GLB normal maps replace AO with Z."""
    from assets import _cache_version

    try:
        needed = set()
        for (kind, _), path in resolved.items():
            if kind == "unit":
                needed.update(_required_nacs(path))
                if len(needed) == 2:
                    break
        if not needed:
            return False
        game, fd = Path(cfg["game"]), Path(cfg["filediver"])
        cache = Path(root) / ".cache" / "colony" / _cache_version(game, fd)
        cache.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        logging.warning("Cannot prepare colony AO: %s", exc)
        return False
    ready = True
    for resource in sorted(needed):
        try:
            _stage_nac(game, fd, cache, folder, resource)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logging.warning("Original trim AO %s unavailable, using neutral occlusion: %s", resource, exc)
            ready = False
    return ready


def _material_rows(model, extra):
    name = extra.get("filediver_material_name")
    if not isinstance(name, str) or (name != _MATERIAL and name not in _LUTS):
        return None
    for key, resource in _MAPS.items():
        if key == "texture_lut":
            resource = _LUTS.get(name, resource)
        elif key == "NAC" and name == _CITY:
            resource = _CITY_NAC
        index = extra.get(key)
        if type(index) is not int or not 0 <= index < len(model.doc["textures"]):
            return None
        source = model.doc["textures"][index]["source"]
        if model.doc["images"][source].get("name") != resource:
            return None
    # Matching VS 0x5b377870 / PS 0x51d7439b. cb2[16].y and cb2[34].z
    # divide the projected UVs for surface and detail, respectively.
    surface, detail = (8, 8) if name == _CITY else (2, 4)
    if (extra.get("global_surface_tile") != [surface] or extra.get("global_detail_tile") != [detail]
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
    if extra == {"filediver_material_name": _RUIN_MASK}:
        # PS 0x8c6c2fd0 writes only saturate(1 - texture_map.r) to a scalar
        # target. The 10x10 mask grid and the visible rubble share one node.
        # Keep both primitives and slots, hiding just the mask in the color pass.
        roots = model.doc["scenes"][model.doc.get("scene", 0)]["nodes"]
        if (len(roots) != 1 or
                model.doc["nodes"][roots[0]].get("extras", {}).get("hash") not in _SCRAP_HEAPS or
                not any(m.get("extras", {}).get("filediver_material_name") == _MATERIAL
                        for m in model.doc["materials"])):
            return False
        from glb import write_png
        mask = write_png(np.zeros((1, 1, 4), dtype=np.uint8), Path(directory))
        rec.update(source="ruin_mask_helper", approximate=True, albedo=mask, masked=True, cutoff=.5)
        return True
    rows = _material_rows(model, extra)
    if rows is None:
        return False
    name = extra["filediver_material_name"]
    layered = name in _LUTS
    lut = model._read_image(extra["texture_lut"])
    # PS 0x51d7439b samples columns based on instance XY. All four trim
    # and prop columns are identical. Colony and city base palettes vary
    # in the first three and four rows respectively.
    first_fixed = {_BASE: 3, _CITY: 4}.get(name, 0)
    width = 32 if first_fixed else 4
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
    nac_id = _CITY_NAC if name == _CITY else _MAPS["NAC"]
    nac = directory / f"colony_nac_{nac_id}.png"
    original_ao = nac.is_file()
    if not original_ao:
        nac = directory / f"colony_no_ao_{nac_id}.png"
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
    if name == _CITY:
        maps["city_tiles"] = True
    if first_fixed:
        # Retain all columns for future instance selection. The preview
        # averages in linear space instead of assuming a specific colorway.
        maps["palette_selection"] = "column_mean"
    # The decal variant shares the same base layer. The second-UV decal,
    # scene-dependent weather and dirt are not reproduced.
    rec.update(source="colony_trim", approximate=True, albedo=palette, normal=str(nac), colony=maps)
    return True
