"""Build a static preview of the captured local R16 water heights.

The game's CPU query uses floor(u*(width-1)), floor((1-v)*(height-1))
for clamped game-space UVs. The final row and column are boundary samples,
with no area inside the terrain. The GPU filter and waves are not known.
"""

import math
from pathlib import Path
import struct

import numpy as np


def _rectangles(cells):
    """Merge equal horizontal runs across successive rows without filling holes."""
    active = {}
    height, width = cells.shape
    for y, row in enumerate(cells):
        current = {}
        edges = [0, *(np.flatnonzero(row[1:] != row[:-1]) + 1).tolist(), width]
        for x0, x1 in zip(edges, edges[1:]):
            code = int(row[x0])
            if code:  # R16 zero is the removal plane at -500 m.
                run = (x0, x1, code)
                current[run] = active.pop(run, y)
        for (x0, x1, code), top in active.items():
            yield x0, x1, top, y, code
        active = current
    for (x0, x1, code), top in active.items():
        yield x0, x1, top, height, code


def _vista(inner, vista_m, extent_m):
    # Both dimensions are full widths. Use four disjoint strips so neither
    # local removal cells nor the ring corners get a second water surface.
    if (type(vista_m) not in (float, int) or not -500 < vista_m <= 500
            or type(extent_m) not in (float, int) or not math.isfinite(extent_m)
            or extent_m <= inner or extent_m > np.finfo("f4").max / 100.
            or np.float32(extent_m*50.) <= np.float32(inner*50.)):
        return np.empty((0, 5))
    a, b = inner / 2., extent_m / 2.
    return np.array([[-b, b, -b, -a, vista_m], [-b, b, a, b, vista_m],
                     [-b, -a, -a, a, vista_m], [a, b, -a, a, vista_m]])


def _write(path, boxes, extent):
    # FBuilder::Mesh reads every 8-float vertex before any triangle records.
    # Bound temporary memory even for height maps with little repetition.
    chunk = 16384
    with path.open("wb") as stream:
        stream.write(struct.pack("<II", 4*len(boxes), 2*len(boxes)))
        for start in range(0, len(boxes), chunk):
            rects = boxes[start:start+chunk]
            v = np.zeros((len(rects), 4, 8), "<f4")
            v[:, :, 0] = rects[:, [0, 0, 1, 1]] * 100.
            v[:, :, 1] = rects[:, [2, 3, 3, 2]] * 100.
            v[:, :, 2] = rects[:, 4, None] * 100.
            v[:, :, 5] = 1.
            v[:, :, 6:] = v[:, :, :2] / (extent * 100.) + .5
            v.tofile(stream)
        # Clockwise from above, positive-Z vertex normals, material slot zero.
        corners = np.array([[0, 1, 2, 0], [0, 2, 3, 0]], "<u4")
        for start in range(0, len(boxes), chunk):
            ids = np.arange(start, min(start+chunk, len(boxes)), dtype="<u4")
            tris = np.tile(corners, (len(ids), 1, 1))
            tris[:, :, :3] += 4 * ids[:, None, None]
            tris.tofile(stream)


def boundary_mask(wet):
    """Four-connected exterior, only for grids with a fully submerged rim."""
    if not (wet[0].all() and wet[-1].all() and wet[:, 0].all() and wet[:, -1].all()):
        raise ValueError("Not an enclosed shoreline")
    remaining = wet.copy()
    queue = [(0, 0)]
    runs = 0
    while queue:
        y, x = queue.pop()
        row = remaining[y]
        if not row[x]:
            continue
        # The arctic mission needs ~6700 runs. Never expand an arbitrary
        # pathological checkerboard into millions of separate quads.
        runs += 1
        if runs > 100000:
            raise ValueError("Boundary too fragmented for water preview")
        left = np.flatnonzero(~row[:x])
        right = np.flatnonzero(~row[x:])
        lo = left[-1] + 1 if left.size else 0
        hi = right[0] + x if right.size else wet.shape[1]
        row[lo:hi] = False
        for other in (y - 1, y + 1):
            if 0 <= other < wet.shape[0]:
                changes = np.diff(remaining[other, lo:hi], prepend=False, append=False)
                queue.extend((other, lo + col) for col in np.flatnonzero(changes)[::2])
    return wet & ~remaining


