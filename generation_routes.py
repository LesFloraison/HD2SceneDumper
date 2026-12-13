"""Predict ordinary and city route-cell sites before Voronoi triangulation, build 25480438."""
from pathlib import Path

import numpy as np
from numpy import float32 as f32

from generation_grid import _float, compare_sites, grid_bounds, predict_grid, verify_site_trace
from generation_passes import pass_seed


class _Stream:
    def __init__(self, seed, name="generate_routes"):
        self.state = pass_seed(seed, name)
        self.draws = 0

    def draw(self):
        self.state = (self.state * 0x5851f42d4c957f2d + 0x14057b7ef767814f) & 0xffffffffffffffff
        self.draws += 1
        return self.state >> 32

    def fraction(self):
        return f32(self.draw()) * f32(2 ** -32)


def _candidate(point, radius, rng):
    # +F2CEF0. The two rational approximations, projection and normalization
    # must each round to float32. Standard sin/cos change rejection decisions.
    pi = f32(np.pi)
    half_pi = f32(np.pi / 2)
    tau = f32(2 * np.pi)
    a = rng.fraction() * tau
    z = rng.fraction() * f32(2) - f32(1)
    projection = np.sqrt(f32(1) - z * z)
    b = a if a < pi else a - pi
    y = f32(16) * b * (pi - b) / (f32(49.348026275634766) - f32(4) * b * (pi - b))
    if a >= pi:
        y = -y
    a = (a + half_pi) % tau
    b = (a if a < pi else a - pi) - half_pi
    pi_squared = f32(9.86960506439209)
    x = (pi_squared - f32(4) * (b * b)) / (b * b + pi_squared)
    if a >= pi:
        x = -x
    x *= projection
    y *= projection
    length = np.sqrt(x * x + y * y)
    distance = rng.fraction() * radius + radius
    if length < f32(.0001):
        return point
    return point[0] + (x / length) * distance, point[1] + (y / length) * distance


def _distance2(a, b):
    x, y = a[0] - b[0], a[1] - b[1]
    return x * x + y * y


def poisson_rectangle(rng, spacing, bounds, *, grid_limit=64):
    # +F2D370. The engine floors the grid dimensions and clamps partial
    # cells on the high side. An occupied cell is always ineligible.
    left, bottom, right, top = map(f32, bounds)
    width, height = right - left, top - bottom
    if not spacing > 0 or width <= 0 or height <= 0:
        raise ValueError("Invalid Poisson bounds or spacing")
    cell = spacing / np.sqrt(f32(2))
    cols, rows = int(width / cell), int(height / cell)
    if not cols or not rows:
        return []
    if max(cols, rows) > grid_limit:
        raise ValueError("Unsupported route cell grid size")

    def ix(x):
        return min(cols - 1, max(0, int((x - left) / cell)))

    def iy(y):
        return min(rows - 1, max(0, int((y - bottom) / cell)))

    first = (left + rng.fraction() * width, bottom + rng.fraction() * height)
    grid = {(ix(first[0]), iy(first[1])): first}
    points = [first]
    active = [first]
    limit = spacing * spacing
    while active:
        i = rng.draw() % len(active)
        parent = active[i]
        for _ in range(30):
            candidate = _candidate(parent, spacing, rng)
            x, y = candidate
            if not (left < x < right and bottom < y < top) or _distance2(parent, candidate) < limit:
                continue
            key = ix(x), iy(y)
            if key in grid:
                continue
            xs = range(ix(x - spacing), ix(x + spacing) + 1)
            ys = range(iy(y - spacing), iy(y + spacing) + 1)
            if any((u, v) in grid and _distance2(grid[u, v], candidate) < limit
                   for u in xs for v in ys):
                continue
            grid[key] = candidate
            points.append(candidate)
            active.append(candidate)
            break
        else:
            active[i] = active[-1]
            active.pop()
    return points


def predict_routes(seed, *, mission_fraction, margin, world=2048, spacing=40, fraction=680 / 1024,
                   map_type=0):
    """Compute route-cell sites from the attempt seed and generation settings.

    mission_fraction is SetupMissionDistance's normalized mission radius.
    margin is the generation settings' extra distance in metres. The return
    value includes RNG consumption as a separate, exact check on rejections.
    """
    rng = _Stream(seed)
    bounds = grid_bounds(world, fraction)
    lo, hi, _ = map(f32, bounds)
    center = f32(world) * f32(.5)
    spacing, mission_fraction, margin = (f32(_float(x)) for x in (spacing, mission_fraction, margin))
    if not (1 <= spacing <= world and 0 < mission_fraction <= 1 and 0 <= margin <= world):
        raise ValueError("Invalid route generation settings")
    inner_fraction = (center * mission_fraction + margin) / center  # +F41EC5
    if map_type == 1:
        # +F36152 calls the same square generator as the fine grid.
        # predict_grid already performed the first, deterministic sweep.
        _, sites = predict_grid(world, float(spacing), fraction)
        points = [(f32(x), f32(y)) for x, y in sites]
    elif map_type in (0, 3):
        # +F36099..+F36152. Hive worlds take the ordinary Poisson branch.
        points = poisson_rectangle(rng, spacing, (lo, lo, hi, hi))
    else:
        raise ValueError("Unsupported route map type")
    if not points:
        raise ValueError("Unsupported route cell grid size")
    original_count = int(np.ceil((hi-lo)/spacing))**2 if map_type == 1 else len(points)
    return filter_route_sites(rng, points, bounds, center, inner_fraction, original_count)


def filter_route_sites(rng, points, bounds, center, inner_fraction, original_count):
    """Filter an op 7 site array in place, preserving tail swaps and RNG order."""
    cutoff = f32(bounds[2])
    # +F36230..F3630F. Separate sweeps are important: tail swaps affect
    # which point gets which draw. Keep all inner points and ~20% outside.
    for outer, threshold in ((True, cutoff), (False, inner_fraction * center)):
        i = 0
        while i < len(points):
            distance = _distance2(points[i], (center, center))
            if outer:
                remove = distance > threshold * threshold
            else:
                remove = distance >= threshold * threshold and rng.fraction() > f32(.2)
            if remove:
                points[i] = points[-1]
                points.pop()
            else:
                i += 1
    return dict(bounds=bounds, sites=[(float(x), float(y)) for x, y in points],
                inner_fraction=float(inner_fraction), square_sites=original_count,
                draws=rng.draws, end_state=rng.state)


def verify_routes(sample):
    if (not isinstance(sample, dict) or type(sample.get("map_type")) is not int
            or sample["map_type"] not in (0, 1, 3) or sample.get("finalized") is not False):
        raise ValueError("Expected pre-finalization ordinary, colony or hive route sites")
    prediction = predict_routes(sample.get("seed"), **{k: sample.get(k) for k in
                                ("mission_fraction", "margin", "world", "spacing", "fraction", "map_type")})
    result = compare_sites(sample, prediction["bounds"], prediction["sites"], 1024)
    result.update(mission_fraction=sample["mission_fraction"], margin=sample["margin"],
                  inner_fraction=prediction["inner_fraction"], square_sites=prediction["square_sites"],
                  draws=prediction["draws"], expected_end_state=prediction["end_state"],
                  observed_end_state=sample.get("end_state"))
    result["verified"] = (result["verified"] and prediction["inner_fraction"] == _float(sample.get("inner_fraction"))
                          and type(sample.get("end_state")) is int and sample["end_state"] == prediction["end_state"])
    return result


def verify_route_trace(path: Path) -> dict:
    return verify_site_trace(path, verify_routes)
