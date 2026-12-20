"""Resolve build 25480438 weathering inputs without altering shared GLBs.

The material redirect selects a new parent, constants and texture references.
Only then can the per-texture planet redirects be applied. In particular a
direct moss sampler can coexist with a planet-wide sand or swamp default.
"""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import re

from terrain_materials import planet_tables


ROOT = Path(__file__).resolve().parent
BUILD = "25480438"
_BAD_DATA = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)


@lru_cache(maxsize=1)
def _data():
    data = json.loads((ROOT / "weathering_resources.json").read_bytes())
    if data["build"] != BUILD:
        raise ValueError("Incompatible weathering table")
    data["parent_for"] = {material: parent for parent, keys in data["parents"].items()
                          for material in keys}
    rocks = json.loads((ROOT / "rock_params.json").read_bytes())
    for record in data["replacements"].values():
        if "rock" in record:
            name, source = record["rock"]
            record["params"] = rocks[name][source]
    return data


def _chain(data, chain, city):
    """Replay the material/texture subset of GenerationConfig.resource_overrides."""
    result = {}
    previous = defaultdict(list)
    for name, flag in chain:
        if flag and not (city and flag == 3):
            continue
        for kind, redirects in data["groups"][name].items():
            for source, target in redirects.items():
                prior = previous[kind, source]
                for old in prior:
                    result[kind, old] = target
                result[kind, source] = target
                prior.append(target)
    return result


def _capture_fields(source, cfg, root):
    """Use the same checked F3FB cache and log linkage as the Studio library.

    This lookup is read-only. An F9 export can run before Studio has indexed
    the capture, or on a machine with no independent-generation installation.
    """
    from generation_seed import _capture_link, extract_seed
    from scene_library import _check_report, _digest

    try:
        link = _capture_link(source)
    except _BAD_DATA:
        return None
    path = root / "build" / "scene-studio" / "sources" / (source.name + ".json")
    try:
        doc = json.loads(path.read_bytes())
        if (doc.pop("cache_sha256") == _digest(doc)
                and doc.pop("capture_id") == source.name):
            _check_report(doc, link)
            return doc["fields"]
    except _BAD_DATA:
        pass
    if cfg and cfg.get("game"):
        try:
            return extract_seed(source, (root / cfg["game"]).resolve().parent)["fields"]
        except _BAD_DATA:
            pass
    return None


def _capture_tables(data, terrain, fields, rock_hint, *, cfg=None, confirmed=()):
    # A recovered launch identifies the specific planet variation. Projectors
    # alone cannot separate deciduous/deciduous_crimson and several others.
    overrides = set(terrain.get("projector_overrides") or ())
    loaded = set(terrain.get("projectors") or ())

    def selected(group):
        for rows in (overrides, confirmed, loaded):
            matches = {v for v in rows if isinstance(v, str) and v.endswith(group)}
            if matches:
                return matches
        return set()

    city = "super_earth_city_scenario_projector" in selected("_scenario_projector")
    if fields:
        planet = data["planets"].get(str(fields["planet_settings"]))
        if planet and planet[1] == fields["planet_name_id"]:
            return _chain(data, planet[2], city), "f9_seed", planet[0]

    # A rock array can be shared by biomes with different terrain and mesh
    # redirects. Its representative name cannot disambiguate a projector.
    biome = terrain.get("biome")
    for group in ("specific", "generic"):
        projectors = selected("_planet_" + group + "_projector")
        if not projectors:
            continue
        planets = json.loads((ROOT / "rock_overrides.json").read_bytes())["planets"]
        candidates = {key for key, row in planets.items() if row[group] in projectors}
        if len(candidates) > 1:
            if not biome and cfg and cfg.get("game") and terrain.get("species"):
                from terrain_materials import _biome
                try:
                    biome = _biome({"build": BUILD}, terrain, Path(cfg["game"]),
                                   scatter_rules=cfg.get("scatter_rules"))
                except _BAD_DATA:
                    pass
            if biome in candidates:
                candidates = {biome}
        break
    else:
        # Older snapshots may only have a separately established rock binding.
        candidates = {biome or rock_hint} if biome or rock_hint else set()

    # Without an exact seed, use only bindings shared by *every* matching
    # planet. Never pick an arbitrary replacement from a shared projector.
    chains = {tuple(map(tuple, chain)) for name, _, chain in data["planets"].values()
              if name in candidates}
    if not chains:
        return {}, "unresolved", None
    common = set.intersection(*[set(_chain(data, chain, city).items()) for chain in chains])
    if len(candidates) > 1:
        return dict(sorted(common)), "f9_common", None
    return dict(sorted(common)), "f9_biome", next(iter(candidates))


class WeatheringResources:
    """Material metadata for one export. No texture extraction or GPU work."""

    def __init__(self, source, report, cfg=None, *, root=None):
        self.materials = {}
        self.textures = {}
        self.biome = None
        self.origin = "unresolved"
        self._data = None
        source = Path(source)
        if str(report.get("build", BUILD)) != BUILD:
            self.origin = "unsupported_build"
            return
        # Independent GLB redirects remain usable even if the optional
        # weathering catalogue is missing or incompatible.
        try:
            self._data = _data()
        except _BAD_DATA as exc:
            report["weathering_redirect_error"] = str(exc)
            self.origin = "catalogue_unavailable"
        try:
            path = source / "terrain.json"
            terrain = json.loads(path.read_bytes()) if path.is_file() else {}
            self.biome = terrain.get("biome") or (report.get("rock_binding") or {}).get("planet")
            if "resource_overrides" in terrain:
                # Independent generation already resolved the selected mission
                # mode and any secondary redirects. An empty table is valid.
                self.materials, self.textures = planet_tables(terrain["resource_overrides"])
                self.origin = "resource_overrides"
            elif self._data:
                fields = _capture_fields(source, cfg, Path(root) if root else ROOT)
                confirmed = {v.get("projector") for v in report.get("terrain_materials", {}).values()
                             if v.get("verified")}
                entries, self.origin, self.biome = _capture_tables(
                    self._data, terrain, fields, self.biome, cfg=cfg, confirmed=confirmed)
                for (kind, key), value in entries.items():
                    (self.materials if kind == "material" else self.textures)[key] = value
        except _BAD_DATA as exc:
            report["weathering_redirect_error"] = str(exc)
        report["weathering_redirects"] = dict(origin=self.origin, biome=self.biome,
                                               materials=len(self.materials), textures=len(self.textures))

    def resolve(self, source_id, extras, samplers):
        """Return the effective weathering constants and final sampler IDs.

        The caller passes the original GLB, even if the PBR path has selected
        another one. A replacement must not inherit an unrelated source slot.
        """
        material = self.materials.get(source_id, source_id)
        parent = self._data["parent_for"].get(material) if self._data else None
        family = self._data["families"].get(parent) if self._data else None
        origin = "glb"
        if material != source_id:
            record = self._data["replacements"].get(material) if self._data else None
            if record is None:
                # Unknown redirected materials cannot use source constants.
                extras, samplers, family, origin = {}, {}, None, "unknown_material"
            else:
                extras, samplers = record["params"], record["samplers"]
                origin = "material"
        params = {key: list(v) for key, v in extras.items() if isinstance(v, list)}
        bound = {key: self.textures.get(value, value) for key, value in samplers.items()
                 if isinstance(value, str) and re.fullmatch("0x[0-9a-f]{16}", value)}
        return dict(source=source_id, material=material, parent=parent, family=family,
                    params=params, samplers=bound, origin=origin)
