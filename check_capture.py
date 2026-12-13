"""Check terrain and scatter without launching the game or Unreal.

Run python check_capture.py captures/<id>. The optional checks against
prepared files use report.json to identify the current export. The height
checks compare instance origins, which can intentionally be underground.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image


RECORD = np.dtype([("id", "<u8"), ("v", "<f4", (12,))])


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def grid(source, name, dtype, w, h):
    path = source / name
    if not (2 <= w <= 8192 and 2 <= h <= 8192 and path.stat().st_size == w*h*np.dtype(dtype).itemsize):
        raise ValueError(f"Invalid dimensions or size for {name}")
    return np.memmap(path, mode="r", dtype=dtype, shape=(h, w))


def count(mask):
    return int(np.count_nonzero(mask))


def height_errors(error):
    if not len(error):
        return dict(samples=0)
    absolute = np.abs(error)
    p50, p95, p99 = np.quantile(absolute, [.5, .95, .99])
    return dict(samples=len(error), mean_signed_m=float(error.mean()), mean_abs_m=float(absolute.mean()),
                p50_abs_m=float(p50), p95_abs_m=float(p95), p99_abs_m=float(p99),
                max_abs_m=float(absolute.max()), over_1mm=count(absolute > .001),
                over_1cm=count(absolute > .01), over_10cm=count(absolute > .1))


def sample_height(xyz, height, meta):
    """Compare game bilinear and UE 5.6 Landscape LOD0 at identical XY."""
    h, w = height.shape
    x, y, z = xyz.astype(np.float64).T
    extent = meta.get("extent_m", 2048)
    u, v = (x / extent + .5) * (w-1), (.5 - y / extent) * (h-1)
    col, row = np.minimum(u.astype(int), w-2), np.minimum(v.astype(int), h-2)
    a, b = height[row, col].astype(float), height[row, col+1].astype(float)
    c, d = height[row+1, col].astype(float), height[row+1, col+1].astype(float)
    fx, fy = u - col, v - row
    base = a + fx*(b-a) + fy*(c-a)
    cross = a + d - b - c
    scale, bias = meta.get("height_scale_m", 1000) / 65535., meta.get("height_offset_m", -500)
    # LandscapeRender.cpp emits triangles (00,11,10) and (00,01,11).
    return (z - ((base + fx*fy*cross)*scale + bias),
            z - ((base + np.minimum(fx, fy)*cross)*scale + bias))


def sample_scatter_float32(xy, height, meta):
    """Replay the procedural callback's R16 height and centered-difference up vector."""
    h, w = height.shape
    f = np.float32
    extent = f(meta.get("extent_m", 2048))
    scale = f(meta.get("height_scale_m", 1000))
    bias = f(meta.get("height_offset_m", -500))
    u, v = xy.astype(f, copy=False).T * (f(1) / extent) + f(.5)

    def bilinear(s, t):
        px = np.clip(s, f(0), f(1)) * f(w-1)
        py = np.clip(t, f(0), f(1)) * f(h-1)
        x, y = px.astype(np.int32), py.astype(np.int32)
        fx, fy = px - x.astype(f), py - y.astype(f)
        # Reflect row indices after computing the fraction in game space.
        x1 = np.minimum(x+1, w-1)
        row = h-1-y
        row1 = np.maximum(row-1, 0)

        def horizontal(r):
            left = height[r, x].astype(f) / f(65535)
            right = height[r, x1].astype(f) / f(65535)
            return left * (f(1)-fx) + right * fx

        return horizontal(row) * (f(1)-fy) + horizontal(row1) * fy

    z = bilinear(u, v) * scale + bias
    # The callback offsets UVs by one texel, but interpolates over w-1, h-1
    # intervals. Scale each sampled value before subtracting for float32 parity.
    du, dv = f(1)/f(w), f(1)/f(h)
    sx, sy = scale / (du*extent), scale / (dv*extent)
    dx = bilinear(u-du, v)*sx - bilinear(u+du, v)*sx
    dy = bilinear(u, v-dv)*sy - bilinear(u, v+dv)*sy
    length = np.sqrt(dx*dx + dy*dy + f(4))
    return z, np.stack((dx/length, dy/length, f(2)/length), axis=1)


