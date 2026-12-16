"""Resolve planet rock-array overrides using the active terrain projectors."""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from assets import _cache_version
from glb import write_png
from terrain_materials import _pattern, _resource, _run


def binding(layers, catalogue, source=None, game=None, *, scatter_rules=None, build=None, resources=None):
    # A specific projector can be loaded even when none of its terrain
    # slots have a positive weight in this mission.
    terrain = {}
    if source and (source / "terrain.json").is_file():
        terrain = json.loads((source / "terrain.json").read_text(encoding="utf-8-sig"))
    # Independent snapshots carry the actual planet redirects. Several
    # environments share the same projector but use different rock arrays.
    textures = terrain.get("resource_overrides", {}).get("texture", {})
    if resources and resources.origin == "f9_seed" and "resource_overrides" not in terrain:
        # A validated mission link disambiguates shared projectors even if
        # none of the identifying scatter species were captured.
        terrain["biome"] = resources.biome
        if all(k in resources.textures for k in ("0x97d390d15d499b0c", "0xcdf23c25ccab7a90")):
            textures = resources.textures
    if textures:
        pair = (textures.get("0x97d390d15d499b0c"), textures.get("0xcdf23c25ccab7a90"))
        catalogue = {key: row for key, row in catalogue.items()
                     if (row["albedo"], row["normal"]) == pair}
        if not catalogue:
            logging.warning("No supported rock array binding for planet textures %s", pair)
            return None, None
    confirmed = {v["projector"] for v in layers.values() if v.get("verified") and v.get("projector")}
    loaded = set(terrain.get("projectors", []))
    selected = set(terrain.get("projector_overrides", []))
    for group in ("specific", "generic"):
        suffix = "_planet_" + group + "_projector"
        for evidence in (selected, confirmed, loaded):
            names = {name for name in evidence if name.endswith(suffix)}
            if names:
                break
        if not names:
            continue
        options = {name: row for name, row in catalogue.items()
                   if row.get(group, name + suffix) in names}
        if not options:
            return None, None
        # The deciduous projector is shared by three distinct rock arrays.
        # A campaign planetIndex alone does not identify a mission biome.
        pairs = {(row["albedo"], row["normal"]) for row in options.values()}
        if len(names) > 1 or len(pairs) > 1 or textures and len(options) > 1:
            biome = terrain.get("biome")
            if not biome and game and terrain.get("species"):
                from terrain_materials import _biome
                biome = _biome({"build": build}, terrain, game, scatter_rules=scatter_rules)
            if biome in options:
                return biome, options[biome]
            logging.warning("Ambiguous rock texture override for %s (biome=%s, candidates=%s)",
                            sorted(names), biome, sorted(options))
            return None, None
        name = next(iter(names)).removesuffix(suffix)
        key = name if name in options else min(options)
        return key, options[key]
    return None, None


def slices(png, folder, *, allow_short=False):
    # Filediver stacks DDS array layers vertically. They must tile independently.
    with Image.open(png) as im:
        w, h = im.size
        if h % w or h//w not in ((1,2,3) if allow_short else (3,)) or im.mode not in ("RGB","RGBA"):
            raise ValueError(f"Unsupported rock array {png} {im.size}")
        return [write_png(np.asarray(im.crop((0, i*w, w, (i+1)*w))), folder) for i in range(h//w)]


def fetch_arrays(game, fd, cache, keys, folder):
    files = {k: cache / (v+".png") for k, v in keys.items()}
    needed = {keys[k]: f for k, f in files.items() if not f.is_file()}
    if needed:
        with TemporaryDirectory(dir=cache) as tmp:
            out = Path(tmp)
            _run(game, fd, out, "texture", _pattern(needed), "--texture-format", "png")
            for f in out.rglob("*.png"):
                h = _resource(f.relative_to(out).with_suffix("").as_posix())
                if h in needed:
                    f.replace(needed[h])
    return {k: slices(path, folder, allow_short=True) for k,path in files.items()}


def resolve_rocks(root, cfg, folder, report, *, resources=None):
    if not report.get("terrain_materials"):
        return {}
    try:
        catalogue = json.loads((root / "rock_overrides.json").read_text(encoding="utf-8-sig"))["planets"]
        planet, row = binding(report["terrain_materials"], catalogue, folder.parent, cfg["game"],
                              scatter_rules=cfg.get("scatter_rules"), build=report.get("build"), resources=resources)
        if not row:
            return {}
        game, fd = cfg["game"], cfg["filediver"]
        cache = root / ".cache" / "rocks" / _cache_version(game, fd)
        cache.mkdir(exist_ok=True, parents=True)
        keys = {k: row[k] for k in ("albedo", "normal")}
        params = json.loads((root / "rock_params.json").read_text(encoding="utf-8-sig")).get(planet, {})
        data = fetch_arrays(game, fd, cache, keys, folder)
        pairs = {tuple(sorted(keys.items())):data}

        def material_arrays(override):
            textures = override.get("rock_textures",keys)
            identity = tuple(sorted(textures.items()))
            if identity not in pairs:
                try:
                    pairs[identity] = fetch_arrays(game,fd,cache,textures,folder)
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    report.setdefault("rock_array_fallbacks",[]).append(dict(ids=textures,error=str(exc)))
                    pairs[identity] = data
            chosen = pairs[identity]
            if any(len(files)<3 for files in chosen.values()):
                # Only the three-layer variant is reconstructed. Extend shorter
                # arrays with the last available slice and disclose that fallback.
                items = report.setdefault("short_rock_arrays",[])
                if textures not in items:
                    items.append(textures)
                return {k:v+[v[-1]]*(3-len(v)) for k,v in chosen.items()}
            return chosen

        report["rock_binding"] = dict(planet=planet, **keys)
        return dict(ids=keys, params=params, material_arrays=material_arrays)
    except (KeyError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logging.warning("Planet rock array unavailable: %s", exc)
        report["rock_binding_error"] = str(exc)
        return {}