def build_boundary_mesh(boundary, folder, level_m, extent_m):
    """Use the regional level only on quads touching an exterior low sample.

    Do not synthesize an R16 capture or fill isolated pools. Row zero
    maps to UE -Y, as for a captured grid. The water mesh stops beneath
    dry terrain where all four corners of a Landscape cell are dry.
    """
    n, m = boundary.shape
    if n != m or not 2 <= n <= 4096 or boundary.dtype != bool or not -500 < level_m < 500:
        raise ValueError("Malformed boundary preview")
    cells = (boundary[:-1, :-1] | boundary[1:, :-1] | boundary[:-1, 1:] | boundary[1:, 1:])
    wet = int(cells.sum())
    if not 0 < wet < cells.size:
        raise ValueError("Expected wet and dry terrain")
    boxes = np.fromiter(_rectangles(cells), dtype=(np.float64, 5))
    boxes[:, :4] = (boxes[:, :4] / (n-1) - .5) * 2048.
    boxes[:, 4] = level_m
    ring = _vista(2048., level_m, extent_m)
    total = len(boxes) + len(ring)
    output = Path(folder).resolve() / "SM_WaterSurface.mesh"
    _write(output, np.vstack([boxes, ring]), 2048.)
    return dict(key="SM_WaterSurface", geometry=str(output), materials=[dict(key="M_WaterPreview")],
                rectangles=len(boxes), vista_rectangles=len(ring), vertices=4*total, triangles=2*total,
                wet_cells=wet, dry_cells=cells.size-wet, inferred_boundary=True, level_m=level_m,
                sampling="exterior_connected_terrain", gpu_sampling_verified=False)


def build_water_mesh(surface, folder, vista_m=None, extent_m=None):
    """Return a world-space UE mesh, or None when all interior cells are dry.

    Optional vista_m is the outer plane height, and extent_m its full width.
    """
    w, h = surface["width"], surface["height"]
    extent, scale, offset = surface["extent_m"], surface["scale_m"], surface["offset_m"]
    path = Path(surface["height_file"])
    if (type(w) is not int or type(h) is not int or not 2 <= w <= 1024 or not 2 <= h <= 1024
            or surface["row_zero"] != "+Y" or (extent, scale, offset) != (2048, 1000, -500)
            or surface.get("sampling", "floor_clamp_n_minus_1") != "floor_clamp_n_minus_1"
            or path.stat().st_size != w*h*2):
        raise ValueError("Unsupported or malformed water height grid")
    raw = np.fromfile(path, "<u2").reshape(h, w)
    cells = raw[:-1, :-1]
    wet = int(np.count_nonzero(cells))
    if not wet:
        return None
    boxes = np.fromiter(_rectangles(cells), dtype=(np.float64, 5))
    # The importer reflects game Y. Row zero (game +Y) starts at UE -Y.
    boxes[:, :2] = (boxes[:, :2] / (w-1) - .5) * extent
    boxes[:, 2:4] = (boxes[:, 2:4] / (h-1) - .5) * extent
    boxes[:, 4] = boxes[:, 4] * (scale / 65535.) + offset
    ring = _vista(extent, vista_m, extent_m)
    total = len(boxes) + len(ring)
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "SM_WaterSurface.mesh"
    _write(output, np.vstack([boxes, ring]) if len(ring) else boxes, extent)
    return dict(key="SM_WaterSurface", geometry=str(output), materials=[dict(key="M_WaterPreview")],
                rectangles=len(boxes), vista_rectangles=len(ring), vertices=4*total, triangles=2*total,
                wet_cells=wet, dry_cells=cells.size-wet, boundary_only_samples=w+h-1,
                sampling="cpu_floor", gpu_sampling_verified=False)
