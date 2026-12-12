"""Resolve captured water maps and assess whether a flat ocean preview is justified.

Terrain tests visibility at an independently sourced water level. Local
overrides and removal areas require the actual captured water-height map.
"""

from collections import Counter
import json
import math
from pathlib import Path
import re
import struct
import zlib

import numpy as np

from terrain_materials import _resource


_REGION = 0x05D2D521
_BANK = 0x8F1179FD
_ZONE = 0x221E024D
_NO_OVERRIDE = float(np.finfo(np.float32).max)
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, struct.error, zlib.error, OverflowError)


def _tables(path):
    """Locate Filediver's gzip-compressed RegionData and ZoneData by schema ID."""
    data = Path(path).read_bytes()
    found = {}
    for match in re.finditer(b"\x1f\x8b\x08", data):
        pos = match.start()
        try:
            header = zlib.decompressobj(31).decompress(data[pos:pos + 1024], 20)
        except zlib.error:
            continue
        if len(header) < 20:
            continue
        if header[4:8] == b"LDLD" and struct.unpack_from("<I", header, 12)[0] == _REGION:
            key = _REGION
        elif header[:4] == b"\x03\0\0\0" and header[8:12] == b"LDLD" and (
                struct.unpack_from("<I", header, 16)[0] == _ZONE):
            key = _ZONE
        else:
            continue
        stream = zlib.decompressobj(31)
        found[key] = stream.decompress(data[pos:pos + 1_000_000], 4_000_000)
        if not stream.eof:
            raise ValueError("Truncated water configuration table")
    if len(found) != 2:
        raise ValueError("Missing RegionData or ZoneData")
    return found[_REGION], found[_ZONE]


def _blocks(data, kind):
    count, = struct.unpack_from("<I", data)
    offset = 4
    rows = []
    for _ in range(count):
        magic, version, schema, size, ptr64 = struct.unpack_from("<4s4I", data, offset)
        offset += 24
        if (magic, version, schema, ptr64) != (b"LDLD", 1, kind, 1) or offset + size > len(data):
            raise ValueError("Unsupported water configuration layout")
        rows.append(data[offset:offset + size])
        offset += size
    return rows, data[offset:]


def _array(data, field, stride):
    pos, count = struct.unpack_from("<QI", data, field)
    if count and pos + stride * count > len(data):
        raise ValueError("Truncated water configuration array")
    return range(pos, pos + stride * count, stride)


def _catalog(path):
    """Use only references internal to the same two v0.7.74 tables.

    The game's runtime zone indices can differ from this offline table.
    Only complete stamp and vista resource IDs cross that boundary.
    """
    region_data, zone_data = _tables(path)
    definitions, rest = _blocks(region_data, _REGION)
    banks, rest = _blocks(rest, _BANK)
    zones, _ = _blocks(zone_data[4:], _ZONE)
    if rest or any(len(row) != 0xcc8 for row in definitions):
        raise ValueError("Unexpected RegionData record size")
    stamps = {}
    zone_heights = {}
    for index, zone in enumerate(zones, 1):
        # v0.7.74 ZoneData.water_height. Only zones with a matching live
        # stamp contribute evidence about possible local water overrides.
        z, = struct.unpack_from("<f", zone, 0xe4)
        if not math.isfinite(z):
            raise ValueError("Invalid zone water height")
        zone_heights[index] = z
        stamps[index] = {struct.unpack_from("<Q", zone, stamp + 8)[0]
                         for group in _array(zone, 0x10, 0x68)
                         for stamp in _array(zone, group, 0x68)}
    variants = {}
    for bank in banks:
        for group in _array(bank, 0x30, 0x30):
            for offset in _array(bank, group + 0x20, 0x38):
                label, key, index, weight, vista = struct.unpack_from("<QIIf4xQ", bank, offset)
                if not vista or weight <= 0:
                    continue
                name = bank[label:bank.index(0, label)].decode()
                if key != int(_resource(name), 16) >> 32 or not 1 <= index <= len(definitions):
                    raise ValueError("Invalid region variant reference")
                row = definitions[index - 1]
                level, far = struct.unpack_from("<ff", row, 0x44)
                if _height(level) is None or (far != _NO_OVERRIDE and _height(far) is None):
                    raise ValueError("Invalid regional water height")
                ids = {struct.unpack_from("<I", row, 0x23c + i * 0x44)[0] for i in range(16)} - {0}
                refs = set().union(*(stamps[i] for i in ids))
                local = {i: (zone_heights[i], stamps[i]) for i in ids}
                variants[vista, name] = (level, None if far == _NO_OVERRIDE else far, refs, local)
    return variants


