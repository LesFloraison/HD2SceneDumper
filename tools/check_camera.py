"""Compare two captured UE views with a local reference without changing any image.

Usage: python -B tools/check_camera.py <conversion folder>
Inputs: Game.png, BeforeCamera.png, Camera.png and optional CameraRegions.json
Output: CameraCheck.json
"""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image


def _read(path):
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"))


def compare(game, before, after, regions):
    """Per-channel absolute byte error on the UE grid, without image registration."""
    h, w = after.shape[:2]
    rh, rw = game.shape[:2]
    if before.shape != after.shape or before.shape != (h, w, 3) or game.shape != (rh, rw, 3):
        raise ValueError("Expected RGB frames and identical UE viewport sizes")
    if abs(w - h * rw / rh) > 1:
        raise ValueError("Reference and UE frame aspect ratios disagree")
    # A 16:9 viewport may be a fraction of a pixel off after cropping.
    rows = np.floor((np.arange(h) + .5) * rh / h).astype(int)
    cols = np.floor((np.arange(w) + .5) * rw / w).astype(int)
    ref = game[rows[:, None], cols].astype(np.int16)
    errors = [np.abs(view - ref) for view in (before, after)]
    result = {}
    for label, bounds in regions.items():
        if not isinstance(bounds, list) or len(bounds) != 4 or not all(
                type(x) in (int, float) and math.isfinite(x) for x in bounds):
            raise ValueError(f"Malformed region {label}")
        l, t, r, b = bounds
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
            raise ValueError(f"Out of bounds region {label}")
        left, top, right, bottom = map(math.ceil, (l*w, t*h, r*w, b*h))
        pixels = (right-left)*(bottom-top)
        if pixels <= 0:
            raise ValueError(f"Empty region {label}")
        old, new = [round(float(delta[top:bottom, left:right].mean()), 2) for delta in errors]
        result[label] = dict(bounds=bounds, pixels=pixels, before=old, after=new)
    return dict(width=w, height=h, reference_width=rw, reference_height=rh, regions=result)


def check(folder):
    paths = [folder / name for name in ("Game.png", "BeforeCamera.png", "Camera.png")]
    config = folder / "CameraRegions.json"
    regions = json.loads(config.read_bytes()) if config.is_file() else {"frame": [0, 0, 1, 1]}
    result = compare(*(_read(p) for p in paths), regions)
    result.update(sha256={p.name: sha256(p.read_bytes()).hexdigest() for p in paths},
                  metric="Mean absolute difference of displayed RGB bytes (0..255), nearest reference pixel "
                         "centres at UE resolution. Normalized [left,top,right,bottom) regions. "
                         "This measures one view, not layout accuracy or whole-map fidelity.")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    result = check(folder)
    (folder / "CameraCheck.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    for name, row in result["regions"].items():
        print(f"{name}: {row['before']:.2f} -> {row['after']:.2f}")