def scatter_float32(values, height, meta, *, upright=None):
    """Replay procedural samples. Static trees can have intentional offsets and orientations."""
    z_differences = up_differences = 0
    max_z = max_up = 0.
    for start in range(0, len(values), 65536):
        batch = values[start:start+65536]
        z, up = sample_scatter_float32(batch[:, :2], height, meta)
        if upright is not None:
            up[upright[start:start+len(batch)]] = (0, 0, 1)
        z_differences += count(batch[:, 2] != z)
        up_differences += count(np.any(batch[:, 4:7] != up, axis=1))
        max_z = max(max_z, float(np.max(np.abs(batch[:, 2]-z))))
        max_up = max(max_up, float(np.max(np.abs(batch[:, 4:7]-up))))
    return dict(samples=len(values), height_mismatches=z_differences, up_mismatches=up_differences,
                max_height_error_m=max_z, max_up_component_error=max_up)


def coverage(xy, cell, radius):
    """Count occupied centred cells. Empty cells may be intentional."""
    coords = np.floor(xy.astype(float)/cell + .5).astype("<i4")
    _, populations = np.unique(np.ascontiguousarray(coords).view("<i8"), return_counts=True)
    # Include boundary cells with a positive area inside the mission disk.
    n = math.ceil(radius/cell + .5)
    distance = np.maximum(0., np.abs(np.arange(-n, n+1))*cell - cell*.5)
    cells = sum(count(distance**2 + d*d < radius*radius) for d in distance)
    return dict(cell_m=cell, occupied_cells=len(populations), disk_cells=cells,
                max_instances_per_cell=int(populations.max(initial=0)))


def scatter_group(records, height, meta, procedural):
    radius = math.sqrt(meta["radius_squared"])
    half = meta.get("extent_m", 2048)/2
    values = records["v"]
    finite = np.isfinite(values).all(axis=1)
    inside = (np.abs(values[:, :2]) <= half).all(axis=1)
    valid = finite & inside
    v, ids = values[valid], records["id"][valid]
    up, right = v[:, 4:7], v[:, 8:11]
    bad_basis = ((np.abs(np.linalg.norm(up, axis=1)-1) > 1e-4)
                 | (np.abs(np.linalg.norm(right, axis=1)-1) > 1e-4)
                 | (np.abs(np.sum(up*right, axis=1)) > 1e-4))
    r = np.hypot(v[:, 0].astype(float), v[:, 1].astype(float))
    within = r <= radius + 1e-4
    xy = v[:, :2]
    unique = len(np.unique(np.ascontiguousarray(xy).view("<u8")))
    bilinear, triangle = sample_height(v[:, :3], height, meta)
    info = dict(records=len(records), nonfinite=count(~finite), outside_grid=count(finite & ~inside),
                zero_id=count(records["id"] == 0), nonpositive_scale=count(v[:, 3] <= 0),
                nonorthonormal_basis=count(bad_basis), duplicate_xy=len(v)-unique,
                outside_radius=count(~within), height_bilinear=height_errors(bilinear),
                height_ue56_lod0_estimate=height_errors(triangle), species={})
    if len(v):
        info.update(min_xyz_m=v[:, :3].min(axis=0).tolist(), max_xyz_m=v[:, :3].max(axis=0).tolist(),
                    min_scale=float(v[:, 3].min()), max_scale=float(v[:, 3].max()),
                    radius_range_m=[float(r.min()), float(r.max())])
        worst = int(np.argmax(np.abs(triangle)))
        info["largest_lod0_difference"] = dict(id=f"0x{ids[worst]:016x}",
                                               xyz_m=v[worst, :3].tolist(), signed_m=float(triangle[worst]))
    known = {s["id"].lower(): s for s in meta.get("species", [])}
    for resource in np.unique(ids):
        key = f"0x{resource:016x}"
        mask = ids == resource
        row = dict(count=count(mask), height_bilinear=height_errors(bilinear[mask]))
        cell = known.get(key, {}).get("cell_m", 0)
        if procedural and 1 <= cell <= 256:
            row["coverage"] = coverage(xy[mask & within], cell, radius)
        info["species"][key] = row
    if procedural:
        # Rotation mode 1 keeps the world Z axis on sloping ground.
        fixed = [int(k, 16) for k, row in known.items() if row.get("rotation_mode") == 1]
        upright = np.isin(ids, np.array(fixed, dtype="<u8"))
        info["float32_reference"] = scatter_float32(v, height, meta, upright=upright)
        # A single float32 UV rounding on a steep slope can exceed 1 mm
        # against the ideal double-precision surface. Exempt only rows for
        # which the native callback's height AND up vector replay exactly.
        mask = np.abs(bilinear) > .001
        outliers, fixed_up = v[mask], upright[mask]
        exact = 0
        for start in range(0, len(outliers), 65536):
            batch = outliers[start:start+65536]
            z, up = sample_scatter_float32(batch[:, :2], height, meta)
            up[fixed_up[start:start+len(batch)]] = (0, 0, 1)
            exact += count((z == batch[:, 2]) & np.all(up == batch[:, 4:7], axis=1))
        info["height_bilinear"].update(exact_float32_over_1mm=exact,
                                       unexplained_over_1mm=len(outliers) - exact)
        # Report coverage on a common grid even when species have different cell sizes.
        info["coverage_16m"] = coverage(xy[within], 16, radius)
    return info