def _match(catalog, captured):
    """Require every observed regional stamp to agree with the same variant."""
    views = {view for view, _ in catalog if view in captured}
    if len(views) != 1:
        return {"status": "missing_or_ambiguous_vista"}
    view, = views
    choices = {name: row for (v, name), row in catalog.items() if v == view}
    known = set().union(*(row[2] for row in choices.values())).intersection(captured)
    matches = {name: row for name, row in choices.items() if known <= row[2]}
    evidence = dict(vista_hash=f"0x{view:016x}", regions=sorted(matches),
                    stamp_types=len(known), stamp_instances=sum(captured[h] for h in known))
    levels = {(row[0], row[1]) for row in matches.values()}
    if len(levels) != 1 or not known:
        return dict(evidence, status="ambiguous_or_inconsistent_region")
    level, far = levels.pop()
    # A coastal name alone can also appear on a shared vista. Require at
    # least two distinct loaded stamps absent from every other candidate.
    excluded = set().union(*(row[2] for name, row in choices.items() if name not in matches))
    distinguishing = known - excluded
    heights = {str(index): z for row in matches.values() for index, (z, stamps) in row[3].items()
               if not known.isdisjoint(stamps)}
    # The zone creation pass tests water_height > -500 and a nonzero mesh ID.
    # Without that mesh ID or a water map, avoid flattening a potential override.
    overrides = any(z > -500 and z != level for z in heights.values())
    coast = (len(matches) == 1 and len(choices) > 1 and len(distinguishing) >= 2 and
             any(("_coast" in n or "_island" in n or "_shore" in n) and "lava" not in n
                 for n in matches))
    return dict(evidence, status="ok", level_m=level, vista_m=far, coastal_stamps=coast,
                matched_zone_levels_m=heights, possible_zone_overrides=overrides,
                distinguishing_stamps={f"0x{k:016x}": captured[k] for k in sorted(distinguishing)})


def _connectivity(wet):
    """Four-connected components via scanline runs, retaining only active labels."""
    height, width = wet.shape
    previous = []
    active = {}
    components = isolated = isolated_samples = 0
    # Use one extra empty row to retire the last active components.
    for y in range(height + 1):
        parent = {key: key for key in active}

        def root(label):
            while parent[label] != label:
                parent[label] = parent[parent[label]]
                label = parent[label]
            return label

        bounds = np.flatnonzero(np.diff(wet[y], prepend=False, append=False)).tolist() if y < height else []
        current = []
        first = 0
        for a, b in zip(bounds[::2], bounds[1::2]):
            label = y * width + a
            parent[label] = label
            count, edge = b - a, a == 0 or b == width or y in (0, height - 1)
            while first < len(previous) and previous[first][1] <= a:
                first += 1
            j = first
            while j < len(previous) and previous[j][0] < b:
                key = root(previous[j][2])
                if key != label:
                    parent[key] = label
                    total, touches = active.pop(key)
                    count += total
                    edge |= touches
                j += 1
            active[label] = (count, edge)
            current.append((a, b, label))
        previous = [(a, b, root(label)) for a, b, label in current]
        remaining = {key for _, _, key in previous}
        for key in active.keys() - remaining:
            count, edge = active.pop(key)
            components += 1
            if not edge:
                isolated += 1
                isolated_samples += count
    samples = int(wet.sum())
    return dict(samples=wet.size, below_level_samples=samples, components=components,
                isolated_components=isolated, isolated_samples=isolated_samples,
                boundary_connected_samples=samples - isolated_samples,
                all_edges_submerged=bool(wet[0].all() and wet[-1].all() and wet[:, 0].all() and wet[:, -1].all()))


