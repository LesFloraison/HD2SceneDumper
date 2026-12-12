"""Estimate the green channel of generated_zone_material_input for Arctic rocks."""
from collections import Counter
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image, ImageFilter
import water_surface as zones


# Build 25480438 runtime palette IDs -> Filediver v0.7.74 ZoneData IDs.
_BINDINGS = {31: (29, .90), 35: (33, .90), 36: (34, .90), 37: (35, .95)}


def _snow_weight(row):
    # ZoneSettings at 0x20 contains ShaderProperties and a nested property list.
    weights = []
    for group in zones._array(row, 0x20, 24):
        for offset in zones._array(row, group + 8, 28):
            key, value = struct.unpack_from("<If", row, offset)
            if key == 0xe46c595a:
                weights.append(value)
    if len(weights) != 1:
        raise ValueError("Missing or ambiguous snow_weight")
    return weights[0]


def _raster(grid, weights, pad):
    # Average all packed samples inside each 4 m pixel. Outside the generated
    # rectangle slot zero is an initialization value, not a snow binding.
    n = len(grid)
    result = np.empty((512, 512), np.float32)
    stride = n // 512
    lookup = np.asarray(weights, np.float32)
    for y in range(0, n, 32 * stride):
        block = grid[y:y+32*stride]
        a = ((block >> 12) & 31).astype(np.int16)
        b = ((block >> 7) & 31).astype(np.int16)
        if (a + b > 31).any():
            raise ValueError("Invalid zone coefficients")
        data = np.zeros(block.shape, np.float32)
        for shift, weight in ((27, a), (22, b), (17, 31-a-b)):
            slot = (block >> shift) & 31
            if ((slot >= len(lookup)) & (weight != 0)).any():
                raise ValueError("Unknown zone slot")
            data += lookup[slot.clip(max=len(lookup)-1)] * weight
        data[:, :pad] = data[:, n-pad:] = 0
        data[np.arange(y, y+len(block)) < pad] = 0
        data[np.arange(y, y+len(block)) >= n-pad] = 0
        result[y//stride:y//stride+32] = data.reshape(32, stride, 512, stride).mean((1, 3)) / 31
    # Approximate the game's separable filter. Mip 1 is sampled in the material.
    return Image.fromarray(np.rint(result * 255 + 1e-4).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(1)).convert("RGB")


def prepare_snow_zone(source, folder, cfg, report):
    """Require agreement between the palette, stamps and local ZoneData."""
    source = Path(source)
    try:
        terrain = json.loads((source / "terrain.json").read_bytes())
        palette = terrain["zone_palette"]
        required = {"arctic_planet_generic_projector", "arctic_planet_specific_projector"}
        if (len(palette) != 4 or set(palette) != set(_BINDINGS)
                or not required.issubset(terrain["projectors"]) or terrain["levels_complete"] is not True
                or (terrain["row_zero"], terrain["extent_m"]) != ("+Y", 2048)
                or terrain["zone_width"] != 4096 or terrain["zone_height"] != 4096
                or str(json.loads((source / "scene.json").read_bytes())["build"]) != "25480438"):
            return None
        grid = np.memmap(source / "zone.u32", "<u4", mode="r").reshape(4096, 4096)
        active = grid != 0x1f07f
        rows = np.flatnonzero(active.any(1))
        if not len(rows) or not np.array_equal(rows, np.flatnonzero(active.any(0))):
            return None
        pad = int(rows[0])
        if not pad or rows[-1] != 4095-pad:
            return None
        fd = cfg["filediver"]
        levels = json.loads((source / "stamps.json").read_bytes())["levels"]
        catalog = zones._catalog(fd)
        match = zones._match(catalog, Counter(int(row["hash"], 16) for row in levels))
        if match["status"] != "ok" or not match["regions"] or not match["distinguishing_stamps"]:
            return None
        for region in match["regions"]:
            local = catalog[int(match["vista_hash"], 16), region][3]
            slots = zones._zone_anchors(local, levels, grid, pad, len(palette))
            if not region.startswith("region_arctic_") or not slots or any(
                    slots[i]["zone_data_id"] != _BINDINGS[z][0] for i, z in enumerate(palette)):
                return None
        rows, _ = zones._blocks(zones._tables(fd)[1][4:], zones._ZONE)
        weights = []
        for z in palette:
            idx, expected = _BINDINGS[z]
            if _snow_weight(rows[idx-1]) != np.float32(expected):
                return None
            weights.append(expected)
        image = _raster(grid, weights, pad)
        path = Path(folder).resolve() / "snow_zone.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path)
        report["snow_zone"] = dict(inferred=True, target="generated_zone_material_input.g",
            source="zone.u32 and stamp-verified ZoneData.snow_weight", size=512,
            runtime_palette=palette, zone_data_ids=[_BINDINGS[z][0] for z in palette],
            snow_weights=weights, clear_border_pixels=pad,
            limitations="GPU stamp opacity and vertex colors unavailable. Approximate blur.")
        return str(path)
    except (*zones._READ_ERRORS, IndexError, AttributeError):
        return None