def scatter(source, height, meta, issues):
    path = source / "scatter.bin"
    n, total = meta["procedural_count"], meta["scatter_count"]
    if path.stat().st_size != total * RECORD.itemsize or n < 0 or n + meta["static_tree_count"] != total:
        raise ValueError("Invalid scatter record counts or size")
    records = np.memmap(path, dtype=RECORD, mode="r") if total else np.empty(0, RECORD)
    procedural = scatter_group(records[:n], height, meta, True)
    static = scatter_group(records[n:], height, meta, False)
    for name, group in [("procedural", procedural), ("static", static)]:
        for key in ("nonfinite", "outside_grid", "zero_id", "nonpositive_scale", "nonorthonormal_basis"):
            if group[key]:
                issues.append(f"{name}.{key}")
    if procedural["outside_radius"] or procedural["height_bilinear"]["unexplained_over_1mm"]:
        issues.append("procedural bounds or height mismatch")
    declared = {}
    for row in meta.get("species", []):
        if row.get("count"):
            key = row["id"].lower()
            declared[key] = declared.get(key, 0) + row["count"]
    if declared != {k: v["count"] for k, v in procedural["species"].items()}:
        issues.append("procedural species counts disagree with terrain.json")
    overlap = sorted(set(procedural["species"]) & set(static["species"]))
    saturated = sum(s.get("saturated_cells", 0) for s in meta.get("species", []))
    if not meta.get("scatter_complete"):
        issues.append("capture reports incomplete scatter")
    return dict(procedural=procedural, static=static, shared_species=overlap,
                saturated_cells=saturated, radius_m=math.sqrt(meta["radius_squared"]),
                static_cell_occupancy_included=meta.get("static_cell_occupancy_included"))


def decode(words):
    ids = [(words >> n & 31).astype("u1") for n in (26, 21, 16)]
    b, c = (words >> 8 & 255).astype("i2"), (words & 255).astype("i2")
    a = 255 - b - c
    overflow = count(a < 0)
    weights = [np.maximum(0, a), b, c]
    # Combine repeated IDs before tallying effective layers or dominant texels.
    for j in range(1, 3):
        for i in range(j):
            repeated = ids[i] == ids[j]
            weights[i] += np.where(repeated, weights[j], 0)
            weights[j][repeated] = 0
    return ids, weights, overflow