def _surface(source, captured, evidence):
    """Validate the SDK's complete R16 output and compare quantized levels."""
    fields = ("width", "height", "extent_m", "row_zero", "scale_m", "offset_m")
    surface = {key: captured["surface_" + key] for key in fields}
    path = (source / "water_height.u16").resolve()
    if (tuple(surface.values()) != (1024, 1024, 2048, "+Y", 1000, -500) or
            captured["surface_height_file"] != "water_height.u16" or path.parent != source.resolve() or
            path.stat().st_size != 2 * 1024 * 1024):
        raise ValueError("Unsupported or truncated R16 water map")
    pixels = np.memmap(path, mode="r", dtype="<u2")
    counts = np.bincount(pixels, minlength=65536)
    most = np.argsort(-counts, kind="stable")[:8]
    stats = dict(samples=pixels.size, zero_samples=int(counts[0]), distinct_codes=int(np.count_nonzero(counts)),
                 top_codes=[dict(code=int(i), samples=int(counts[i]), height_m=int(i)*1000./65535-500)
                            for i in most if counts[i]])
    for label in ("configured", "runtime"):
        level = evidence.get(label + "_level_m")
        if level is not None:
            code = round((level + 500) * 65535 / 1000)
            stats[label + "_code"] = code
            stats[label + "_samples"] = int(counts[code])
    return dict(surface, source="water_height_r16", height_file=str(path), sampling="floor_clamp_n_minus_1", stats=stats)


def _inspect_grid(source, level, surface):
    terrain = json.loads((source / "terrain.json").read_text(encoding="utf-8"))
    width, height = terrain["width"], terrain["height"]
    scale, offset = terrain["height_scale_m"], terrain["height_offset_m"]
    path = source / "height.u16"
    if not (2 <= width <= 8192 and 2 <= height <= 8192 and path.stat().st_size == 2 * width * height
            and math.isfinite(scale) and scale > 0 and math.isfinite(offset)):
        raise ValueError("Invalid height grid")
    raw = np.memmap(path, mode="r", dtype="<u2", shape=(height, width))
    if not surface:
        return _connectivity(raw < (level - offset) * 65535 / scale)
    if (terrain["row_zero"], terrain["extent_m"], scale, offset) != (
            surface["row_zero"], surface["extent_m"], surface["scale_m"], surface["offset_m"]):
        raise ValueError("Ground and water coordinate systems disagree")
    # Both maps start at game +Y. CPU queries use floor(saturate(uv)*(N-1)),
    # so a nearest-neighbour image resize shifts the boundaries of local pools.
    sw, sh = surface["width"], surface["height"]
    water = np.memmap(surface["height_file"], mode="r", dtype="<u2", shape=(sh, sw))
    x = np.arange(width) * (sw - 1) // (width - 1)
    y = np.arange(height) * (sh - 1) // (height - 1)
    wet = np.empty((height, width), dtype=bool)
    for start in range(0, height, 128):
        rows = slice(start, start + 128)
        wet[rows] = raw[rows] < water[np.ix_(y[rows], x)]
    return _connectivity(wet)


def _height(value):
    return value if type(value) in (float, int) and math.isfinite(value) and -500 <= value <= 500 else None


def _zone_support(words, index):
    """Positive-weight support of all three slots in the packed zone lookup."""
    a = ((words >> 12) & 31).astype("u1")
    b = ((words >> 7) & 31).astype("u1")
    if np.any(a + b > 31):
        raise ValueError("Invalid zone blend weights")
    return (((words >> 27 == index) & (a > 0)) |
            (((words >> 22) & 31 == index) & (b > 0)) |
            (((words >> 17) & 31 == index) & (a + b < 31)))


