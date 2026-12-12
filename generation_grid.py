"""Build 25480438, op 0x25. Compute the disk of sites supplied to jc_voronoi.

Only the world size and two generation settings enter the calculation. This
regular grid is independent of mission randomness. The separate route-cell
diagram can use a Poisson disk and is outside the scope of this check.
"""
from collections import Counter
import json
import math
from pathlib import Path
import struct


def _float(value):
    if type(value) not in (int, float) or not -3.4e38 <= value <= 3.4e38:
        raise ValueError("Expected a finite float32")
    return struct.unpack("<f", struct.pack("<f", value))[0]


def grid_bounds(world, fraction):
    """Site square and cutoff shared by the two Voronoi diagrams, in metres."""
    world, fraction = map(_float, (world, fraction))
    if not (1 <= world <= 65536 and 0 < fraction <= 1):
        raise ValueError("Invalid level generation settings")
    # InitLevel +F716ED..F71772. The one metre margin is applied before clamping.
    center = _float(world * .5)
    radius = _float(center * fraction)
    lo = max(_float(_float(center - radius) - 1), 0.)
    hi = min(_float(_float(center + radius) + 1), world)
    return lo, hi, min(_float(radius + 1), world)


def predict_grid(world=2048, spacing=16, fraction=680 / 1024):
    """Return ((square_min, square_max, cutoff), ordered (x, y) sites) in metres.

    Default parameters are for the normal map. Rounding follows the engine's
    single-precision instructions, including the squared distance test.
    """
    lo, hi, cutoff = grid_bounds(world, fraction)
    spacing = _float(spacing)
    if not 0 < spacing <= world:
        raise ValueError("Invalid grid spacing")
    center = _float(_float(world) * .5)
    # +C126C0, row-major, with the half-cell shift even for an odd count.
    side = _float(hi - lo)
    count = math.ceil(_float(side / spacing))
    if not 1 <= count <= 256:
        raise ValueError("Unsupported grid size")
    origin = _float(lo + _float(side * .5))
    offsets = [_float(_float(_float((i - count // 2) * spacing) + spacing * .5) + origin)
               for i in range(count)]
    points = [(x, y) for y in offsets for x in offsets]
    # GenerateVoronoi +F3FB12..F3FB7D removes outliers by swapping in the tail.
    dist = {x: _float(_float(center - x) ** 2) for x in offsets}
    limit = _float(cutoff * cutoff)
    i = 0
    while i < len(points):
        x, y = points[i]
        if _float(dist[x] + dist[y]) > limit:
            points[i] = points[-1]
            points.pop()
        else:
            i += 1
    return (lo, hi, cutoff), points


def compare_sites(sample, expected_bounds, expected, capacity):
    """Compare all observed sites as a multiset. jc_voronoi reorders its input."""
    if (not isinstance(sample, dict) or type(sample.get("finalized")) is not bool
            or type(sample.get("seed")) is not int or not 0 <= sample["seed"] <= 0xffffffff
            or type(sample.get("progress")) is not int or not 1 <= sample["progress"] <= 256):
        raise ValueError("Expected a grid trace sample")
    bounds = sample.get("bounds")
    if not isinstance(bounds, list) or len(bounds) != 3:
        raise ValueError("Expected three grid bounds")
    bounds_ok = tuple(map(_float, bounds)) == expected_bounds
    sites = sample.get("sites")
    if not isinstance(sites, list) or len(sites) > capacity or any(
            not isinstance(xy, list) or len(xy) != 2 for xy in sites):
        raise ValueError("Invalid site list")
    actual = Counter(tuple(map(_float, xy)) for xy in sites)
    matches = sum((Counter(expected) & actual).values())
    return dict(seed=sample["seed"], progress=sample["progress"], finalized=sample["finalized"],
                world=sample["world"], spacing=sample["spacing"], fraction=sample["fraction"],
                expected_bounds=expected_bounds, bounds_match=bounds_ok, expected_sites=len(expected),
                observed_sites=len(sites), matching_sites=matches,
                verified=bounds_ok and 0 < matches == len(sites) == len(expected))


def verify_grid(sample: dict) -> dict:
    # FinalizeVoronoi (+C1F879) targets the separate route buffers. The
    # sampling time does not relax the exact checks against op 0x25's buffer.
    if not isinstance(sample, dict):
        raise ValueError("Expected a grid trace sample")
    bounds, sites = predict_grid(sample.get("world"), sample.get("spacing"), sample.get("fraction"))
    return compare_sites(sample, bounds, sites, 5680)


def verify_site_trace(path, check):
    """Read the optional first-available grid sample for each observed seed."""
    samples = []
    try:
        with Path(path).open(encoding="utf-8") as stream:
            for line in stream:
                samples.append(check(json.loads(line)))
    except (OSError, ValueError) as exc:
        # Diagnostics are independent of scene generation and import.
        return dict(verified=False, samples=samples, issue=str(exc))
    return dict(verified=bool(samples) and all(s["verified"] for s in samples), samples=samples)


def verify_grid_trace(path: Path) -> dict:
    return verify_site_trace(path, verify_grid)
