"""Prepare slot-specific height and UV metadata for GroundBlend.inl."""

from __future__ import annotations

import hashlib
import logging
import math
from pathlib import Path
import shutil
import subprocess

from PIL import Image

from terrain_materials import _cache_version, _textures


def plan_arrays(terrain, report):
    """One UE array per semantic and native resolution. Do not resample slices.

    At 20 layers the base pass of a regular 2D texture graph needs 70 SRVs
    on UE 5.6 SM6. The limit is 64, including engine-owned resources.
    """
    groups = {}
    weights = set()
    for layer in terrain["layers"]:
        weights.add(layer["weight"])
        for field in ("albedo", "nar", "displacement"):
            if field not in layer:
                continue
            path = layer[field]
            with Image.open(path) as im:
                key = field, *im.size
            group = groups.setdefault(key, [])
            if path not in group:
                group.append(path)
    arrays = [dict(field=field, width=w, height=h, files=files)
              for (field, w, h), files in groups.items()]
    terrain["arrays"] = arrays
    report["terrain_arrays"] = dict(
        resources=len(weights) + len(arrays), weights=len(weights),
        slices=sum(len(a["files"]) for a in arrays),
        arrays=[dict(field=a["field"], width=a["width"], height=a["height"], slices=len(a["files"]))
                for a in arrays])


def prepare_blend(layers, cfg, folder, report):
    """Enable the height-aware pass only for a complete set of supported inputs."""
    info = report["terrain_blend"] = {"enabled": False}
    if not layers or str(report.get("build")) != "25480438":
        info["reason"] = "unsupported capture"
        return
    selected = {}
    for layer in layers:
        slot = layer["slot"]
        item = report["terrain_materials"].get(str(slot), {})
        shader = item.get("shading") or {}
        mode = shader.get("uv_mapping_technique")
        strength = shader.get("bomb_sharpen")
        height = shader.get("displacement")
        if not (1 <= slot <= 31 and slot not in selected and item.get("verified")
                and layer.get("tiling_verified") and layer.get("tiling") == .1875
                and layer.get("flip_v") and layer.get("nar_roughness")
                and layer.get("albedo") and layer.get("nar") and height
                and mode in (0, 1) and strength is not None and math.isfinite(strength)):
            info["reason"] = f"unsupported or incomplete terrain layer {slot}"
            return
        selected[slot] = (height, int(mode), strength)

    try:
        game, fd = Path(cfg["game"]).resolve(), Path(cfg["filediver"]).resolve()
        cache = Path(__file__).resolve().parent / ".cache" / "terrain" / _cache_version(game, fd) / "terrain"
        cache.mkdir(parents=True, exist_ok=True)
        refs = {h for h, _, _ in selected.values()}
        images = _textures(refs, game, fd, cache)
        if refs - images.keys():
            info["reason"] = "missing displacement texture"
            info["missing"] = sorted(refs - images.keys())
            return
        paths = {}
        for ref, image in images.items():
            path = Path(folder) / (hashlib.sha256(Path(image).read_bytes()).hexdigest()[:32] + ".png")
            if not path.is_file():
                shutil.copyfile(image, path)
            paths[ref] = str(path)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        info["reason"] = str(exc)
        logging.warning("Skipping terrain height blend: %s", exc)
        return

    for layer in layers:
        height, mode, strength = selected[layer["slot"]]
        layer.update(blend_mode=mode, bomb_sharpen=strength, displacement=paths[height])
    # Source GPU programs take an array of displacement slices. We resolve
    # their source textures from each material, not the live GPU descriptor.
    info.update(enabled=True, prepass="0x972691f0d6cab16b", package="18235e0c9ec0e636.gpu_resources",
                offset=244631232, size=2371856, pixel_program_offsets=[353880, 265280],
                sha256="bcd430467f0ec251badc18a69223f7970dcf67d0460ef9f035eed315888ec759",
                displacement_source="projector material displacement_tex.r",
                live_gpu_array_verified=False, live_variant_verified=False,
                displacement_textures=len(paths), rotated_layers=sorted(
                    slot for slot, (_, mode, _) in selected.items() if mode == 1))