def materials(words, issues):
    slots = np.zeros((3, 32), dtype=np.int64)
    histogram = np.zeros(4, dtype=np.int64)
    invalid = 0
    for offset in range(0, len(words), 128):
        ids, weights, overflow = decode(words[offset:offset+128])
        invalid += overflow
        active = np.zeros_like(ids[0])
        largest, dominant = weights[0].copy(), ids[0].copy()
        for idx, weight in zip(ids, weights):
            active += weight > 0
            slots[0] += np.bincount(idx[weight > 0], minlength=32)
            slots[1] += np.bincount(idx.ravel(), weight.ravel(), minlength=32).astype(np.int64)
            winner = weight > largest
            dominant[winner] = idx[winner]
            np.maximum(largest, weight, out=largest)
        slots[2] += np.bincount(dominant.ravel(), minlength=32)
        histogram += np.bincount(active.ravel(), minlength=4)
    if invalid or int(slots[1].sum()) != 255*words.size:
        issues.append("invalid packed material weight sum")
    layers = {str(i): dict(nonzero_texels=int(n), dominant_texels=int(d), weight_sum=int(w),
                           weight_fraction=float(w / (255*words.size)))
              for i, (n, w, d) in enumerate(slots.T) if n}
    return dict(texels=words.size, invalid=invalid, active_layer_count=len(layers),
                texels_by_nonzero_layers=histogram.tolist(), layers=layers)


def compare_masks(folder, words, slots, job, issues):
    """Check each byte of the packed texture inputs, before UE compression."""
    stats = {}
    bindings = {}
    if job:
        for layer in job["terrain"]["layers"]:
            bindings[layer["slot"]] = (Path(layer["weight"]).name, layer["channel"])
        if sorted(bindings) != slots or len(bindings) != len(job["terrain"]["layers"]):
            issues.append("job material slot list differs from captured weights")
    groups = {}
    for i, slot in enumerate(slots):
        name, channel = bindings.get(slot, (f"blend_{i//4*4:02}.png", i % 4))
        groups.setdefault(name, []).append((slot, channel))
    for name, channels in groups.items():
        if not (folder / name).exists():
            stats[name] = "unavailable"
            if job:
                issues.append("missing blend map " + name)
            continue
        with Image.open(folder / name) as image:
            if image.size != words.shape[::-1] or image.mode != "RGBA":
                issues.append("invalid blend map " + name)
                continue
            pixels = np.asarray(image)
            errors = 0
            for start in range(0, len(words), 128):
                ids, weights, _ = decode(words[start:start+128])
                for slot, channel in channels:
                    expected = sum(np.where(idx == slot, w, 0) for idx, w in zip(ids, weights))
                    errors += count(expected != pixels[start:start+128, :, channel])
            stats[name] = errors
            if errors:
                issues.append("weight bytes differ in " + name)
    return dict(binding_source="job.json" if job else "expected packing", differing_bytes=stats)


