"""Resolve the green channel of generated_zone_material_input for weathering."""
from collections import Counter
import hashlib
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
        if pad:
            data[:, :pad] = data[:, n-pad:] = 0
        data[np.arange(y, y+len(block)) < pad] = 0
        data[np.arange(y, y+len(block)) >= n-pad] = 0
        result[y//stride:y//stride+32] = data.reshape(32, stride, 512, stride).mean((1, 3)) / 31
    # Approximate the game's separable filter. Mip 1 is sampled in the material.
    return Image.fromarray(np.rint(result * 255 + 1e-4).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(1)).convert("RGB")


def _zone_material(row):
    """Constant-zone PS 41c9f0a8 has zero-valued defaults for omitted properties."""
    groups = list(zones._array(row, 0x20, 24))
    if not groups:
        return 0., "no_zone_draw"
    if len(groups) != 1:
        raise ValueError("layered zone material input")
    program = struct.unpack_from("<Q", row, groups[0])[0]
    if program == 0x41c9f0a8db032eac:
        keys = (0xe46c595a,)
    elif program == 0xd647c5d2324ffa47:
        # Route PS 1 interpolates snow_weight_1 and snow_weight_2 into G.
        # Both defaults are zero in the parent material. Unequal endpoints
        # need the actual generated_route_distance, not a biome-wide scalar.
        keys = (0xa6eacaa5, 0x23f28b3e)
    else:
        raise ValueError("unsupported zone program")
    values = {}
    for off in zones._array(row, groups[0]+8, 28):
        key, value = struct.unpack_from("<If", row, off)
        if key in keys:
            if key in values or not 0 <= value <= 1:
                raise ValueError("invalid zone material coefficient")
            values[key] = value
    if not values:
        return 0., "shader_default"
    weights = {values.get(k, 0.) for k in keys}
    if len(weights) != 1:
        raise ValueError("zone requires route distance")
    return weights.pop(), "snow_weight" if len(keys) == 1 else "equal_route_endpoints"


def _matching_zones(local, levels, grid, pad, count):
    """Associate unique stamp IDs on unmixed samples with each palette slot.

    A zero-weight zone can have just one exclusive stamp. Permit that case
    only when all other slots have independent corroboration.
    """
    n = len(grid)
    found = {}
    for zone, (_, refs) in local.items():
        exclusive = refs - set().union(*(r for k, (_, r) in local.items() if k != zone))
        slots, types = set(), set()
        for item in levels:
            key = int(item["hash"], 16)
            if key not in exclusive:
                continue
            x, y = item["pose"][12:14]
            i, j = round((.5-y/2048)*(n-1)), round((.5+x/2048)*(n-1))
            if not (pad <= i < n-pad and pad <= j < n-pad):
                continue
            word = int(grid[i, j])
            a, b = (word >> 12) & 31, (word >> 7) & 31
            for shift, weight in ((27, a), (22, b), (17, 31-a-b)):
                if weight == 31:
                    slots.add((word >> shift) & 31)
                    types.add(key)
        if not slots:
            continue
        if len(slots) != 1 or next(iter(slots)) in found:
            raise ValueError("conflicting zone anchors")
        found[slots.pop()] = zone, len(types)
    if set(found) != set(range(count)):
        raise ValueError("incomplete zone anchors")
    return [found[i] for i in range(count)]


def infer_zone(source, folder, cfg, terrain, info):
    """Use generated one-based indices directly and bind live palettes by stamps."""
    source = Path(source)
    palette = terrain["zone_palette"]
    if (not 1 <= len(palette) <= 32 or len(set(palette)) != len(palette)
            or terrain["row_zero"] != "+Y" or terrain["extent_m"] != 2048
            or terrain["zone_width"] != 4096 or terrain["zone_height"] != 4096
            or (source / "zone.u32").stat().st_size != 4096**2 * 4):
        raise ValueError("unsupported zone grid")
    grid = np.memmap(source / "zone.u32", "<u4", mode="r").reshape(4096, 4096)
    active = grid != 0x1f07f
    rows = np.flatnonzero(active.any(1))
    if not len(rows) or not np.array_equal(rows, np.flatnonzero(active.any(0))):
        raise ValueError("unknown active zone bounds")
    pad = int(rows[0])
    if rows[-1] != 4095-pad:
        raise ValueError("asymmetric zone bounds")
    # The archived Filediver table has 88 records. The current build has
    # 90, so never index the archive with the current build's palette.
    root = Path(cfg.get("independent_config", Path(__file__).resolve().parent/"build/independent-config"))
    table = "data/generated_zone_data.dl_bin"
    anchors = None
    if (root/"inputs.json").is_file() and (root/table).is_file():
        manifest = json.loads((root/"inputs.json").read_bytes())
        raw = (root/table).read_bytes()
        if str(manifest["build"]) != "25480438" or hashlib.sha256(raw).hexdigest() != manifest["sha256"][table]:
            raise ValueError("zone table build or checksum mismatch")
        records, _ = zones._blocks(raw[4:], zones._ZONE)
        ids = palette
        info.update(source="generated_zone_data", sha256=manifest["sha256"][table])
    elif terrain.get("scatter_source") == "independent_pcg_and_authored_prefabs":
        raise ValueError("missing current ZoneData")
    else:
        fd = Path(cfg["filediver"])
        records, _ = zones._blocks(zones._tables(fd)[1][4:], zones._ZONE)
        levels = json.loads((source/"stamps.json").read_bytes())["levels"]
        catalog = zones._catalog(fd)
        match = zones._match(catalog, Counter(int(s["hash"], 16) for s in levels))
        if (match["status"] != "ok" or not match.get("distinguishing_stamps")
                or len(match["regions"]) != 1 or terrain.get("levels_complete") is not True):
            raise ValueError("ambiguous capture region")
        region = match["regions"][0]
        local = catalog[int(match["vista_hash"], 16), region][3]
        mapped = _matching_zones(local, levels, grid, pad, len(palette))
        ids, anchors = map(list, zip(*mapped))
        info.update(source="stamp_anchors", region=region, stamp_types=anchors)
    if not all(type(i) is int and 1 <= i <= len(records) for i in ids):
        raise ValueError("zone index outside the static table")
    info.update(zone_data_ids=ids, palette=palette)
    weights, origin = map(list, zip(*(_zone_material(records[i-1]) for i in ids)))
    if anchors and (sum(n < 2 for n in anchors) > 1 or any(
            n < 2 and value != 0 for n, value in zip(anchors, weights))):
        raise ValueError("insufficient corroboration for zone anchors")
    plane = _raster(grid, weights, pad).getchannel("G")
    empty = Image.new("L", plane.size, 0)
    path = Path(folder).resolve() / "weather_zone.png"
    Image.merge("RGB", (empty, plane, empty)).save(path)
    info.update(inferred=True, channels=["g"], weights=weights, weight_sources=origin,
                clear_border_pixels=pad, size=512, live_gpu_verified=False,
                limitations="Stamp opacity, vertex weights and filter estimated.")
    return dict(path=str(path), channels=["g"], inferred=True)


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
