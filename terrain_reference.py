"""Offline CPU reference for build 25480438, terrain 0x972691f0d6cab16b.

Run python -B terrain_reference.py captures/<id> to compare every material
cell centre at LOD0 against the original split RGBA weight sampler in
GroundBlend.inl. No GPU, game connection or changes to the capture are needed.

Instruction numbers below are zero-based D3DDisassemble(..., flags=0) lines
for PS +353880, DXBC SHA256
e2e6cffce18ae8f197616c8b100aaab526a7159fe60a9b28a5c2d002d25afd50.
This models a specific offline variant. It does not establish the active
variant, higher material-map mips, physical sampler precision or final colour.
"""

import argparse
import json
from pathlib import Path
from typing import NamedTuple

import numpy as np


class Selection(NamedTuple):
    ids: np.ndarray       # (N,3) in ascending compositing order
    weights: np.ndarray   # (N,3) normalized, then thresholded
    discard: np.ndarray   # (N,) discard takes precedence over ids/weights


def lookup(grid, uv):
    """PS 154–171. grid is the selected integer mip, uv is normalized.

    VS +346784:177–182 maps world XY to UV as
    (.5 + [X,-Y]/2048) * (1 - 1/size) + .5/size. PS uses a single mip
    floor(lod), not trilinear filtering. No other mips are inferred here.
    """
    h, w = grid.shape
    p = np.asarray(uv, dtype=np.float32).reshape(-1, 2) * np.array([w, h], "f4") - .5
    x, y = p.astype(np.int32).T  # ftoi truncates toward zero, unlike frac

    def load(i, j):
        # D3D Texture2D.Load returns 0 out of bounds.
        valid = (i >= 0) & (i < w) & (j >= 0) & (j < h)
        return np.where(valid, grid[j.clip(0, h-1), i.clip(0, w-1)], 0)

    words = np.stack((load(x, y), load(x+1, y), load(x, y+1), load(x+1, y+1)), axis=1)
    return words, p - np.floor(p)


def _decode(words, fraction, arithmetic):
    # PS 172–208. Corner order 00,10,01,11. Keep channels contiguous in N.
    quad = np.asarray(words, dtype="<u4").reshape(-1, 4).T.copy()
    fx, fy = np.broadcast_to(np.asarray(fraction, "f4"), (quad.shape[1], 2)).T
    factors = np.stack(((1-fx)*(1-fy), fx*(1-fy), (1-fx)*fy, fx*fy))
    ids = np.stack([(quad >> k & 31).astype("u1") for k in (26, 21, 16)], axis=1)
    b, c = (quad >> 8 & 255).astype("f4"), (quad & 255).astype("f4")
    if arithmetic == "bytes":
        # Keep a common factor of 255 until normalization. This is exact at
        # dyadic test positions such as the centre and isolates encounter order.
        a = 255-b-c
    elif arithmetic in ("float32", "fused"):
        inv = np.float32(1/255)  # 0x3b808081
        if arithmetic == "fused":
            # Alternate model for drivers that contract the two inverse MADs.
            a = (1-b.astype("f8")*inv).astype("f4")
            a = (a-c.astype("f8")*inv).astype("f4")
        else:
            a = (1-b*inv)-c*inv
        b, c = b*inv, c*inv
    else:
        raise ValueError("Unsupported arithmetic")
    return ids, np.stack((a, b, c), axis=1)*factors[:, None], (quad[2] >> 31) != 0


def _consider(ids, weights, key, amount):
    # PS 324–422: strictly greater replaces the minimum. On a tie, evict
    # z before y before x, regardless of the ID in that component.
    x, y, z = weights
    evict_z = z <= np.minimum(x, y)
    evict_y = ~evict_z & (y <= x)
    for k, evict in enumerate((~(evict_y | evict_z), evict_y, evict_z)):
        replace = evict & (amount > weights[k])
        np.copyto(weights[k], amount, where=replace)
        np.copyto(ids[k], key, where=replace)


def _finish(ids, weights, discard):
    # PS 423–440. No second normalization after the 0.001 cut.
    total = (weights[0]+weights[1])+weights[2]
    weights /= np.where(total > 0, total, np.float32(1))
    drop = weights < np.float32(.001)
    ids[drop], weights[drop] = 0, 0
    for a, b in ((1, 2), (0, 2), (0, 1)):
        swap = ids[a] > ids[b]
        for table in (ids, weights):
            table[a, swap], table[b, swap] = table[b, swap], table[a, swap]
    return Selection(ids.T, weights.T, discard)


def native(words, fraction=(.5, .5), *, arithmetic="float32"):
    """Select three contributors per quad, starting with the 00 triplet."""
    ids, weights, discard = _decode(words, fraction, arithmetic)
    # PS 209–323. Fold matches into earlier corners before top-three
    # selection. A nonzero ID with a zero weight can still receive a match.
    # Repeated IDs in a *single* corner are not combined by this shader.
    for later in range(1, 4):
        for earlier in range(later):
            for k in range(3):
                match = ids[earlier] == ids[later, k]
                hit = match.any(axis=0)
                weights[earlier] += weights[later, k] * match
                ids[later, k, hit] = 0
                weights[later, k, hit] = 0
    for corner in range(1, 4):
        for k in range(3):
            _consider(ids[0], weights[0], ids[corner, k], weights[corner, k])
    return _finish(ids[0], weights[0], discard)