def compare_instances(source, folder, job, issues):
    """Reconstruct each expected basis directly from the two captured vectors.

    Input frames are already orthonormal to float precision. This comparison
    allows the exporter's re-normalization, but catches axis and scale changes.
    """
    resources = {}
    for item in job["assets"]:
        if item["key"].startswith("SM_speedtree_"):
            key = int(item["key"].removeprefix("SM_speedtree_"), 16)
            resources[key] = folder / Path(item["instances"]).name
    records = np.fromfile(source / "scatter.bin", dtype=RECORD)
    missing, mismatched = {}, {}
    checked = 0
    max_basis_error, max_position_mm = 0., 0.
    for resource in np.unique(records["id"]):
        label = f"0x{resource:016x}"
        v = records["v"][records["id"] == resource]
        path = resources.pop(int(resource), None)
        if not path or not path.exists():
            missing[label] = len(v)
            continue
        if path.stat().st_size != len(v) * 64:
            mismatched[label] = "unexpected instance file size"
            continue
        matrix = np.fromfile(path, "<f4").reshape(-1, 4, 4).astype(float)
        if not np.isfinite(matrix).all() or np.any(matrix[:, :, 3] != [0, 0, 0, 1]):
            mismatched[label] = "nonfinite or non-affine transform"
            continue
        # Mirror Y in both world and local frame. Require translation to
        # equal the correctly rounded float32 value after metres -> cm.
        positions_cm = v[:, :3].astype(float) * [100., -100., 100.]
        right, up = v[:, 8:11].astype(float), v[:, 4:7].astype(float)
        basis = np.stack([right, -np.cross(up, right), up], axis=1)
        basis *= v[:, 3, None, None] * np.array([1., -1., 1.])
        error = np.abs(matrix[:, :3, :3] - basis)
        max_basis_error = max(max_basis_error, float(error.max()))
        max_position_mm = max(max_position_mm, float(np.abs(matrix[:, 3, :3]-positions_cm).max())*10)
        wrong = ((matrix[:, 3, :3] != positions_cm.astype("<f4")).any(axis=1)
                 | (error > 2e-6 * np.maximum(1., v[:, 3, None, None])).any(axis=(1, 2)))
        if wrong.any():
            mismatched[label] = count(wrong)
        checked += len(v)
    if missing or mismatched or resources:
        issues.append("prepared SpeedTree instances differ from captured records")
    return dict(checked=checked, missing=missing, mismatched=mismatched,
                unexpected=[f"0x{i:016x}" for i in resources],
                max_basis_component_error=max_basis_error, max_position_component_error_mm=max_position_mm)


def _part_matrices(entries, binding, nodes, roots, reflection, parents=()):
    """Cross-check a GLB part against the archived bind and the actual live rows."""
    from mod.read_nodes import BOUND, NAME_READ, PARENT, WORLD
    matrices = roots.copy()
    if not binding:
        return matrices, 0
    bind = np.array(binding["bind"], float).reshape(4, 4)
    node = binding["node"]
    indices = binding["indices"]
    if (not indices or any(type(i) is not int for i in indices)
            or sorted(set(indices)) != indices or indices[0] < 0 or indices[-1] >= len(entries)):
        raise ValueError("Invalid part indices")
    worlds = []
    fallback = set(binding.get("graph_indices", []))
    if not fallback.issubset(indices):
        raise ValueError("Unexpected graph fallback instance")
    for index in indices:
        unit = entries[index]
        rows = nodes.unit_nodes(unit["id"])
        meshes = nodes.unit_meshes(unit["id"])
        matches = meshes[(meshes["name_key"] == binding["name_key"]) & ((meshes["flags"] & NAME_READ) != 0)]
        direct = (len(matches) == 1 and matches[0]["flags"] & BOUND and matches[0]["node"] == node)
        if (not 0 <= node < len(rows) or not rows[node]["flags"] & WORLD
                or not rows[0]["flags"] & WORLD
                or not np.array_equal(rows[0]["world"].ravel(), np.asarray(unit["pose"], "<f4"))):
            raise ValueError("Invalid graph reference")
        if index in fallback:
            from unit_bindings import matches_hierarchy
            if (not matches_hierarchy(rows, parents) or parents[node] != binding["parent"]
                    or (not direct and (np.any(meshes["flags"]) or np.any(meshes["node"] != -1)))):
                raise ValueError("Invalid hierarchy fallback")
        elif not direct or (node and rows[node]["flags"] & PARENT and rows[node]["parent"] != binding["parent"]):
            raise ValueError("Part does not match its captured runtime mesh")
        worlds.append(rows[node]["world"])
    derived = np.linalg.solve(bind, np.array(worlds))
    root_game = np.array([entries[i]["pose"] for i in indices], "<f4").reshape(-1, 4, 4)
    diff = np.abs(derived - root_game)
    moved = (diff[:, :3].max((1, 2)) > 1e-6) | (diff[:, 3].max(1) > 1e-4)
    converted = reflection @ derived[moved].astype("<f4") @ reflection
    converted[:, 3, :3] *= 100
    matrices[np.asarray(indices)[moved]] = converted
    return matrices, len(indices)