def _dry_overrides(source, match, catalog, levels, level):
    """Check lower local overrides against their entire observed footprint.

    ZoneData IDs are not runtime palette IDs. Bind each zone with multiple
    exclusive stamp types and require a consistent majority at every anchor.
    """
    if len(match["regions"]) != 1 or match["level_m"] != level:
        return {}
    local = catalog[int(match["vista_hash"], 16), match["regions"][0]][3]
    terrain = json.loads((source / "terrain.json").read_text(encoding="utf-8"))
    n, extent = terrain["width"], terrain["extent_m"]
    palette = terrain["zone_palette"]
    dims = ("height", "zone_width", "zone_height", "material_width", "material_height")
    if (any(terrain[k] != n for k in dims) or not 2 <= n <= 8192 or
            not (0 < extent <= 8192) or terrain["row_zero"] != "+Y" or
            (terrain["height_scale_m"], terrain["height_offset_m"]) != (1000, -500) or
            not 1 < len(palette) <= 32 or len(set(palette)) != len(palette)):
        return {}

    def grid(name, dtype):
        path = source / name
        if path.stat().st_size != n * n * np.dtype(dtype).itemsize:
            raise ValueError("Zone support grid size mismatch")
        return np.memmap(path, dtype, mode="r", shape=(n, n))

    zones = grid("zone.u32", "<u4")
    heights = grid("height.u16", "<u2")
    material = grid("material.u32", "<u4")
    # The untouched outer rectangle carries palette slot zero even when that
    # slot represents an inland zone. Exclude it only if all three grids show
    # the same complete, centered rectangular clear region. No scatter radius.
    clear = (zones == 0x1f07f) & (material == 0x04000000) & (heights == heights[0, 0])
    rows = np.flatnonzero(~clear.all(axis=1))
    cols = np.flatnonzero(~clear.all(axis=0))
    if not len(rows) or not np.array_equal(rows, cols):
        return {}
    pad = int(rows[0])
    if (pad == 0 or rows[-1] != n-1-pad or clear[pad:-pad, pad:-pad].any()
            or int(clear.sum()) != n*n - (n-2*pad)**2):
        return {}
    inner = zones[pad:-pad, pad:-pad]
    # Conservative preview guard. Include 128 m on every side of the entire
    # bounding box, larger than the 96 m colony stamps in this archive.
    margin = math.ceil(128 * (n-1) / extent)
    checked = []
    for zone, z in match["matched_zone_levels_m"].items():
        if z <= -500 or z == level:
            continue
        if z > level:
            return {}
        zone = int(zone)
        unique = local[zone][1] - set().union(*(v[1] for k, v in local.items() if k != zone))
        anchors = [s for s in levels if int(s["hash"], 16) in unique]
        if len({s["hash"] for s in anchors}) < 2:
            return {}
        slots = set()
        for anchor in anchors:
            x, y, _ = anchor["pose"][12:15]
            i = round((.5 - y/extent) * (n-1))
            j = round((.5 + x/extent) * (n-1))
            if not (pad <= i < n-pad and pad <= j < n-pad):
                return {}
            word = int(zones[i, j])
            a, b = (word >> 12) & 31, (word >> 7) & 31
            for shift, weight in ((27, a), (22, b), (17, 31-a-b)):
                if weight > 15:
                    slots.add((word >> shift) & 31)
                    break
            else:
                return {}
        if len(slots) != 1 or max(slots) >= len(palette):
            return {}
        index = slots.pop()
        support = _zone_support(inner, index)
        rr, cc = np.flatnonzero(support.any(axis=1)), np.flatnonzero(support.any(axis=0))
        if not len(rr) or not len(cc):
            return {}
        y0, y1 = int(rr[0])+pad, int(rr[-1])+pad
        x0, x1 = int(cc[0])+pad, int(cc[-1])+pad
        if min(x0, y0, n-1-x1, n-1-y1) < margin + pad:
            return {}
        lowest = int(heights[pad:-pad, pad:-pad][support].min()) * 1000/65535 - 500
        expanded = heights[y0-margin:y1+margin+1, x0-margin:x1+margin+1]
        guard = int(expanded.min()) * 1000/65535 - 500
        if guard <= level:
            return {}
        checked.append(dict(zone_data_id=zone, palette_slot=index, runtime_zone=palette[index],
                            level_m=z, anchor_count=len(anchors), samples=int(support.sum()),
                            bounds_xy=[x0, y0, x1, y1], min_height_m=lowest,
                            guard_m=margin*extent/(n-1), guard_min_height_m=guard))
    return dict(clear_border_pixels=pad, checked=checked) if checked else {}


