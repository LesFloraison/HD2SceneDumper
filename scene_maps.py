"""Local shaded relief previews of the captured or generated terrain grid."""
import hashlib
import io
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import numpy as np
from PIL import Image


_SIZE = 800
_VERSION = b"relief-v2"
_RENDER_LOCK = Lock()
_STOPS = np.array([
    (14, 32, 36), (18, 46, 49), (25, 63, 63), (40, 79, 73),
    (63, 97, 84), (93, 118, 97), (134, 143, 118), (177, 174, 148), (215, 210, 183),
])
_RAMP = np.column_stack([np.interp(np.linspace(0, len(_STOPS)-1, 256),
                                   np.arange(len(_STOPS)), colors)
                         for colors in _STOPS.T]).astype(np.float32)


def _metadata(folder):
    meta = json.loads((folder / "terrain.json").read_bytes())
    if (not isinstance(meta, dict) or not {"width", "height", "extent_m"} <= meta.keys()
            or any(type(meta[key]) not in (int, float) for key in (
                "extent_m", "radius_squared", "height_scale_m", "height_offset_m") if key in meta)):
        raise ValueError("Missing terrain dimensions")
    return meta


def _window(meta):
    """Centered square spanning the scatter diameter, in source pixels and metres."""
    n = meta["width"]
    extent = float(meta["extent_m"])
    radius2 = float(meta.get("radius_squared", 0))
    if (type(n) is not int or not 2 <= n <= 16384 or n != meta["height"]
            or not 1e-3 <= extent <= 1e6 or not math.isfinite(radius2) or radius2 < 0):
        raise ValueError("Invalid terrain dimensions")
    half = min(extent / 2, math.sqrt(radius2)) if radius2 else extent / 2
    pad = min((n-2)//2, round(n*(.5-half/extent)))
    return n, pad, (n-2*pad)*extent/n


def terrain_extent(folder: Path) -> float:
    """Side length of terrain_png in metres, including rounding to source pixels."""
    return _window(_metadata(Path(folder)))[2]


def _elevation(folder, meta, n, pad):
    if "height_scale_m" not in meta or "height_offset_m" not in meta:
        raise ValueError("Missing terrain height metadata")
    scale, offset = float(meta["height_scale_m"]), float(meta["height_offset_m"])
    orientation = meta.get("row_zero", "+Y")
    if (orientation not in ("+Y", "-Y") or not 0 < scale <= 1e6 or not abs(offset) <= 1e6):
        raise ValueError("Invalid terrain height metadata")
    path = folder / "height.u16"
    if path.stat().st_size != n*n*2:
        raise ValueError("Incomplete height.u16")
    # Never expand the full 4096² field to floats. Filter to display size first.
    height = np.memmap(path, dtype="<u2", mode="r", shape=(n, n))
    reduced = Image.fromarray(height).resize((_SIZE, _SIZE), Image.Resampling.BOX,
                                             box=(pad, pad, n-pad, n-pad))
    z = np.array(reduced, dtype=np.float32)
    z *= scale / 65535
    z += offset
    return z if orientation == "+Y" else z[::-1]


def _zone_tint(folder, meta, n, pad):
    """A subtle tonal distinction between blended zone slots, not an altitude."""
    path = folder / "zone.u32"
    if not path.exists():
        return 0.
    width, height = meta.get("zone_width", n), meta.get("zone_height", n)
    if (type(width) is not int or not 1 <= width <= 16384 or width != height
            or path.stat().st_size != width*height*4):
        raise ValueError("Invalid or incomplete zone.u32")
    grid = np.memmap(path, dtype="<u4", mode="r", shape=(width, width))
    coords = ((pad+(np.arange(_SIZE)+.5)*(n-2*pad)/_SIZE)*width/n).astype(int)
    words = grid[np.ix_(coords, coords)]
    if meta.get("row_zero") == "-Y":
        words = words[::-1]
    a, b = (words >> 12) & 31, (words >> 7) & 31
    if (a+b > 31).any():
        raise ValueError("Invalid zone coefficients")
    tint = np.zeros(words.shape, dtype=np.float32)
    shades = np.resize(np.array([0., .035, -.03, .06, -.055], dtype=np.float32), 32)
    for shift, weight in ((27, a), (22, b), (17, 31-a-b)):
        tint += shades[(words >> shift) & 31] * (weight.astype(np.float32)/31)
    return tint


def _render(folder, meta):
    n, pad, metres = _window(meta)
    z = _elevation(folder, meta, n, pad)
    # Quantile anchors prevent distant cliffs and flat sea floors from consuming
    # the whole colour range. Contours always use multiples of real metres.
    low, mid, upper, high = np.percentile(z[::4, ::4], (8, 56, 75, 99))
    bottom = max(low, mid-1.5*max(3., high-mid))
    span = max(6., high-bottom)
    index = ((z-float(bottom))/float(span)).clip(0, 1)
    # On flat city maps the perimeter is often the only high ground. A mild
    # lift of the low tones keeps shallow foundations and pavement visible.
    lift = float(np.clip((.4-(upper-bottom)/span)*3, 0, 1))
    if lift:
        index += (np.sqrt(index)-index)*lift
    index += _zone_tint(folder, meta, n, pad)
    image = _RAMP[(index.clip(0, 1)*255).astype(np.uint8)]
    # Diffuse hillshade from the upper left. The camera looks down with +Y up.
    dy, dx = np.gradient(z, metres/_SIZE)
    slope = np.hypot(dx, dy)
    light = (.64 + .72*(dx+dy)) / np.sqrt(1 + 2*slope*slope)
    if lift:
        light += (dx+dy)*lift/(.4+6*slope)
    shade = (1 + .96*(light-.64)).clip(.34, 1.48)
    interval = next((i for i in (1, 2, 5, 10, 20, 50) if i >= span/14), 100)
    distance = np.abs(z - interval*np.rint(z/interval))
    width = np.minimum(interval*.22, slope*(metres/_SIZE)*.9)
    line = (1-distance/np.maximum(width, .001)).clip(0, 1) * np.minimum(width*15, 1)
    shade *= 1-.33*line
    image *= shade[..., None]
    output = io.BytesIO()
    Image.fromarray(image.clip(0, 255).astype(np.uint8)).save(output, "PNG", compress_level=2)
    return output.getvalue()


def _key(folder):
    key = hashlib.sha256(_VERSION)
    key.update(os.fsencode(folder.resolve()))
    for name in ("terrain.json", "height.u16", "zone.u32"):
        path = folder / name
        if name == "zone.u32" and not path.exists():
            continue
        stat = path.stat()
        key.update(f"{name}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    return key.hexdigest()


def terrain_png(folder: Path, cache_dir: Path) -> bytes:
    """Create a north-up PNG from scene rasters. Cache only complete previews."""
    folder, cache_dir = Path(folder), Path(cache_dir)
    key = _key(folder)
    dst = cache_dir / (key + ".png")
    if dst.is_file():
        return dst.read_bytes()
    # Bound concurrent map generation memory when the gallery loads many scenes.
    with _RENDER_LOCK:
        if dst.is_file():
            return dst.read_bytes()
        meta = _metadata(folder)
        data = _render(folder, meta)
        if _key(folder) != key:
            raise ValueError("Terrain changed during preview generation")
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = NamedTemporaryFile(dir=cache_dir, delete=False)
        try:
            with tmp:
                tmp.write(data)
            os.replace(tmp.name, dst)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return data
