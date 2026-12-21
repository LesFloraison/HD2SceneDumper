"""Bind per-mission material and texture redirects without modifying shared model GLBs."""
from copy import copy
import hashlib
import json
import logging
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from assets import _cache_version, glb_header
from glb import Model, compact_model, write_png
from terrain_materials import _pattern, _resource, _run, planet_tables


_LOG = logging.getLogger(__name__)
_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, struct.error)


def _id(material):
    name = material.get("extras", {}).get("filediver_material_name")
    return _resource(name) if name else None


def _material_header(path, target):
    if path.is_file():
        try:
            doc = glb_header(path)
            if doc and len(doc.get("materials", [])) == 1 and _id(doc["materials"][0]) == target:
                return doc
        except _READ_ERRORS:
            pass
    return None


def _replacement_models(game, fd, root, targets):
    # The GLB contains Filediver's PBR conversion, shader parameters and
    # sampler indices. A target can use an entirely different shader family.
    ready = {}
    for target in targets:
        path = root / (target + ".material.glb")
        if _material_header(path, target):
            ready[target] = path
    pending = sorted(targets - ready.keys())
    for start in range(0, len(pending), 10):
        batch = pending[start:start+10]
        with TemporaryDirectory(dir=root) as td:
            out = Path(td)
            _run(game, fd, out, "material", _pattern(batch), "--material-format", "glb",
                 "--unit-png-compression", "fast")
            for path in out.rglob("*.material.glb"):
                target = _resource(path.relative_to(out).as_posix().removesuffix(".material.glb"))
                if target not in batch or not _material_header(path, target):
                    continue
                dest = root / (target + ".material.glb")
                try:
                    compact_model(path, dest)
                    if _material_header(dest, target):
                        ready[target] = dest
                except _READ_ERRORS as exc:
                    _LOG.warning("Invalid replacement material %s: %s", target, exc)
    return ready


def _slots(doc, material, textures, rock_arrays=False):
    """Return sampler indices and conversions, ignoring unrelated GLB materials."""
    extra = material.get("extras", {})
    pbr = material.get("pbrMetallicRoughness", {})
    roles = {v: "plain" for v in extra.values() if type(v) is int}
    for name, ref in (("plain", pbr.get("baseColorTexture")), ("plain", material.get("emissiveTexture")),
                      ("plain", material.get("occlusionTexture")), ("normal", material.get("normalTexture")),
                      ("orm", pbr.get("metallicRoughnessTexture"))):
        if ref is not None:
            roles[ref["index"]] = name
    for idx, role in roles.items():
        if not 0 <= idx < len(doc.get("textures", [])):
            continue
        name = doc["images"][doc["textures"][idx]["source"]].get("name")
        key = _resource(name) if name else None
        if key not in textures:
            continue
        # The dedicated rock path splits array layers and handles short
        # variants. Keep the placeholder IDs intact until that step.
        if (rock_arrays and idx in (extra.get("triplanar_detail_albedo"), extra.get("triplanar_detail_data"))
                and key in ("0x97d390d15d499b0c", "0xcdf23c25ccab7a90")):
            continue
        yield idx, key, textures[key], role


def _channels(pixels, role):
    """Reproduce the Filediver v0.7.74 GLB packing for a standalone PNG."""
    if role == "plain":
        return pixels
    if pixels.dtype != np.uint8 or pixels.ndim != 3:
        raise ValueError("Invalid planet texture format")
    if role == "orm" and pixels.shape[2] == 4:
        # SpeedTree tex2 stores the packed SRASM value in alpha.
        return pixels[:, :, [2, 1, 3]]
    if role == "normal" and pixels.shape[2] >= 2:
        out = np.empty((*pixels.shape[:2], 3), np.uint8)
        out[:, :, 0] = pixels[:, :, 0]
        out[:, :, 1] = 255-pixels[:, :, 1]
        x, y = np.moveaxis(pixels[:, :, :2].astype(np.float32)/127.5-1, -1, 0)
        z2 = 1-x*x-y*y
        out[:, :, 2] = np.where(z2 < 0, 0, np.rint(np.sqrt(np.maximum(0, z2))*127.5+127.5))
        return out
    raise ValueError("Unsupported planet texture channels")


def _valid_png(path):
    try:
        with Image.open(path) as image:
            if image.format != "PNG":
                return False
            image.verify()
        return True
    except (OSError, ValueError, SyntaxError):
        return False


