"""Resolve HellForge resource IDs to local Filediver GLBs for scene conversion."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
import os
import json
import logging
from pathlib import Path
import re
import struct
import subprocess
import tempfile

from glb import SHARED_IMAGE, compact_model


_LOG = logging.getLogger(__name__)
_BATCH_SIZE = 10
_RESOURCE = re.compile(r"(0x[0-9a-f]{16})\.(unit|speedtree)")


def _cache_version(game: Path, filediver: Path) -> str:
    """Separate editions, patches and Filediver revisions without hashing 30 GB."""
    version = hashlib.sha256(b"scene-glb-v1")
    for path in [filediver, *sorted((game / "data").iterdir())]:
        if path.is_file() and not path.name.startswith("settings.ini"):
            st = path.stat()
            version.update(f"{path}:{st.st_size}:{st.st_mtime_ns}\n".encode())
    return version.hexdigest()[:16]


def glb_header(path: Path) -> dict | None:
    """Read just the JSON chunk and validate the binary and shared texture references."""
    with path.open("rb") as f:
        magic, ver, size, length, tag = struct.unpack("<4sIII4s", f.read(20))
        if (magic != b"glTF" or ver != 2 or tag != b"JSON" or
                size != path.stat().st_size or not 0 < length <= min(size - 28, 64 << 20)):
            return None
        doc = json.loads(f.read(length))
        bin_size, chunk = struct.unpack("<I4s", f.read(8))
        if chunk != b"BIN\0" or bin_size + length + 28 != size:
            return None
    for image in doc.get("images", []):
        if "uri" in image and (not SHARED_IMAGE.fullmatch(image["uri"])
                               or not (path.parent / image["uri"]).is_file()):
            return None
    return doc


def _identity(path: Path) -> tuple[str, str] | None:
    """Read Filediver's resource tag. Paths and basenames are not unique IDs."""
    doc = glb_header(path)
    if not doc or not any("POSITION" in p.get("attributes", {})
                          for m in doc.get("meshes", []) for p in m.get("primitives", [])):
        return None
    # Only the root identifies the requested unit. Children may have their own IDs.
    scene = doc["scenes"][doc.get("scene", 0)]
    for node in scene["nodes"]:
        name = doc["nodes"][node].get("extras", {}).get("hash", "")
        match = _RESOURCE.fullmatch(name.lower())
        if match:
            return match[2], match[1]
    return None


def _read_identity(path: Path) -> tuple[str, str] | None:
    try:
        return _identity(path)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, struct.error) as exc:
        _LOG.warning("Cannot read GLB %s: %s", path, exc)
        return None


def _extract(filediver: Path, game: Path, kind: str, batch: list[str], out: Path,
             *, include_lods: bool = False) -> bool:
    # -T unit,speedtree incorrectly returns zero matches in Filediver v0.7.74.
    # Hex-ID filters match both named and unnamed resources.
    pattern = batch[0] if len(batch) == 1 else "{" + ",".join(batch) + "}"
    options = (["--model-no-bones"] if kind == "unit" else ["--speed-tree-format", "model"])
    if include_lods:
        options.append("--model-include-lods")
    cmd = [str(filediver), "-g", str(game), "-o", str(out), "-T", kind,
           "--model-format", "glb", "--unit-png-compression", "fast", *options, "-i", pattern]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", timeout=1200,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        _LOG.warning("Filediver failed for %s: %s", kind, exc)
        return False
    errors = [line for line in result.stdout.splitlines()
              if "[ERROR]" in line or "[FATAL]" in line]
    if result.returncode or errors:
        _LOG.warning("Filediver %s exit %d: %s", kind, result.returncode,
                     "\n".join(errors[-5:]) or result.stdout[-1000:])
    return True


def _resolve_batch(filediver, game, root, kind, batch, *, include_lods=False):
    # A failed batch can still contain usable models. Conversely, some units
    # yield a valid root and all textures but zero meshes in Filediver's normal
    # LOD selection. Only retry the unresolved IDs, with all LOD nodes enabled.
    found = {}
    with tempfile.TemporaryDirectory(dir=root) as name:
        out = Path(name)
        finished = _extract(filediver, game, kind, batch, out, include_lods=include_lods)
        for glb in out.rglob("*.glb"):
            key = _read_identity(glb)
            if not key or key[0] != kind or key[1] not in batch:
                _LOG.debug("Ignoring empty, malformed or unexpected GLB %s", glb)
                continue
            path = root / f"{key[1]}.{kind}.glb"
            try:
                compact_model(glb, path)
            except (ValueError, KeyError, IndexError, TypeError, struct.error) as exc:
                # Unknown GLB variants stay untouched for the converter.
                _LOG.warning("Using original GLB for %s: %s", key[1], exc)
                glb.replace(path)
            found[key] = path
    if finished and kind == "unit" and not include_lods:
        missing = [h for h in batch if (kind, h) not in found]
        if missing:
            _LOG.info("Retrying %d unresolved units with all LODs", len(missing))
            found.update(_resolve_batch(filediver, game, root, kind, missing, include_lods=True))
    return found


def resolve_assets(units: set[str], trees: set[str], game: Path, filediver: Path,
                   cache: Path) -> dict[tuple[str, str], Path]:
    """Return available (kind, '0x%016x') GLBs. Warn and omit unresolved IDs."""
    resolved = {}
    if not units and not trees:
        return resolved
    game, filediver = Path(game).resolve(), Path(filediver).resolve()
    if not filediver.is_file() or not (game / "data").is_dir():
        _LOG.warning("Need Filediver %s and game data %s", filediver, game / "data")
        return resolved
    root = Path(cache).resolve() / _cache_version(game, filediver)
    root.mkdir(parents=True, exist_ok=True)
    for kind, ids in (("speedtree", trees), ("unit", units)):
        valid = set()
        for value in ids:
            if isinstance(value, str) and re.fullmatch(r"(?:0[xX])?[0-9A-Fa-f]{1,16}", value):
                valid.add(f"0x{int(value, 16):016x}")
            else:
                _LOG.warning("Invalid %s resource ID %r", kind, value)
        pending = []
        for resource in sorted(valid):
            path = root / f"{resource}.{kind}.glb"
            if path.is_file() and _read_identity(path) == (kind, resource):
                resolved[kind, resource] = path
            else:
                pending.append(resource)

        def batch_job(start):
            batch = pending[start:start + _BATCH_SIZE]
            _LOG.info("Resolving %s %d-%d of %d", kind, start + 1,
                      start + len(batch), len(pending))
            found = _resolve_batch(filediver, game, root, kind, batch)
            missing = [h for h in batch if (kind, h) not in found]
            if missing:
                _LOG.warning("No usable %s GLB for %s", kind, ", ".join(missing))
            return found
        if pending:
            workers = max(1, min(4, int(os.getenv("HD2_WORKERS", "2"))))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for found in pool.map(batch_job, range(0, len(pending), _BATCH_SIZE)):
                    resolved.update(found)
    return resolved
