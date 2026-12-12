"""Predict type-0 route-cell sites before Voronoi triangulation, build 25480438."""
from pathlib import Path

import numpy as np
from numpy import float32 as f32

from generation_grid import _float, compare_sites, grid_bounds, verify_site_trace
from generation_passes import pass_seed


class _Stream:
    def __init__(self, seed):
        self.state = pass_seed(seed, "generate_routes")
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


def _poisson(rng, spacing, lo, hi):
    # +F2D370. The engine floors the grid dimensions and clamps partial
    # cells on the high side. An occupied cell is always ineligible.
    cell = spacing / np.sqrt(f32(2))
    side = hi - lo
    count = int(side / cell)
    if not 1 <= count <= 64:
        raise ValueError("Unsupported route cell grid size")

    def index(x):
        return min(count - 1, max(0, int((x - lo) / cell)))

    first = (lo + rng.fraction() * side, lo + rng.fraction() * side)
    grid = {(index(first[0]), index(first[1])): first}
    points = [first]
    active = [first]
    limit = spacing * spacing
    while active:
        i = rng.draw() % len(active)
        parent = active[i]
        for _ in range(30):
            candidate = _candidate(parent, spacing, rng)
            x, y = candidate
            if not (lo < x < hi and lo < y < hi) or _distance2(parent, candidate) < limit:
                continue
            key = (index(x), index(y))
            if key in grid:
                continue
            xs = range(index(x - spacing), index(x + spacing) + 1)
            ys = range(index(y - spacing), index(y + spacing) + 1)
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


def predict_routes(seed, *, mission_fraction, margin, world=2048, spacing=40, fraction=680 / 1024):
    """Compute route-cell sites from the attempt seed and generation settings.

    mission_fraction is SetupMissionDistance's normalized mission radius.
    margin is the generation settings' extra distance in metres. The return
    value includes RNG consumption as a separate, exact check on rejections.
    """
    rng = _Stream(seed)
    bounds = grid_bounds(world, fraction)
    lo, hi, cutoff = map(f32, bounds)
    center = f32(world) * f32(.5)
    spacing, mission_fraction, margin = (f32(_float(x)) for x in (spacing, mission_fraction, margin))
    if not (1 <= spacing <= world and 0 < mission_fraction <= 1 and 0 <= margin <= world):
        raise ValueError("Invalid route generation settings")
    inner_fraction = (center * mission_fraction + margin) / center  # +F41EC5
    points = _poisson(rng, spacing, lo, hi)
    original_count = len(points)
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
            or sample["map_type"] != 0 or sample.get("finalized") is not False):
        raise ValueError("Only pre-finalization type-0 route sites are supported")
    prediction = predict_routes(sample.get("seed"), **{k: sample.get(k) for k in
                                ("mission_fraction", "margin", "world", "spacing", "fraction")})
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
