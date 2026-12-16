"""Per-export Weathering bindings. Nothing here mutates a shared GLB or its images."""
from collections import Counter
import logging

from asset_grading import bind_grade
from assets import glb_header
from environment_settings import _number, _vector
from terrain_materials import _resource
from weathering_environment import texture_files

_PAIR = ("weathering_albedo", "weathering_nar")
_SPECIAL = ("weathering_dirt", "weathering_special")
_PLACEHOLDERS = {"0xfa037bd69a75b2cb", "0xe5bc35dee3c29f6f", "0xf37a4e756300ab32",
                 "0xbf281073a422022c", "0xf4ef9bef746c4944"}


def _scalar(params, key):
    value = params.get(key)
    if _vector(value, 1) and -4096 <= value[0] <= 4096:
        return value[0]
    return None


def _local(params, fields):
    result = {}
    for field in fields:
        value = _scalar(params, field)
        if value is None or not 0 <= value <= 64:
            return {}
        result[field.removeprefix("weathering_")] = value
    return result


def _grade(layer, grades, group):
    if _number(group) and group == int(group) and 0 <= group <= 25:
        layer["grading_group_id"] = int(group)
        bind_grade(layer, grades, {"grading_group_id": [group]})
        if group and not layer.get("color_grade"):
            layer["grade_unavailable"] = True


def bind_bark(rec, params, textures, grades):
    """PS 6a87761102399672 uses branch UVs and the trunk height fade."""
    if _scalar(params, "weathering_amount") == 0:
        return "zero_amount"
    layer = _local(params, ("weathering_amount", "weathering_wrap", "weathering_curve",
                            "weathering_thickness", "weathering_normal_intensity",
                            "weathering_tiling", "weathering_up_fade_influence", "up_fade_curve"))
    distance = _scalar(params, "up_fade_distance")
    if not layer.get("tiling") or distance is None or distance < 0:
        return "invalid_parameters"
    if not all(k in textures for k in _PAIR):
        return "missing_textures"
    layer.update(kind="bark", up_fade_distance=distance, albedo=textures[_PAIR[0]], nar=textures[_PAIR[1]])
    _grade(layer, grades, _scalar(params, "grading_group_id_weathering"))
    rec["weathering"] = layer
    return "bound"


def bind_surface(rec, params, weather, grades):
    """The global dirt mask and the upper surface cover have independent enable conditions."""
    variant = _scalar(params, "weathering_variant")
    if variant not in (0, 1, 2, 3):
        return "unsupported_variant"
    layer = dict(kind="global")
    if "material_wetness" in weather and weather["material_wetness"] > 0:
        layer["wetness"] = weather["material_wetness"]
    tile = weather.get("weathering_tile", 0)
    if not tile:
        if "wetness" in layer:
            rec["weathering"] = layer
            return "wet_only"
        return "no_environment"
    local = _local(params, ("dirt_global_amount", "dirt_ao_coverage", "dirt_detail_masking"))
    lo, hi = (_scalar(params, "dirt_gradient_" + k) for k in ("min", "max"))
    names = ("dirt_power", "dirt_amount", "dirt_color", "dirt_detailing", "dirt_roughness", "dirt_globalroughness")
    if (local and lo is not None and hi is not None and weather.get("weathering_data_mask")
            and all(k in weather for k in names) and weather["dirt_amount"] > 0):
        layer["dirt"] = dict(**local, low=lo, high=hi, mask=weather["weathering_data_mask"],
                             tile=tile, **{k: weather[k] for k in names})
    local = _local(params, ("weathering_coverage", "weathering_masking", "weathering_dynamic_tiling"))
    if (variant == 1 and local.get("coverage") and local["masking"] and local["dynamic_tiling"]
            and weather.get("covering_albedo") and weather.get("covering_normal")
            and weather.get("coverage_amount") and weather.get("coverage_power")
            and "coverage_thickness" in weather):
        layer["cover"] = dict(**local, tile=tile, amount=weather["coverage_amount"],
                              power=weather["coverage_power"], thickness=weather["coverage_thickness"],
                              albedo=weather["covering_albedo"], nar=weather["covering_normal"])
        _grade(layer["cover"], grades, weather.get("weathering_grading_index"))
    if len(layer) > 1:
        rec["weathering"] = layer
        return "bound" if "cover" in layer else "dirt_only" if "dirt" in layer else "wet_only"
    return "no_environment_maps" if not weather.get("weathering_data_mask") else "disabled"


def _source(extra):
    name = extra.get("filediver_material_name")
    return _resource(name) if name else None


def _samplers(doc, extra):
    for key in (*_PAIR, *_SPECIAL):
        index = extra.get(key)
        if type(index) is int and 0 <= index < len(doc.get("textures", [])):
            name = doc["images"][doc["textures"][index]["source"]].get("name")
            if name:
                yield key, _resource(name)