def split_masks(words, fraction=(.5, .5), *, counts=None):
    """Ideal LOD0 bilinear RGBA masks, one channel per ID in ascending order.

    Model the pre-fix shader's candidate traversal independently of hardware
    sampler rounding. Equal contributions stay equal at exact cell centres.
    """
    keys, amounts, _ = _decode(words, fraction, "bytes")
    n = keys.shape[-1]
    channels = np.zeros((32, n), dtype="f4")
    rows = np.arange(n)
    for corner in range(4):
        for k in range(3):
            channels[keys[corner, k], rows] += amounts[corner, k]
    ids = np.zeros((3, n), dtype="u1")
    weights = np.zeros((3, n), dtype="f4")
    fourth = np.zeros(n, dtype="f4")
    for key in range(1, 32):
        if channels[key].any():
            if counts is not None:
                np.maximum(fourth, np.minimum(weights.min(axis=0), channels[key]), out=fourth)
            _consider(ids, weights, np.uint8(key), channels[key])
    if counts is not None:
        counts["over_three"] += int(np.count_nonzero(fourth > 0))
        counts["third_fourth_ties"] += int(np.count_nonzero((fourth > 0) & (weights.min(axis=0) == fourth)))
    return _finish(ids, weights, np.zeros(n, dtype=bool))


def blend(selection, heights):
    """Pack the PS imp_map word, supplying post-rotation displacement R per slot.

    At mode 1 the source samples A,B with unrotated UV derivatives, then
    h = lerp(A,B,saturate(4*((A+t+1)-(2*(1-t)+B)))); t is the rotation
    phase. No texture sampling or dynamic displacement is assumed here.
    """
    ids = selection.ids.astype("u4")
    heights = np.broadcast_to(np.asarray(heights, "f4"), ids.shape)
    heights = np.where((ids == 31) | (ids == 0), np.float32(.5), heights)
    # PS 454–462: turn normalized contributions into sequential opacities.
    x, y, z = selection.weights.T
    remainder = 1-z
    middle = np.divide(y, remainder, out=np.zeros_like(y), where=remainder >= .0001)
    remainder = np.where(remainder < .0001, remainder, remainder-y)
    first = np.divide(x, remainder, out=np.zeros_like(x), where=remainder >= .0001)
    # PS 576–585,645–656,716–734. Carry unquantized height between passes.
    result = (ids[:, 0] << 26) | (ids[:, 1] << 21) | (ids[:, 2] << 16)
    base = np.float32(.5)
    for k, p in enumerate((first, middle, z)):
        h = heights[:, k]
        curve = 2*p*(2*p*p - 3*p + 2)
        alpha = np.clip(.5 + 5*(((curve+h)-1) - ((base+1)-curve)), 0, 1)
        base = base + alpha*(h-base)
        if k:
            result |= (alpha*255).astype("u4") << (8 if k == 1 else 0)
    return result


def compare(grid, *, rows=32):
    """Evaluate all LOD0 cell centres. Half-texel offsets are exactly dyadic."""
    h, w = grid.shape
    if min(w, h) < 2 or rows < 1:
        raise ValueError("Expected a 2D grid and positive row batch size")
    models = {key: dict(different_ids=0, different_imp_map_at_constant_height=0)
              for key in ("bytes", "float32", "fused")}
    counts = dict(cell_centres=(w-1)*(h-1), over_three=0, third_fourth_ties=0, discarded=0,
                  selection_vs_ideal_split_masks=models, inverse_mad_sensitive_ids=0)
    for start in range(0, h-1, rows):
        block = grid[start:start+rows+1]
        words = np.lib.stride_tricks.sliding_window_view(block, (2, 2)).reshape(-1, 4)
        mask = split_masks(words, counts=counts)
        mask_packed = blend(mask, .5)
        for name, result in models.items():
            selected = native(words, arithmetic=name)
            if name == "float32":
                unfused = selected.ids
                counts["discarded"] += int(np.count_nonzero(selected.discard))
            if name == "fused":
                counts["inverse_mad_sensitive_ids"] += int(np.count_nonzero(
                    (selected.ids != unfused).any(axis=1) & ~selected.discard))
            diff = (mask.ids != selected.ids).any(axis=1) & ~selected.discard
            result["different_ids"] += int(np.count_nonzero(diff))
            result["different_imp_map_at_constant_height"] += int(np.count_nonzero(
                (mask_packed != blend(selected, .5)) & ~selected.discard))
            if "example" not in result and diff.any():
                i = int(diff.argmax())
                result["example"] = dict(col=i % (w-1), row=start + i // (w-1),
                                         words=[f"0x{x:08x}" for x in words[i]],
                                         split=mask.ids[i].tolist(), selected=selected.ids[i].tolist())
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    meta = json.loads((args.capture / "terrain.json").read_bytes())
    shape = (meta["material_height"], meta["material_width"])
    path = args.capture / "material.u32"
    if path.stat().st_size != shape[0]*shape[1]*4:
        raise ValueError("Incorrect material map size")
    grid = np.memmap(path, dtype="<u4", mode="r", shape=shape)
    print(json.dumps(compare(grid), indent=2))


if __name__ == "__main__":
    main()
