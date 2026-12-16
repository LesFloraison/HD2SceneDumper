"""Rebuild the portable build 25480438 weathering catalogue.

Run python -B tools/generate_weathering_tables.py [--check]. Only the generator
needs the unpacked planet tables, local game and Filediver. It reads material
headers, never meshes or texture pixels. No player or capture data is used.
"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from generation_config import GenerationConfig
from generation_projectors import _UNITS
from stingray_hash import id_string64
from terrain_materials import _pattern, _resource
from weathering_resources import _chain


# Families are identified by the compiled pixel programs of the base material.
# In particular the presence of a weathering_amount property on a leaf atlas
# alone does not imply that its pixel program samples a covering texture.
FAMILIES = {
    "rock": """54ce16582dcaed5c 5a5677966cb2bc29 850e0c313a8ce00b ce26b2eb7900a51a""",
    "vegetation": "6a87761102399672",
    "special": """2659a0b89d51d5a8 6b9f33361b025760 9e0a4db5c90ed6d3 ad3e96efd0f7deca
                  dafef1303e987a57 f5ebd93181fdf00c""",
    "global": """092a94336863665d 1ef43b2054533abd 20ae4503d874818e 24747077568a024f
                 29238a857efb2bd3 3f8549c59ce6d71d 481610020466e346 4f173b931f6f0e48
                 55f47c155e2a16fe 5eae91199cd3501c 7c2b0d6c28aa101e 7e66f70807767ebf
                 87c0fa70076258a0 89b6e55efe66de40 9112a03c2a5b7ed6 98f5b0b542f2f356
                 9c044423fac962da 9fc2c6b713891a3b b3567213c20d45f7 b384b76a677301b7
                 b517ae22eafc19a5 c6042e3403385d40 cd5f8024d57b6dac d1085d47eb26f903
                 d3701fc725106c09 d51d2a873865d4e5 d84d04634a1e2f60 e6c456c92bb7380a
                 f2681c300e163313 f3c4524650eca6f5 fb0fbac67bc4afa3""",
}
PARENTS = {"0x" + h: family for family, ids in FAMILIES.items() for h in ids.split()}


def _keys(names):
    return {id_string64(key) >> 32: key for key in names.split()}


SAMPLERS = _keys("""
    weathering_albedo weathering_nar weathering_dirt weathering_special weathering_data_mask
    covering_albedo covering_normal triplanar_detail_albedo triplanar_detail_data
    snow_mask_texture snow_pnrb_array snow_glints_tiler base_normal_ao_dirt detail_mask_
    snow_mask_tex albedo_blend_tex nar_tex displacement_tex
""")
PARAMS = _keys("""
    snow_amount snow_mask snow_index snow_index0 snow_normal_displacement snow_up_displacement
    snow_ss_thickness snow_mask_hardness snow_from_top snow_from_bottom snow_per_zone_disabling
    snow_tile snow_tile_01 snow_tiling snow_normal_intensity snow_mask_tile snow_normal_mask
    weathering_variant weathering_coverage weathering_coverage_multiplier weathering_tiling
    weathering_normal_mult weathering_amount weathering_on_dirt_amount weathering_masking
    weathering_up_fade_influence weathering_wrap weathering_curve weathering_height
    weathering_height_curve weathering_ao_amount weathering_ao_cutoff weathering_dynamic_tiling
    weathering_thickness weathering_normal_intensity weathering_special_case weathering_tile_factor
    weathering_dirt_weights_negative weathering_dirt_weights_positive weathering_special_weights_negative
    weathering_special_weights_positive grading_group_id grading_secondary_group_id
    grading_group_id_weathering grading_group_id_secondary_color grading_group_id_masked_details
    dirt_global_amount wetness dirt_ao_coverage dirt_detail_masking dirt_gradient_min
    dirt_gradient_max trample_puddle_weight wetness_puddles zone_wetness use_trample
    dirt_color dirt_ao dirt_ao_sharpness dirt_detail_ao dirt_detail_mask dirt_detail_sharpness
    dirt_intensity dirt_metallic dirt_roughness dirt_roughness_blend dirt_sharpness dirt_tint
    gradient_dirt_maxheight gradient_dirt_minheight top_dirt_value bottom_dirt_value
    top_color_tint bottom_color_tint terrain_blend_curve terrain_blend_height
    albedo_intensity base_ao_intensity base_normal_intensity tiler_ao_intensity
    triplanar_detail_tiler triplanar_mask_sharpen triplanar_normal_intensity
    triplanar_vertex_normal_lerp up_fade_curve up_fade_distance
