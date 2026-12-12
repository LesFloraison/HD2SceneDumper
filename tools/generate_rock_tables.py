"""Rebuild rock_overrides.json and rock_params.json from the offline asset archives.

Run python -B tools/generate_rock_tables.py --check to compare in memory.
Omit --check to update both tables. The input paths default to the local
analysis projects beside HD2SceneDumper. See --help for overrides.

Input schemas are Filediver v0.7.74 PlanetData and PlanetOverrideSettings
plus build 25480438 Stingray materials. The adjacent HD2_LayerMask/tools
project supplies the read-only Slim bundle reader and its lz4 dependency.
This is an offline developer tool. Exporting a scene only needs the two JSONs.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import struct
import sys
import zlib

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT.parent
HF = BASE / "HF_analysis"
MASK = BASE / "HD2_LayerMask"
sys.path.insert(0, str(ROOT))
from terrain_materials import _resource


def resource(name):
    return int(_resource(name), 16)


def hex_id(value):
    return f"0x{value:016x}"


TEXTURE = resource("texture")
MATERIAL = resource("material")
PLACEHOLDERS = (0x97D390D15D499B0C, 0xCDF23C25CCAB7A90)
USAGES = ("triplanar_detail_albedo", "triplanar_detail_data")
OVERRIDES = 0x003BA515
PLANETS = 0x08C2B982


def require(ok, description):
    if not ok:
        raise ValueError(description)


def embedded_tables(filediver):
    """Find the two embedded compressed data assets by their LDLD type."""
    binary = filediver.read_bytes()
    result = {}
    for entry in re.finditer(b"\x1f\x8b\x08", binary):
        # Neither executable offsets nor the order of embedded assets are stable.
        stream = zlib.decompressobj(31)
        start = entry.start()
        try:
            head = stream.decompress(binary[start:start+1024], 16)
        except zlib.error:
            continue
        if len(head) != 16 or head[4:8] != b"LDLD":
            continue
        key = struct.unpack_from("<I", head, 12)[0]
        if key in (OVERRIDES, PLANETS):
            data = head + stream.decompress(stream.unconsumed_tail + binary[start+1024:start+1_000_000],
                                            4_000_000)
            require(stream.eof and key not in result, "Truncated or duplicate Filediver data table")
            result[key] = data
    require(result.keys() == {OVERRIDES, PLANETS}, "Expected Filediver v0.7.74 data tables")
    return result


def records(blob, expected):
    count, = struct.unpack_from("<I", blob)
    offset = 4
    for _ in range(count):
        magic, version, key, length = struct.unpack_from("<4sIII", blob, offset)
        require((magic, version, key) == (b"LDLD", 1, expected), "Unsupported DataLibrary layout")
        offset += 24
        require(offset + length <= len(blob), "Truncated DataLibrary record")
        yield blob[offset:offset+length]
        offset += length
    # PlanetData appends one 64-bit entry per planet after the record list.
    trailing = count * 8 if expected == PLANETS else 0
    require(offset + trailing == len(blob), "Unexpected data after DataLibrary records")


def parse_overrides(blob):
    rows = {}
    for data in records(blob, OVERRIDES):
        offset, count = struct.unpack_from("<QQ", data)
        for i in range(count):
            label, short, package, pos, n = struct.unpack_from("<QI4xQQQ", data, offset + i*40)
            name = data[label:data.index(0, label)].decode()
            require(short == resource(name) >> 32 and name not in rows, f"Invalid override {name}")
            refs = [struct.unpack_from("<3Q", data, pos + j*24) for j in range(n)]
            rows[name] = (package, refs)
    return rows


def parse_material(data, names):
    count, = struct.unpack_from("<I", data, 64)
    usages = struct.unpack_from(f"<{count}I", data, 136)
    ids = struct.unpack_from(f"<{count}Q", data, 136 + count*4)
    textures = dict(zip(usages, ids))
    if not all(resource(key) >> 32 in textures for key in USAGES):
        return None
    size, = struct.unpack_from("<I", data, 104)
    start = 136 + 12*count
    values = start + 20*size
    require(values <= len(data), "Truncated material settings")
    params = {}
    # Filediver's SettingDefinition types 0..3 are scalar, float2, float3, float4.
    for kind, _, key, offset, _ in struct.iter_unpack("<5I", data[start:values]):
        if kind > 3:
            continue
        floats = struct.unpack_from(f"<{kind+1}f", data, values + offset)
        require(all(map(math.isfinite, floats)), "Nonfinite material setting")
        # Keep the shortest round-tripping float32 representation used in GLB extras.
        params[names[key]] = [int(x) if x.is_integer() and abs(x) < 2**31
                              else float(str(np.float32(x))) for x in floats]
    if "triplanar_detail_tiler" not in params:
        return None
    result = dict(sorted(params.items()))
    pair = tuple(textures[resource(key) >> 32] for key in USAGES)
    if pair != PLACEHOLDERS:
        require(all(pair) and not set(pair).intersection(PLACEHOLDERS), "Partial texture override")
        result["rock_textures"] = dict(albedo=hex_id(pair[0]), normal=hex_id(pair[1]))
    return result


def read_packages(args, overrides, archived):
    sys.path.insert(0, str(args.bundle_tools))
    from inspect_slim_bundles import BundleReader, parse_legacy_resources

    reader = BundleReader(args.game / "data")
    names = {resource(name) >> 32: name for name in args.thin_hashes.read_text(
        encoding="utf-8-sig").splitlines() if name and not name.startswith("//")}
    defaults, materials, textures = {}, {}, {}
    for name, (package, refs) in overrides.items():
        data = reader.load_package(f"{package:016x}")
        entries = {(r.type_id, r.file_id): r for r in parse_legacy_resources(data)}
        for (kind, key), item in entries.items():
            if kind != TEXTURE:
                continue
            start = item.main_offset + 192  # Stingray stream descriptor
            hdr = data[start:start+148]
            if hdr[:4] == b"DDS ":
                textures[key] = (*struct.unpack_from("<II", hdr, 12), struct.unpack_from("<I", hdr, 140)[0])
        replace = {old: new for t, old, new in refs if t == TEXTURE}
        if set(PLACEHOLDERS).intersection(replace):
            previous = {old: new for t, old, new in archived[name][1] if t == TEXTURE}
            for old, side in zip(PLACEHOLDERS, (1024, 2048)):
                new = replace[old]
                require(new == previous[old], f"Override differs from archived data for {name}")
                require((TEXTURE, new) in entries and textures[new] == (side, side, 3),
                        f"Missing or incompatible texture {hex_id(new)} in {name}")
            defaults[name] = dict(package=hex_id(package), albedo=hex_id(replace[PLACEHOLDERS[0]]),
                                  normal=hex_id(replace[PLACEHOLDERS[1]]))
        settings = {}
        for kind, old, new in refs:
            if kind != MATERIAL:
                continue
            item = entries.get((MATERIAL, new))
            # Keep explicit omissions so later packages can clear an earlier binding.
            settings[hex_id(old)] = None
            if item:
                start = item.main_offset
                settings[hex_id(old)] = parse_material(data[start:start+item.main_size], names)
        materials[name] = settings
    for settings in materials.values():
        for row in settings.values():
            if row and "rock_textures" in row:
                shapes = [textures[int(value, 16)] for value in row["rock_textures"].values()]
                require(all(w == h and 1 <= n <= 3 for w, h, n in shapes)
                        and shapes[0][2] == shapes[1][2], f"Invalid rock texture pair {shapes}")
    return defaults, materials


def build(args):
    blobs = embedded_tables(args.filediver)
    overrides = parse_overrides(blobs[OVERRIDES])
    archived = parse_overrides(args.archived.read_bytes())
    defaults, materials = read_packages(args, overrides, archived)
    labels = json.loads(args.labels.read_text(encoding="utf-8"))["planets"]
    planets = list(records(blobs[PLANETS], PLANETS))
    require({p["idx"] for p in labels} == set(range(len(planets))), "Incompatible biome labels")
    names = {resource(name) >> 32: name for name in overrides}
    header = (ROOT / "mod/projectors.h").read_text(encoding="utf-8")
    projectors = {resource(f"content/env_shared/assets/terrain_projectors/{name}_projector"):
                  name + "_projector" for name in re.findall(r'"(\w+_planet_(?:generic|specific))"', header)}
    bindings, candidates = {}, defaultdict(list)
    for label in labels:
        data = planets[label["idx"]]
        generic, specific = [projectors[k] for k in struct.unpack_from("<2Q", data, 32)]
        offset, count = struct.unpack_from("<QQ", data, 568)
        chain = [names.get(struct.unpack_from("<I", data, offset + 8*i)[0]) for i in range(count)]
        applied = [key for key in chain if key in defaults]
        require(applied and (len(applied) == 1 or applied == ["moor_shared", "moor_arid"]),
                f"Unknown texture override priority for {chain}")
        planet = ("sandy_mineral" if specific == "sandy_mineral_planet_specific_projector"
                  else label["scatter_planet_name"])
        active = applied[-1]
        row = dict(generic=generic, specific=specific, override=active, **defaults[active])
        require(bindings.setdefault(planet, row) == row, f"Inconsistent biome binding for {planet}")
        resolved = {}
        for key in chain:
            resolved.update(materials.get(key, {}))
        candidates[planet].append(resolved)
    require(set(defaults) == {r["override"] for r in bindings.values()}, "Unmapped rock override")
    # Retain only unambiguous assignments across all records in a given biome.
    params = {}
    for name, rows in sorted(candidates.items()):
        params[name] = {key: value for key, value in sorted(rows[0].items())
                        if value and all(r.get(key) == value for r in rows)}
    source = dict(
        build="25480438", resource_type="texture",
        placeholders=dict(albedo=hex_id(PLACEHOLDERS[0]), normal=hex_id(PLACEHOLDERS[1])),
        albedo="triplanar_detail_albedo, three 1024 x 1024 DDS slices",
        normal="triplanar_detail_data, three 2048 x 2048 DDS slices of packed material data",
        override_table="Filediver v0.7.74 PlanetOverrideSettings, texture replacements by old resource ID",
        override_sha256=sha256(blobs[OVERRIDES]).hexdigest(),
        projector_table="Filediver v0.7.74 PlanetData, generic and specific projector IDs and ordered resource override lists",
        projector_sha256=sha256(blobs[PLANETS]).hexdigest(),
        names="HF_analysis/out/zones_and_planets_dump.json scatter_planet_name, with sandy_mineral separated by its specific projector",
        cross_check=f"All {len(defaults)} texture pairs also match the archived run39 generated_planet_override_settings.dl_bin. Each target texture ID and DDS array size was checked in its listed HellForge game/data package.",
        selection="Specific projector takes priority. For shared projectors with distinct texture pairs, match the captured biome. moor_arid overrides moor_shared.")
    return dict(source=source, planets=dict(sorted(bindings.items()))), params


def encode_params(params):
    # One material per line for readable diffs and compact storage.
    groups = []
    for name, rows in params.items():
        lines = [f'    "{key}": ' + json.dumps(row, separators=(",", ":"), allow_nan=False)
                 for key, row in rows.items()]
        body = "\n" + ",\n".join(lines) + "\n  " if lines else ""
        groups.append(f'  "{name}": {{' + body + "}")
    return "{\n" + ",\n".join(groups) + "\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare both tables without writing")
    parser.add_argument("--game", type=Path, default=BASE / "HellForge/game")
    parser.add_argument("--filediver", type=Path, default=HF / "tools/filediver-v0.7.74/filediver-cli/filediver.exe")
    parser.add_argument("--labels", type=Path, default=HF / "out/zones_and_planets_dump.json")
    parser.add_argument("--bundle-tools", type=Path, default=MASK / "tools")
    parser.add_argument("--archived", type=Path, default=MASK / "ghidra-analysis/run39/task104_after_water"
                        / "remaining_simple_configs/generated_planet_override_settings.dl_bin")
    parser.add_argument("--thin-hashes", type=Path, default=BASE / "HD2_analysis/03_tooling"
                        / "filediver-v0.7.36/source-build/hashes/thinhashes.txt")
    parser.add_argument("--output", type=Path, default=ROOT)
    args = parser.parse_args()
    overrides, params = build(args)
    tables = {"rock_overrides.json": json.dumps(overrides, indent=2) + "\n",
              "rock_params.json": encode_params(params)}
    for name, value in tables.items():
        path = args.output / name
        if args.check:
            require(path.read_text(encoding="utf-8") == value, f"Generated data differs from {path}")
        else:
            args.output.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(value, encoding="utf-8", newline="\n")
            tmp.replace(path)
    materials = [row for group in params.values() for row in group.values()]
    print(f"{len(params)} biomes, {len(materials)} material overrides, "
          f"{sum('rock_textures' in row for row in materials)} explicit texture pairs")


if __name__ == "__main__":
    main()