def _regional_base(scene, source, captured, match, catalog, level):
    """Test whether the connected outer water can be shown beneath raised pools.

    A higher local override can add water above the regional plane but
    cannot expose its bed. Reject lower overrides and removal footprints
    that could expose it. This does not infer any inland pool elevations.
    """
    if (str(scene.get("build")) != "25480438" or len(match["regions"]) != 1
            or not match["distinguishing_stamps"] or match["level_m"] != level
            or match["vista_m"] not in (None, level)
            or captured.get("runtime_vista_water_z_m") != level
            or captured.get("vista_water_level_m") not in (None, level)
            or captured.get("water_cutoff_ridge_level_m") != -500
            or not -500 < level < 500):
        return {}
    local = catalog[int(match["vista_hash"], 16), match["regions"][0]][3]
    active = [z for z, _ in local.values() if z > -500]
    if level not in active or min(active) < level or max(active) > 500:
        return {}
    terrain = json.loads((source / "terrain.json").read_text(encoding="utf-8"))
    n = terrain["width"]
    if (terrain["height"] != n or terrain.get("levels_complete") is not True or
            (terrain["row_zero"], terrain["extent_m"], terrain["height_scale_m"],
             terrain["height_offset_m"]) != ("+Y", 2048, 1000, -500)):
        return {}
    raw = np.memmap(source / "height.u16", mode="r", dtype="<u2", shape=(n, n))
    # The captured water_remove_circular_plane has a unit radius. Test
    # the conservative transformed square plus a full water texel margin.
    minima = []
    margin = math.ceil((n-1)/1023)
    for unit in scene["units"]:
        if unit["hash"].lower() != "0x54464fa4ad6f15df":
            continue
        pose = np.asarray(unit["pose"], dtype=float).reshape(4, 4)
        if not np.isfinite(pose).all() or not np.array_equal(pose[:, 3], [0, 0, 0, 1]):
            return {}
        radius = np.abs(pose[:2, :2]).sum(axis=0)
        centre = pose[3, :2] * [1, -1]
        if min(radius) <= 0 or np.any(np.abs(centre) + radius > 1024):
            return {}
        x0, y0 = np.floor((.5 + (centre - radius)/2048)*(n-1)).astype(int) - margin
        x1, y1 = np.ceil((.5 + (centre + radius)/2048)*(n-1)).astype(int) + margin
        if min(x0, y0) < 0 or max(x1, y1) >= n:
            return {}
        lowest = int(raw[y0:y1+1, x0:x1+1].min()) * 1000/65535 - 500
        if lowest <= level:
            return {}
        minima.append(lowest)
    return dict(level_m=level, removal_planes_checked=len(minima),
                removal_min_ground_m=min(minima, default=None),
                higher_zone_levels_m=sorted(set(active) - {level}),
                local_height_map_recovered=False)


def _zone_anchors(local, levels, zones, pad, count):
    """Bind archive zones by exclusive stamps on unmixed runtime samples."""
    n = len(zones)
    result = {}
    for zone, (height, refs) in local.items():
        unique = refs - set().union(*(s for k, (_, s) in local.items() if k != zone))
        slots, stamps = set(), set()
        for row in levels:
            if int(row["hash"], 16) not in unique:
                continue
            x, y, _ = row["pose"][12:15]
            i, j = round((.5-y/2048)*(n-1)), round((.5+x/2048)*(n-1))
            if not (pad <= i < n-pad and pad <= j < n-pad):
                return {}
            word = int(zones[i, j])
            a, b = (word >> 12) & 31, (word >> 7) & 31
            for shift, weight in ((27, a), (22, b), (17, 31-a-b)):
                if weight == 31:
                    slots.add((word >> shift) & 31)
                    stamps.add(row["hash"])
        if not slots:
            continue
        if len(slots) != 1 or len(stamps) < 2:
            return {}
        slot = slots.pop()
        if slot in result:
            return {}
        result[slot] = dict(zone_data_id=zone, level_m=height, stamp_types=len(stamps))
    return result if set(result) == set(range(count)) else {}