class Weathering:
    def __init__(self, resources, files, cfg, cache, report, weather, snow, zone):
        self.weather, self.snow, self.zone = weather, snow, zone
        self.entries = {}
        requested = set()
        for path in set(files):
            try:
                doc = glb_header(path) or {}
                for m in doc.get("materials", []):
                    extra = m.get("extras", {})
                    key = _source(extra)
                    if not key or key in self.entries:
                        continue
                    info = resources.resolve(key, extra, dict(_samplers(doc, extra)))
                    if not info["family"] and not any(k.startswith("weathering_") for k in extra):
                        continue
                    self.entries[key] = info
                    family, params = info["family"], info["params"]
                    if family == "rock" and params.get("weathering_variant") == [1]:
                        continue
                    if family == "vegetation" and params.get("weathering_amount") == [0]:
                        continue
                    names = _PAIR if family in ("rock", "vegetation") else _SPECIAL if family == "special" else ()
                    requested.update(info["samplers"][name] for name in names if name in info["samplers"])
            except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
                logging.warning("Weathering metadata unavailable for %s: %s", path.name, exc)
                report.setdefault("weathering_errors", {})[path.name] = str(exc)
        self.files = texture_files(requested - _PLACEHOLDERS, cfg, cache, report)

    def bind(self, rec, extra, grades):
        # Independent generation may already be using the replacement GLB.
        info = self.entries.get(rec.get("material_override", {}).get("source") or _source(extra))
        if not info:
            return
        params, family = info["params"], info["family"]
        hashes = {k: v for k, v in info["samplers"].items() if k in (*_PAIR, *_SPECIAL)}
        textures = {k: self.files[v] for k, v in hashes.items() if v in self.files}
        status = "unsupported_shader" if family else "no_verified_program"
        if info["origin"] == "unknown_material":
            status = "unknown_material"
        local = _scalar(params, "weathering_coverage")
        variant = _scalar(params, "weathering_variant")
        if family == "rock" and "rock" in rec and "vista" not in rec["rock"]:
            from rock_weathering import bind_rock
            data = rec["rock"]
            bind_grade(data, grades, params, "grading_secondary_group_id")
            if variant == 1:
                from arctic_weather import bind_cover
                bind_cover(data, params, self.snow)
                status = ("snow" if "cover" in data else "inactive_snow"
                          if local == 0 and not self.snow else "missing_snow")
            else:
                status = bind_rock(data, params, textures, grades, self.zone)
                if status == "missing_textures" and set(hashes.values()) & _PLACEHOLDERS:
                    status = "placeholder_dirt_only" if "dirt" in data else "placeholder"
        elif family == "vegetation":
            status = bind_bark(rec, params, textures, grades)
        elif family == "global":
            status = bind_surface(rec, params, self.weather, grades)
        elif family == "special":
            from special_weathering import bind_special
            status = bind_special(rec, params, textures)
        layer = rec.get("weathering", {})
        coat = rec.get("rock", {}).get("cover", layer.get("cover", layer))
        group = coat.get("grading_group_id")
        rec["weathering_info"] = dict(source=info["source"], material=info["material"], parent=info["parent"],
                                      family=family or "unknown", origin=info["origin"], status=status,
                                      variant=variant, textures=hashes, grading_group=group,
                                      grade_unavailable=bool(group and not coat.get("color_grade")), coverage=local,
                                      amount=_scalar(params, "weathering_amount"))


def summarize(visible, report):
    rows = [m["weathering_info"] for m in visible if "weathering_info" in m]
    families = {}
    for family in sorted({x["family"] for x in rows}):
        group = [x for x in rows if x["family"] == family]
        families[family] = dict(slots=len(group), status=dict(Counter(x["status"] for x in group)),
                                positive_local=sum((x["amount"] or x["coverage"] or 0) > 0 for x in group))
    missing = {x["grading_group"] for x in rows if x["grade_unavailable"]}
    for layer in report.get("terrain_weathering", {}).get("layers", {}).values():
        if layer.get("grading_group") and not layer.get("grading_applied"):
            missing.add(layer["grading_group"])
    report["weathering"] = dict(families=families, runtime_instance_state="unavailable",
                                unavailable_grading_groups=sorted(missing), measured_screen_coverage=False)
    report["weathered_slots"] = sum(bool(m.get("weathering") or m.get("rock", {}).get("cover")
                                           or m.get("rock", {}).get("dirt") or m.get("platform", {}).get("cover")
                                           or (m.get("special_weathering") and m["weathering_info"]["status"] == "bound"))
                                     for m in visible)