def _replacement_images(game, fd, root, requests):
    # Filediver's PNG path preserves the layers of DDS arrays.
    targets = {target for target, _ in requests}
    pending = {key for key in targets if not _valid_png(root / (key + ".png"))}
    if pending:
        with TemporaryDirectory(dir=root) as td:
            out = Path(td)
            _run(game, fd, out, "texture", _pattern(pending), "--texture-format", "png")
            for path in out.rglob("*.png"):
                target = _resource(path.relative_to(out).with_suffix("").as_posix())
                if target in pending and _valid_png(path):
                    path.replace(root / (target + ".png"))
    images = {}
    (root / "images").mkdir(exist_ok=True)
    for target, role in requests:
        path = root / (target + ".png")
        try:
            with Image.open(path) as image:
                pixels = _channels(np.asarray(image), role)
                images[target, role] = Path(write_png(pixels, root / "images"))
        except (OSError, ValueError) as exc:
            _LOG.warning("Missing planet texture %s (%s): %s", target, role, exc)
    return images


class PlanetMaterials:
    def __init__(self, materials, textures, targets, images):
        self.materials = materials
        self.textures = textures
        self.targets = targets
        self.images = images

    def material(self, model, idx, folder, rocks, kind, *, grades=None, weathering=None, foliage_cache=None):
        # Posed F9 units replace vertex accessors only. Redirect samplers on
        # their original GLB so a copied binding never mutates the pose.
        model = getattr(model, "material_source", model)
        original = _id(model.doc["materials"][idx])
        replacement = self.materials.get(original)
        redirects = {}
        if replacement in self.targets:
            model, idx = self.targets[replacement], 0
            redirects["material_override"] = dict(source=original, target=replacement)
        material = model.doc["materials"][idx]
        bound, pairs = {}, {}
        for index, source, target, role in _slots(model.doc, material, self.textures, bool(rocks)):
            if (target, role) in self.images:
                bound[index] = self.images[target, role]
                pairs[source] = target
        if bound:
            # The same model may also be in use by a different planet.
            model = copy(model)
            model._bound_images = bound
            images = list(model.doc["images"])
            for index in bound:
                pos = model.doc["textures"][index]["source"]
                original_image = model.doc["images"][pos]
                images[pos] = dict(original_image, name=pairs[_resource(original_image["name"])])
            model.doc = dict(model.doc, images=images)
            redirects["texture_overrides"] = pairs
        return model.material(idx, folder, rocks, speedtree=kind == "speedtree", redirects=redirects,
                              grades=grades, weathering=weathering, foliage_cache=foliage_cache)


def _redirects(source, cfg, report, resources):
    # F9 terrain has no redirect table. Use the same validated mission link
    # (or common subset of candidate biomes) as terrain and weathering.
    if resources is None:
        terrain = json.loads((source / "terrain.json").read_text(encoding="utf-8-sig"))
        if "resource_overrides" in terrain:
            return "resource_overrides", planet_tables(terrain["resource_overrides"])
        from weathering_resources import WeatheringResources
        resources = WeatheringResources(source, report, cfg)
    return resources.origin, planet_tables(dict(material=resources.materials, texture=resources.textures))


def prepare_planet_materials(source, cfg, cache, resolved, rocks, report, *, resources=None):
    """Load only material and texture targets present in this scene's resource graph."""
    origin, (materials, textures) = _redirects(source, cfg, report, resources)
    if not resolved or not (materials or textures):
        return None
    game, fd = (Path(cfg[key]).resolve() for key in ("game", "filediver"))
    root = Path(cache).resolve() / _cache_version(game, fd) / "planet-v1"
    root.mkdir(parents=True, exist_ok=True)
    selected = {}
    requests = set()

    def scan(doc, material):
        for _, _, target, role in _slots(doc, material, textures, bool(rocks)):
            requests.add((target, role))

    for path in resolved.values():
        try:
            doc = glb_header(path)
            for material in (doc or {}).get("materials", []):
                key = _id(material)
                if key in materials:
                    selected[key] = materials[key]
                else:
                    scan(doc, material)
        except _READ_ERRORS as exc:
            _LOG.warning("Cannot inspect material references in %s: %s", path.name, exc)
    targets = {}
    try:
        paths = _replacement_models(game, fd, root, set(selected.values()))
        for key, path in paths.items():
            model = Model(path)
            scan(model.doc, model.doc["materials"][0])
            targets[key] = model
        images = _replacement_images(game, fd, root, requests)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        _LOG.warning("Loading planet GLB resources failed: %s", exc)
        images = {}
    missing = sorted(set(selected.values()) - targets.keys())
    absent = sorted(requests - images.keys())
    if missing or absent:
        _LOG.warning("Retaining source bindings for missing materials %s or textures %s", missing, absent)
    signature = hashlib.sha256(json.dumps([materials, textures], sort_keys=True).encode()).hexdigest()
    report["glb_overrides"] = dict(origin=origin, signature=signature, materials=sorted(targets),
                                   textures=sorted(images), missing_materials=missing, missing_textures=absent)
    return PlanetMaterials(materials, textures, targets, images)
