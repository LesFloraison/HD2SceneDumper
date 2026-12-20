"""Camera-relative draw ranges for build 25480438 ground scatter.

The exported SpeedTree GLB contains just a near mesh. Approximate the end
of 3D rendering with the last transition of its four-distance LOD profile.
Keep all transforms so another camera can reveal the same nearby instances.
The far-scatter terrain bake and the native density curve are not reproduced.
"""

import logging
import math
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory

from terrain_materials import _pattern, _resource, _run


_HEADER_SIZE = 0x78
_ASSET = re.compile(r"SM_speedtree_([0-9a-f]{16})")


def _profile(header):
    """Return the original five distances in metres, or None for static trees."""
    if len(header) < _HEADER_SIZE:
        raise ValueError("Truncated SpeedTree header")
    flags, near, low, start, end, outer, cell, scatter, materials, offset = struct.unpack_from(
        "<I6f4xIII", header)
    if cell == -1 and scatter == 0:
        return None
    # This build has 264 procedural species. All use the 16 m scatter grid,
    # the grass flag at +0x20 and a fifth distance twice +0x10. Keep that
    # outer range for inspection, distinct from the mesh's LOD transition.
    if (flags not in (1, 3) or cell != 16 or scatter != 1 or not materials or offset != _HEADER_SIZE
            or not math.isfinite(outer) or not 0 <= near <= low <= start < end or outer != 2*end):
        raise ValueError("Unexpected SpeedTree scatter layout or LOD distances")
    return [near, low, start, end, outer]


def _headers(resources, cfg):
    """Read only the small headers. The GLB cache lacks LOD distances."""
    keys = sorted(resources)
    for first in range(0, len(keys), 256):
        batch = set(keys[first:first+256])
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            _run(cfg["game"], cfg["filediver"], folder, "speedtree", _pattern(batch),
                 "--speed-tree-format", "raw", "--raw-format", "main")
            for path in folder.rglob("*.speedtree.main"):
                name = path.relative_to(folder).as_posix().removesuffix(".speedtree.main")
                resource = _resource(name)
                if resource in batch:
                    with path.open("rb") as stream:
                        yield resource, stream.read(_HEADER_SIZE)


def bind_scatter_visibility(job, cfg, report):
    """Bind optional UE instance cull ranges, leaving static trees and units alone."""
    assets = {}
    for item in job.get("assets", []):
        if match := _ASSET.fullmatch(item.get("key", "")):
            assets.setdefault("0x" + match[1], []).append(item)
    if not assets:
        return
    # Snapshots contain the density tier, but not the camera distance multiplier.
    # Default to the game setting's fallback (exe+0x212f85) for both input paths.
    multiplier = 1.
    profiles, invalid = {}, {}
    stats = report["scatter_visibility"] = dict(source="speedtree_lod_profile", approximate=True,
        distance_multiplier=multiplier, multiplier_source="engine_default", far_scatter_baked=False,
        profiles=profiles, invalid=invalid)
    seen = set()
    static = 0
    try:
        for resource, header in _headers(assets, cfg):
            seen.add(resource)
            try:
                distances = _profile(header)
                if distances is None:
                    static += 1
                    continue
                start, end = (d * 100 * multiplier for d in distances[2:4])
                if not 0 < start < end < 2**31 or not 0 < round(start) < round(end):
                    raise ValueError("Invalid UE scatter range")
            except ValueError as exc:
                invalid[resource] = str(exc)
                continue
            cull = dict(start_cm=round(start), end_cm=round(end))
            profiles[resource] = dict(distances_m=distances, **cull)
            for item in assets[resource]:
                item["scatter_cull"] = cull
    except (KeyError, OSError, subprocess.SubprocessError) as exc:
        logging.warning("SpeedTree visibility unavailable: %s", exc)
        stats["error"] = str(exc)
    stats.update(bound_resources=len(profiles), static_resources=static, missing=sorted(assets.keys()-seen))