def arctic_boundary(scene, source, cfg, data):
    """Prove the exterior water is disjoint from lower zones and removal planes.

    A submerged border is insufficient by itself. This branch is limited
    to the observed Arctic schema with independent matching water levels.
    The result is a preview; it cannot establish unobserved inland water.
    """
    grid, evidence = data.get("connectivity"), data.get("evidence", {})
    match = evidence.get("archive", {})
    if (str(scene.get("build")) != "25480438" or not grid or not grid["all_edges_submerged"]
            or data.get("surface") or data.get("enabled") is not True or "surface_error" in evidence
            or "runtime_error" in evidence or match.get("status") != "ok"
            or not match["regions"] or not match["distinguishing_stamps"]
            or not all(name.startswith("region_arctic_") for name in match["regions"])
            or grid["below_level_samples"] == grid["samples"]):
        return None
    from water_mesh import boundary_mask
    source = Path(source)
    captured = json.loads((source / "water.json").read_bytes())
    terrain = json.loads((source / "terrain.json").read_bytes())
    level = data["level_m"]
    if (level != -1 or captured.get("water_cutoff_ridge_level_m") != -4
            or any(z != level for z in (match["level_m"], match["vista_m"], data["vista_m"],
                evidence.get("configured_level_m"), evidence.get("runtime_level_m"),
                captured.get("cached_water_z_m"), captured.get("vista_water_level_m"),
                captured.get("runtime_vista_water_z_m")))
            or terrain.get("levels_complete") is not True
            or "arctic_planet_generic_projector" not in terrain.get("projectors", [])):
        return None
    n, palette = terrain["width"], terrain["zone_palette"]
    if (not 2 <= n <= 4096 or len(set(palette)) != len(palette) or not 1 < len(palette) <= 32
            or any(terrain[key] != n for key in ("height", "zone_width", "zone_height",
                                                  "material_width", "material_height"))
            or (terrain["row_zero"], terrain["extent_m"], terrain["height_scale_m"],
                terrain["height_offset_m"]) != ("+Y", 2048, 1000, -500)):
        return None
    def raw(name, dtype):
        path = source / name
        if path.stat().st_size != n*n*np.dtype(dtype).itemsize:
            raise ValueError("Unexpected terrain grid size")
        return np.memmap(path, dtype, mode="r", shape=(n, n))
    heights, zones = raw("height.u16", "<u2"), raw("zone.u32", "<u4")
    material = raw("material.u32", "<u4")
    # Exclude only a verified clear border from zone claims. Otherwise
    # palette slot zero can appear to blanket the entire ocean.
    clear = (zones == 0x1f07f) & (material == 0x04000000) & (heights == heights[0, 0])
    rows = np.flatnonzero(~clear.all(axis=1))
    if not len(rows) or not np.array_equal(rows, np.flatnonzero(~clear.all(axis=0))):
        return None
    pad = int(rows[0])
    if not pad or rows[-1] != n-1-pad or clear[pad:-pad, pad:-pad].any():
        return None
    levels = json.loads((source / "stamps.json").read_bytes())["levels"]
    catalog = _catalog(cfg["filediver"])
    slots = None
    for name in match["regions"]:
        local = catalog[int(match["vista_hash"], 16), name][3]
        mapping = _zone_anchors(local, levels, zones, pad, len(palette))
        if not mapping or (slots and mapping != slots):
            return None
        slots = mapping
    wet = heights < (level+500)*65535/1000
    boundary = boundary_mask(wet)
    if int(boundary.sum()) != grid["boundary_connected_samples"]:
        return None
    # Require the complete influence of every different water level to
    # lie inland. Also guard one water texel around the whole bounding box.
    margin = math.ceil((n-1)/1023)
    uncovered = boundary[pad:-pad, pad:-pad].copy()
    for slot, row in slots.items():
        support = _zone_support(zones[pad:-pad, pad:-pad], slot)
        intersects = bool((uncovered & support).any())
        if row["level_m"] > -500 and row["level_m"] != level:
            y, x = np.flatnonzero(support.any(axis=1)), np.flatnonzero(support.any(axis=0))
            if (not len(y) or pad < margin or
                    boundary[y[0]+pad-margin:y[-1]+pad+margin+1, x[0]+pad-margin:x[-1]+pad+margin+1].any()):
                return None
        row.update(runtime_zone=palette[slot], touches_exterior=intersects)
        uncovered[support] = False
    if uncovered.any():
        return None
    removed = 0
    for unit in scene["units"]:
        if unit["hash"].lower() not in ("0x54464fa4ad6f15df", "0x9ae6acc3e4785a55",
                                        "0x706528f935cde9e3", "0x9894214b0a055659"):
            continue
        pose = np.asarray(unit["pose"], dtype=float).reshape(4, 4)
        centre, radius = pose[3, :2]*[1, -1], np.abs(pose[:2, :2]).sum(axis=0)
        if (not np.isfinite(pose).all() or not np.array_equal(pose[:, 3], [0, 0, 0, 1])
                or min(radius) <= 0 or np.any(np.abs(centre)+radius > 1024)):
            return None
        x0, y0 = np.floor((.5+(centre-radius)/2048)*(n-1)).astype(int) - margin
        x1, y1 = np.ceil((.5+(centre+radius)/2048)*(n-1)).astype(int) + margin
        if min(x0, y0) < 0 or max(x1, y1) >= n or boundary[y0:y1+1, x0:x1+1].any():
            return None
        removed += 1
    evidence["arctic_boundary"] = dict(zone_bindings=slots, clear_border_pixels=pad,
        local_and_removal_planes_checked=removed, excluded_inland_samples=grid["isolated_samples"],
        local_height_map_recovered=False)
    return boundary