def _baked_road(folder, asset, entries):
    """Road placements are baked into the vertices of one world-space mesh."""
    from city_road_import import _CURBS, _MARKINGS
    ids = [u["id"] for u in entries]
    roles = {u.get("city_model") for u in entries}
    if (len(roles) != 1 or not roles <= _CURBS | _MARKINGS or len(set(ids)) != len(ids)
            or asset["road_source_units"] != ids or asset.get("masked_rows")
            or set(asset["road_sha256"]) != {"geometry", "attributes"}):
        raise ValueError("Invalid road source inventory")
    for field, suffix in (("geometry", ".mesh"), ("attributes", ".attributes")):
        path = folder / (asset["key"] + suffix)
        if Path(asset[field]).name != path.name:
            raise ValueError("Unexpected road geometry path")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != asset["road_sha256"][field]:
                raise ValueError("Baked road geometry or vertex attributes changed")
    if not np.array_equal(np.fromfile(folder / (asset["key"]+".transforms"), "<f4"),
                          np.eye(4, dtype="<f4").ravel()):
        raise ValueError("Baked roads require an identity transform")


def compare_units(source, folder, job, issues):
    scene = load(source / "scene.json")
    groups = {}
    for unit in scene["units"] + scene.get("unplaced", []):
        if unit["meshes"] > 0:
            groups.setdefault("SM_unit_"+unit["hash"][2:].lower(), []).append(unit)
    # An independent conjugation by the reflection matrix tests both rotation
    # and translation conversion, including reflected and scaled transforms.
    reflection = np.diag([1, -1, 1, 1]).astype("<f4")

    def expected(entries):
        result = reflection @ np.array([x["pose"] for x in entries], "<f4").reshape(-1, 4, 4) @ reflection
        result[:, 3, :3] *= 100
        return result

    checked = linked = placements = verified = masked = 0
    baked = 0
    scene_verified = False
    mismatch = []
    components = job.get("unit_components", {})
    generated = job.get("generated_visibility", {})
    if generated and (components or scene.get("source") != "independent_generation"):
        raise ValueError("Predicted visibility is only valid for independent scenes")
    nodes = None
    if components:
        from mod.read_nodes import read_nodes
        nodes = read_nodes(source, scene)
        if nodes is None:
            raise ValueError("Missing runtime tables for unit components")
    stamps = load(source / "stamps.json")["levels"] if (source / "stamps.json").exists() else []
    valid_levels = {stamp["world_index"]+1 for stamp in stamps}
    assets = {}
    for item in job["assets"]:
        name = item["key"]
        if name.startswith("SM_unit_"):
            if name in assets:
                mismatch.append(name)
            assets[name] = item
    for key in list(groups):
        if key not in assets:
            continue
        entries = groups.pop(key)
        if any("pose" not in x for x in entries):
            mismatch.append(key)
            continue
        roots = expected(entries)
        info = generated.get(key) if generated else components.get(key)
        try:
            if key in components and (not isinstance(info, dict) or not isinstance(info.get("bindings"), dict)):
                raise ValueError("Invalid unit bindings")
            if key in generated:
                if (not isinstance(info, dict) or not isinstance(info.get("predicted_zero"), dict)
                        or not info["predicted_zero"]
                        or not info["predicted_zero"].keys() <= set(info["parts"])
                        or set(info) != {"unit_ids", "parts", "assets", "predicted_zero"}):
                    raise ValueError("Invalid predicted visibility inventory")
            keys = info["assets"] if info else [key]
            if info and (info["unit_ids"] != [u["id"] for u in entries] or not keys or keys[0] != key
                         or not info.get("bindings", {}).keys() <= set(info["parts"])):
                raise ValueError("Invalid unit inventory")
            seen = []
            for i, subkey in enumerate(keys):
                if subkey != (key if not i else f"{key}_part{i:03}"):
                    raise ValueError("Unexpected component asset")
                asset = assets.pop(subkey)
                path = folder / Path(asset["instances"]).name
                if "road_source_units" in asset or "road_sha256" in asset:
                    if (info or scene.get("source") != "independent_generation"
                            or path.name != key+".transforms"):
                        raise ValueError("Unexpected baked road asset")
                    if not scene_verified:
                        digest = load(source / "independent.json")["sha256"]["scene.json"]
                        with (source / "scene.json").open("rb") as stream:
                            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                                raise ValueError("City source poses or control points changed")
                        scene_verified = True
                    _baked_road(folder, asset, entries)
                    placements += 1
                    baked += len(entries)
                    continue
                if path.stat().st_size != roots.nbytes:
                    raise ValueError("Instance file length mismatch")
                raw = np.fromfile(path, "<f4")
                if raw.size != roots.size:
                    raise ValueError("Instance count mismatch")
                placements += len(entries)
                if not info:
                    if asset.get("masked_rows"):
                        raise ValueError("Masked indices with no captured mesh evidence")
                    if not np.array_equal(raw, roots.ravel()):
                        raise ValueError("Root pose mismatch")
                    continue
                parts = asset["parts"]
                if not parts or set(parts).intersection(seen):
                    raise ValueError("Repeated or empty part group")
                display = set(info.get("display_parts", []))
                if display and (not display.issubset(info["parts"])
                                or any((part in display) != bool(asset.get("helper")) for part in parts)):
                    raise ValueError("Incorrect display variant grouping")
                seen.extend(parts)
                mask = asset.get("masked_rows", [])
                if (any(type(i) is not int for i in mask) or sorted(set(mask)) != mask
                        or (mask and (mask[0] < 0 or mask[-1] >= len(entries)))):
                    raise ValueError("Invalid masked row list")
                masked += len(mask)
                for part in set(parts):
                    if key in generated:
                        # Check the partition and placements, not the accuracy of
                        # the prediction. That needs a separate historical scene.
                        if (mask != info["predicted_zero"].get(part, [])
                                or not np.array_equal(raw, roots.ravel())):
                            raise ValueError("Predicted rows or root poses disagree")
                        continue
                    if mask != info.get("mask_zero", {}).get(part, []):
                        raise ValueError("Hidden instance grouping mismatch")
                    if mask:
                        from unit_bindings import _thin
                        from mod.read_nodes import BOUND, NAME_READ, MASK_READ
                        name_key = _thin(part)
                        for index in mask:
                            meshes = nodes.unit_meshes(entries[index]["id"])
                            match = meshes[meshes["name_key"] == name_key]
                            if (len(match) != 1 or match[0]["flags"] != (BOUND | NAME_READ | MASK_READ)
                                    or match[0]["visibility_raw"] != 0):
                                raise ValueError("Hidden instance not backed by captured mask")
                    binding = info["bindings"].get(part)
                    target, n = _part_matrices(entries, binding, nodes, roots, reflection, info.get("disk_parents", ()))
                    # The independent linear solve and inverse product can
                    # differ near a zero component, even after a float32 cast.
                    if not np.allclose(raw, target.ravel(), rtol=0, atol=1e-9):
                        raise ValueError("Live pose mismatch")
                    verified += n
            if info and Counter(seen) != Counter(info["parts"]):
                raise ValueError("Missing GLB primitives")
        except (KeyError, ValueError, TypeError, IndexError, OSError, np.linalg.LinAlgError):
            mismatch.append(key)
        checked += len(entries)
        linked += sum(x.get("level", 0) in valid_levels for x in entries)
    mismatch.extend(sorted(assets))
    mismatch.extend(sorted(components.keys() - {a["key"] for a in job["assets"]}))
    mismatch.extend(sorted(generated.keys() - {a["key"] for a in job["assets"]}))
    if groups or mismatch:
        issues.append("prepared unit instances differ from captured records")
    origins = job.get("stamps", [])
    stamps_ok = ([x["hash"] for x in stamps] == [x["hash"] for x in origins] and
                 np.array_equal(expected(stamps).ravel(), np.array([x["pose"] for x in origins]).ravel()))
    if not stamps_ok:
        issues.append("stamp transforms or resources differ")
    return dict(checked=checked, missing={k:len(v) for k,v in groups.items()}, mismatched=mismatch,
                baked_road_sources=baked,
                placements=placements, verified_part_poses=verified, masked_placements=masked, with_stamp_reference=linked,
                stamps=len(stamps), stamps_match=stamps_ok)