""")


def _hex(value):
    return f"0x{value:016x}"


def read_material(data):
    """Read ThinHash texture usages and raw SettingDefinition float vectors."""
    parent = _hex(struct.unpack_from("<Q", data, 24)[0])
    count = struct.unpack_from("<I", data, 64)[0]
    size = struct.unpack_from("<I", data, 104)[0]
    start = 136 + 12*count
    values = start + 20*size
    if values > len(data):
        raise ValueError("Truncated weathering material")
    keys = struct.unpack_from(f"<{count}I", data, 136)
    ids = struct.unpack_from(f"<{count}Q", data, 136 + 4*count)
    samplers = {SAMPLERS[k]: _hex(v) for k, v in zip(keys, ids) if v and k in SAMPLERS}
    params = {}
    for kind, _, key, offset, _ in struct.iter_unpack("<5I", data[start:values]):
        if kind > 3 or key not in PARAMS:
            continue
        raw = struct.unpack_from(f"<{kind+1}f", data, values + offset)
        if not all(map(math.isfinite, raw)):
            raise ValueError("Non-finite weathering setting")
        params[PARAMS[key]] = [int(x) if x.is_integer() and abs(x) < 2**31
                               else float(str(np.float32(x))) for x in raw]
    return dict(parent=parent, params=params, samplers=samplers)


def redirects(config):
    biome_names = json.loads((ROOT / "rock_overrides.json").read_bytes())["planets"]
    biomes = {id_string64(name) >> 32: name for name in biome_names}
    kinds = {id_string64(k): k for k in ("texture", "material")}
    groups = {}
    for group in config._override_groups.values():
        rows = {"texture": {}, "material": {}}
        for ref in group.array(24, 24):
            kind = kinds.get(ref.u64(0))
            if kind:
                rows[kind][_hex(ref.u64(8))] = _hex(ref.u64(16))
        if any(rows.values()):
            groups[group.text(0)] = rows
    planets = {}
    for key, record in config.planets.items():
        biome = biomes[record.u32(0x2e8)]
        if _UNITS[record.u64(0x28)] == "sandy_mineral_planet_specific_projector":
            biome = "sandy_mineral"
        chain = []
        for ref in record.array(0x350, 8):
            if ref.u8(4) not in (0, 3):
                raise ValueError("Unknown mission-specific override filter")
            group = config._override_groups.get(ref.u32(0))
            if group is None:
                if ref.u8(4) != 3 or biome != "rift_active":
                    raise ValueError(f"Unknown planet override group for {biome}")
                continue
            if group.text(0) in groups:
                chain.append([group.text(0), ref.u8(4)])
        planets[str(key)] = [biome, record.u32(8), chain]
    return groups, planets


def _replacements(raw, groups, planets):
    # Keep the existing material constants as a single source of truth.
    # Verify each raw target before referencing it by (biome, source ID).
    table = json.loads((ROOT / "rock_params.json").read_bytes())
    records = {}
    for name, _, chain in sorted(planets.values()):
        entries = _chain({"groups": groups}, chain, False)
        for source, params in table[name].items():
            key = entries["material", source]
            if any(params.get(k) != v for k, v in raw[key]["params"].items()):
                raise ValueError(f"Inconsistent rock settings for {name} {source}")
            records.setdefault(key, dict(rock=[name, source], samplers=raw[key]["samplers"]))
    for group in groups.values():
        for key in group["material"].values():
            records.setdefault(key, dict(params=raw[key]["params"], samplers=raw[key]["samplers"]))
    return records


def _extract(game, fd, ids):
    raw = {}
    # Keep the serialized command below the Win32 command line length limit.
    ids = sorted(ids)
    for i in range(0, len(ids), 900):
        batch = set(ids[i:i+900])
        with TemporaryDirectory(prefix="weathering-") as directory:
            out = Path(directory)
            cmd = [fd, "-g", game, "-T", "material", "-o", out, "-i", _pattern(batch),
                   "--material-format", "raw", "--raw-format", "main"]
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            for path in out.rglob("*.material.main"):
                key = _resource(path.relative_to(out).as_posix().removesuffix(".material.main"))
                if key in batch:
                    raw[key] = read_material(path.read_bytes())
        if batch - raw.keys():
            raise ValueError(f"Missing material headers: {sorted(batch - raw.keys())[:5]}")
    return raw


def generate(directory, game, fd):
    groups, planets = redirects(GenerationConfig(directory))
    targets = {v for group in groups.values() for v in group["material"].values()}
    expression = "BaseMaterial in [" + ",".join(map(repr, PARENTS)) + "]"
    cmd = [fd, "-g", game, "-T", "material", "--list-format", "%n", "-m", expression]
    result = subprocess.run(cmd, capture_output=True, check=True, timeout=300)
    matched = {"0x" + line for line in result.stdout.decode().splitlines() if re.fullmatch("[a-f0-9]{16}", line)}
    if len(planets) != 438 or len(targets) != 579 or len(matched) != 2478:
        raise ValueError("Unexpected build 25480438 material inventory")
    raw = _extract(game, fd, targets | matched)
    by_parent = defaultdict(list)
    for key, item in raw.items():
        by_parent[item["parent"]].append(key)
    if not PARENTS.keys() <= by_parent.keys():
        raise ValueError("Unable to resolve all verified material parents")
    return dict(build="25480438", groups=groups, planets=planets,
                parents={k: sorted(v) for k, v in by_parent.items()}, families=PARENTS,
                replacements=_replacements(raw, groups, planets))


def encode(data):
    lines = ['{', '  "build":' + json.dumps(data["build"]) + ',']
    for i, field in enumerate(("groups", "planets", "parents", "families", "replacements")):
        if i:
            lines[-1] += ","
        lines.append(f'  "{field}":{{')
        rows = [f'    "{key}":' + json.dumps(row, sort_keys=True, separators=(",", ":"))
                for key, row in sorted(data[field].items())]
        lines.extend([",\n".join(rows), "  }"])
    return "\n".join(lines + ["}", ""])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "build/independent-config/data")
    parser.add_argument("--settings", type=Path, default=ROOT / "settings.json")
    parser.add_argument("--output", type=Path, default=ROOT / "weathering_resources.json")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    cfg = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    text = encode(generate(args.config, cfg["game"], cfg["filediver"]))
    if args.check:
        if args.output.read_text(encoding="utf-8") != text:
            raise ValueError("Generated weathering table differs")
    else:
        args.output.write_text(text, encoding="utf-8")
    print("Verified 25480438 weathering table")