def resolve_water(scene, source, cfg):
    """Prefer the captured component, then its selected region, then offline evidence."""
    source = Path(source)
    evidence = {}
    result = dict(level_m=None, vista_m=None, source="unresolved", enabled=None,
                  preview_recommended=False, surface=None, surface_recommended=False,
                  evidence=evidence, connectivity=None)
    captured = {}
    path = source / "water.json"
    if path.exists():
        try:
            captured = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(captured, dict) or captured.get("version") != 1:
                raise ValueError("Unsupported water snapshot")
        except _READ_ERRORS as exc:
            evidence["capture_error"] = str(exc)
            return result
    evidence["config_status"] = captured.get("status", "absent")
    evidence["runtime_status"] = captured.get("runtime_status", "absent")
    evidence["surface_status"] = captured.get("surface_status", "absent")
    if captured.get("status") == "ok":
        level = _height(captured.get("water_level_m"))
        evidence.update(region_index=captured.get("region_index"), configured_level_m=level)
        if level is not None:
            result.update(source="selected_region_settings", level_m=level,
                          vista_m=_height(captured.get("vista_water_level_m")))
    if captured.get("runtime_status") == "ok":
        enabled = captured.get("water_enabled")
        if type(enabled) is bool:
            result["enabled"] = enabled
        runtime = _height(captured.get("runtime_water_z_m"))
        evidence["runtime_level_m"] = runtime
        if enabled is True and runtime is None:
            evidence["runtime_error"] = "invalid_enabled_height"
        if runtime is not None and enabled is not False:
            result.update(level_m=runtime, source="runtime_water_surface")
        far = _height(captured.get("runtime_vista_water_z_m"))
        if far is not None:
            result["vista_m"] = far
    if captured.get("surface_status") == "ok":
        try:
            result["surface"] = _surface(source, captured, evidence)
        except _READ_ERRORS as exc:
            # A malformed captured surface must never turn into a single flat plane.
            evidence["surface_error"] = str(exc)
            return result
    match = {}
    if (source / "stamps.json").is_file() and cfg.get("filediver"):
        try:
            levels = json.loads((source / "stamps.json").read_text(encoding="utf-8"))["levels"]
            hashes = Counter(int(row["hash"], 16) for row in levels)
            catalog = _catalog(cfg["filediver"])
            match = _match(catalog, hashes)
            evidence["archive"] = match
        except _READ_ERRORS as exc:
            evidence["archive_error"] = str(exc)
    if result["level_m"] is None and match.get("status") == "ok":
        result.update(level_m=_height(match["level_m"]), source="filediver_region_and_zone")
        if result["vista_m"] is None:
            result["vista_m"] = _height(match["vista_m"])
    level = result["level_m"]
    if level is None and not result["surface"]:
        return result
    try:
        grid = result["connectivity"] = _inspect_grid(source, level, result["surface"])
    except _READ_ERRORS as exc:
        evidence["grid_error"] = str(exc)
        return result
    if result["surface"]:
        result["surface_recommended"] = result["enabled"] is not False and grid["below_level_samples"] > 0
        return result
    if "runtime_error" in evidence:
        return result
    ocean = (grid["all_edges_submerged"] and grid["components"] == 1 and
             grid["isolated_samples"] == 0 and grid["below_level_samples"] < grid["samples"])
    if match.get("possible_zone_overrides"):
        if (not ocean or result["enabled"] is not True or
                evidence.get("configured_level_m") != level or evidence.get("runtime_level_m") != level or
                captured.get("cached_water_z_m") != level):
            return result
        try:
            base = _regional_base(scene, source, captured, match, catalog, level)
            if base:
                evidence["regional_base"] = base
                result["preview_recommended"] = True
                return result
            if not match["coastal_stamps"]:
                return result
            proof = _dry_overrides(source, match, catalog, levels, level)
        except _READ_ERRORS as exc:
            evidence["zone_check_error"] = str(exc)
            return result
        if not proof:
            return result
        evidence["dry_zone_overrides"] = proof
    coast = match.get("coastal_stamps", False) and math.isclose(level, match["level_m"], abs_tol=1e-5)
    evidence["shoreline_confirmed"] = coast
    result["preview_recommended"] = ocean and (result["enabled"] is True or (result["enabled"] is None and coast))
    return result