def compare_attributes(folder, job, issues):
    """Check the frames and extra vertex streams before UE serializes them."""
    checked = vertices = 0
    mismatch = []
    worst = 0.
    for item in job["assets"]:
        if "attributes" not in item:
            continue
        mesh = folder / Path(item["geometry"]).name
        sidecar = folder / Path(item["attributes"]).name
        channels = item["uv_channels"]
        nv, nt = map(int, np.fromfile(mesh, "<u4", count=2))
        stride = 8+2*(channels-1)
        if (not nv or not nt or not 1 <= channels <= 4 or mesh.stat().st_size != 8+nv*32+nt*16
                or not sidecar.is_file() or sidecar.stat().st_size != nv*stride*4):
            mismatch.append(item["key"])
            continue
        data = np.fromfile(mesh, "<f4", count=nv*8, offset=8).reshape(nv, 8)
        more = np.fromfile(sidecar, "<f4").reshape(nv, stride)
        n, t = data[:, 3:6], more[:, :3]
        orthogonal = np.max(np.abs(np.sum(n*t, axis=1)))
        length = np.max(np.abs(np.linalg.norm(t, axis=1)-1))
        worst = max(worst, float(orthogonal), float(length))
        if (not np.isfinite(more).all() or not np.isfinite(data).all() or orthogonal > 1e-5
                or length > 1e-5 or np.any(np.abs(more[:, 3]) != 1)
                or np.any(np.abs(np.linalg.norm(n, axis=1)-1) > 1e-5)):
            mismatch.append(item["key"])
        checked += 1
        vertices += nv
    if mismatch:
        issues.append("invalid extra mesh attributes or tangent basis")
    return dict(checked=checked, vertices=vertices, mismatched=mismatch, max_basis_error=worst)


def check(source):
    meta = load(source / "terrain.json")
    if meta.get("row_zero", "+Y") != "+Y" or not 0 <= meta["radius_squared"] <= 2048**2:
        raise ValueError("Unexpected grid orientation or mission radius")
    height = grid(source, "height.u16", "<u2", meta["width"], meta["height"])
    words = grid(source, "material.u32", "<u4", meta["material_width"], meta["material_height"])
    zones = grid(source, "zone.u32", "<u4", meta["zone_width"], meta["zone_height"])
    issues = []
    if meta.get("levels_complete") is False:
        issues.append("capture reports incomplete level assets")
    scale, bias = meta.get("height_scale_m", 1000)/65535., meta.get("height_offset_m", -500)
    result = dict(issues=issues, height_grid=list(height.shape[::-1]),
                  elevation_range_m=[float(height.min())*scale+bias, float(height.max())*scale+bias],
                  zone_grid=list(zones.shape[::-1]), zone_palette=meta.get("zone_palette"),
                  scatter=scatter(source, height, meta, issues), material=materials(words, issues))
    if (source / "report.json").exists():
        level = load(source / "report.json").get("level")
        if level and Path(level).name == level and (source / level).is_dir():
            result["prepared_level"] = level
            folder = source / level
            job = load(folder / "job.json") if (folder / "job.json").is_file() else None
            slots = sorted(map(int, result["material"]["layers"]))
            result["blend_maps"] = compare_masks(folder, words, slots, job, issues)
            if job:
                from audit_skin import compare_skins
                result["prepared_skins"] = compare_skins(source, folder, job, issues)
                result["prepared_instances"] = compare_instances(source, folder, job, issues)
                result["prepared_units"] = compare_units(source, folder, job, issues)
                result["prepared_attributes"] = compare_attributes(folder, job, issues)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        report = check(args.capture)
    except (OSError, ValueError, KeyError) as exc:
        report = dict(issues=[str(exc)])
    target = args.capture / "check.json"
    target.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(target, report["issues"])
    raise SystemExit(bool(report["issues"]))
