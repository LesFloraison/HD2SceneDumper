"""Resolve build 25480438 procedural SpeedTree rules from static tables.

The full input is HF_analysis's all_biomes_scatter_rules.json. The older
sandy.bin reader handles only the 0x4d000-byte slice at RVA 0x2a42000.
Neither reader uses a scene, an observed placement or a running game.
"""
import argparse
from dataclasses import dataclass, replace
import hashlib
import json
import logging
from operator import index
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from generation_scatter_rules import SANDY_DEFAULT
from stingray_hash import id_string64


BASE = 0x2a42000
SIZE = 0x4d000
TILE = 0x2a425a8 - BASE
SPECIES = 0x2a443c0 - BASE
RULE = struct.Struct("<HHffII")
# In order of the 26 registrations in the default branch of the sandy
# initializer. Each RVA addresses 32 material slots of 20 bytes each.
RULE_RVAS = (
    0x2a8c900, 0x2a88580, 0x2a8d080, 0x2a86500, 0x2a89e80, 0x2a86a00, 0x2a88d00,
    0x2a8dd00, 0x2a8ec00, 0x2a8b280, 0x2a89480, 0x2a8bf00, 0x2a86f00, 0x2a8e980,
    0x2a8d800, 0x2a8ad80, 0x2a8cb80, 0x2a8a880, 0x2a87400, 0x2a8ba00, 0x2a89200,
    0x2a8bc80, 0x2a43ec0, 0x2a8a380, 0x2a8e200, 0x2a8b000,
)


def _row(resource, tile, rules, *, include_rotation=False):
    if not resource or tile != (32, 1., 1.):
        raise ValueError("Unexpected resource or pattern tile")
    bands = []
    common = set()
    for slot, lo, hi, smin, smax, rotation, filt in rules:
        if hi <= lo:
            continue
        if not (0 <= slot < 32 and 0 <= lo < hi <= 65535 and 0 < smin <= smax <= 10
                and (rotation == 3 or include_rotation and rotation == 1)):
            raise ValueError("Unsupported material, scale or rotation")
        common.add((smin, smax, filt, rotation))
        bands.append((slot, lo, hi))
    if len(common) != 1:
        raise ValueError("Expected active rules with one scale range and filter per species")
    low, high, gate, rotation = common.pop()
    row = resource, low, high, gate, tuple(bands)
    return (*row, rotation) if include_rotation else row


def from_binary(data):
    if len(data) != SIZE:
        raise ValueError("Wrong size for sandy table slice")
    tile = struct.unpack_from("<Iff", data, TILE)
    rows = []
    for i, rva in enumerate(RULE_RVAS):
        resource = struct.unpack_from("<Q", data, SPECIES + 0x2860*i)[0]
        rules = ((slot, *RULE.unpack_from(data, rva - BASE + slot*RULE.size)) for slot in range(32))
        rows.append(_row(resource, tile, rules))
    return tuple(rows)


def _preset(zone, *, include_rotation):
    rows = []
    for species in zone["species"]:
        tile = species["N"], species["spacing"], species["min_dist"]
        rules = ((r["mat"], r["pmin"], r["pmax"], r["smin"], r["smax"], r["rot"], r["filter"])
                 for r in species["rules"])
        rows.append(_row(int(species["speedtree_id"], 16), tile, rules,
                         include_rotation=include_rotation))
    return tuple(rows)


def from_json(document):
    sandy = document["biomes"]["sandy"]
    zone = sandy["zones"]["default"]
    if (int(sandy["planet_hash"], 16), int(zone["zone_hash"], 16)) != (0x850b200c, 0xf2760503):
        raise ValueError("Unexpected planet or zone")
    return _preset(zone, include_rotation=False)


def verify(rows):
    def canonical(row):
        resource, lo, hi, filt, bands = row
        return struct.pack("<QffI", resource, lo, hi, filt), bands

    return tuple(map(canonical, rows)) == tuple(map(canonical, SANDY_DEFAULT))


_FILENAME = "all_biomes_scatter_rules.json"
# The source export predates a build field. Fingerprint its actual registrations
# in canonical JSON, retaining species order and ignoring indentation/line endings.
_BUILD_25480438 = "bde254b33b3325cd2628cb9da17117e9399a7fddcd3ade520d680608ec443ae7"


def catalogue(document):
    biomes = document["biomes"]
    data = json.dumps(biomes, sort_keys=True, separators=(",", ":")).encode()
    if (document.get("build", 25480438) != 25480438
            or hashlib.sha256(data).hexdigest() != _BUILD_25480438 or not verify(from_json(document))):
        raise ValueError("Scatter rule export does not match the verified build 25480438 tables")
    return {int(b["planet_hash"], 16): (name, {
        int(z["zone_hash"], 16): _preset(z, include_rotation=True) for z in b["zones"].values()
    }) for name, b in biomes.items()}


@dataclass(frozen=True)
class ScatterRules:
    biome: str
    zone_palette: tuple
    active_filter: int
    species: tuple  # (resource, enabled), in first registration order across the palette
    presets: tuple  # distinct sets of (resource, low, high, gate, bands, rotation)
    indices: tuple  # zone palette index -> preset index
    missing: tuple = ()  # registered IDs absent from the local game data


def _select(config, fields, zone_palette, library):
    """InitializeGlobalScatterIndirection, using unrelocated zone and planet records."""
    palette = tuple(map(index, zone_palette))
    zones = config.records("zone_data")
    if (not 1 <= len(palette) <= 32 or len(set(palette)) != len(palette)
            or not all(1 <= i <= len(zones) for i in palette)):
        raise ValueError("Invalid scatter zone palette")
    planet = config.planet(fields["planet_settings"]).u32(0x2e8)
    if planet not in library:
        raise ValueError(f"No scatter rules for biome 0x{planet:08x} in build 25480438")
    biome = library[planet][0]
    active_filter = fields["race"]
    species, presets, indices = {}, {}, []
    for zone_id in palette:
        zone = zones[zone_id - 1]
        name = zone.text(0xa8)
        sources = [(planet, id_string64(name) >> 32)] if name is not None else []
        sources.extend((r.u32(0) or planet, r.u32(4)) for r in zone.array(0xb0, 8))
        # The only override in 25480438 is the cave, which has no base preset.
        if len(sources) > 1:
            raise ValueError(f"Unsupported layered scatter overrides in zone {zone_id}")
        rows = ()
        if sources:
            key, preset = sources[0]
            if key not in library or preset not in library[key][1]:
                raise ValueError(f"No scatter preset 0x{key:08x}/0x{preset:08x} for zone {zone_id}")
            rows = library[key][1][preset]
        indices.append(presets.setdefault(rows, len(presets)))
        for resource, _, _, gate, _, _ in rows:
            species[resource] = species.get(resource, False) or gate in (0, active_filter)
    if len(species) > 128:
        raise ValueError("Too many scatter species for build 25480438")
    return ScatterRules(biome, palette, active_filter, tuple(species.items()), tuple(presets), tuple(indices))


def _verify_cells(settings, resources):
    """Check the serialized SpeedTree resource's sixth float before using the 16 m kernel."""
    from terrain_materials import _pattern, _run
    if not resources:
        return ()
    found = set()
    cache = Path(__file__).resolve().parent / ".cache"
    cache.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=cache) as tmp:
        _run(settings["game"], settings["filediver"], Path(tmp), "speedtree",
             _pattern({f"0x{key:016x}" for key in resources}), "--speed-tree-format", "raw",
             "--raw-format", "main")
        for path in Path(tmp).rglob("*.speedtree.main"):
            name = path.relative_to(tmp).as_posix().removesuffix(".speedtree.main")
            key = int(name, 16) if name.startswith("0x") else id_string64(name)
            with path.open("rb") as stream:
                header = stream.read(28)
            if key not in resources or len(header) != 28 or struct.unpack_from("<f", header, 24)[0] != 16:
                raise ValueError(f"Unsupported SpeedTree resource or cell size for 0x{key:016x}")
            found.add(key)
    missing = resources - found
    # Two registrations have no matching resource in the 25480438 game
    # packages. Preserve their placement bands and IDs for inspection, but
    # never claim to have verified their cell size or exported their geometry.
    if missing:
        names = ", ".join(f"0x{x:016x}" for x in sorted(missing))
        if missing - {0xa61ceaa04f134e7b, 0x9c8285c985ab6652}:
            raise ValueError(f"Missing active SpeedTree resources in the selected game data: {names}")
        logging.warning("Missing SpeedTree resources %s. Assuming 16 m cells for placement only", names)
    return tuple(sorted(missing))


def scatter_rules_path(directory, settings):
    """Use the same rule catalogue for generated and captured scenes."""
    if settings.get("scatter_rules"):
        return Path(settings["scatter_rules"])
    path = directory / _FILENAME
    if not path.is_file() and settings.get("game"):
        return Path(settings["game"]).resolve().parent.parent / "HF_analysis" / "out" / _FILENAME
    return path


def rules_for(config, fields, zone_palette, settings):
    """Select the static presets for a generated palette. No historical data is read."""
    path = scatter_rules_path(config.directory.parent, settings)
    if path.is_file():
        library = catalogue(json.loads(path.read_bytes()))
    elif not settings.get("scatter_rules") and config.planet(fields["planet_settings"]).u32(0x2e8) == 0x850b200c:
        # The bundled build-specific subset keeps the original sandy/default path portable.
        library = {0x850b200c: ("sandy", {0xf2760503: tuple((*r, 3) for r in SANDY_DEFAULT)})}
    else:
        raise FileNotFoundError(f"Provide the static {_FILENAME} for build 25480438 in the config "
                                f"directory or set scatter_rules in settings.json. Tried {path}")
    selected = _select(config, fields, zone_palette, library)
    if settings.get("game") and settings.get("filediver"):
        missing = _verify_cells(settings, {k for k, enabled in selected.species if enabled})
        selected = replace(selected, missing=missing)
    return selected


def prepare(document, directory):
    """Validate and store the portable registration table alongside the static inputs."""
    catalogue(document)
    payload = dict(build=25480438, biomes=document["biomes"])
    path = Path(directory) / _FILENAME
    if path.exists():
        catalogue(json.loads(path.read_bytes()))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, separators=(",", ":"), allow_nan=False)
            stream.write("\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--prepare-config", type=Path,
                        help="Save verified JSON rules in this independent config directory")
    args = parser.parse_args()
    if args.tables.suffix.lower() == ".json":
        document = json.loads(args.tables.read_bytes())
        rows = from_json(document)
    else:
        if args.prepare_config:
            parser.error("--prepare-config requires the full all_biomes_scatter_rules.json export")
        rows = from_binary(args.tables.read_bytes())
    result = dict(verified=verify(rows), species=len(rows), bands=sum(len(r[4]) for r in rows))
    if args.tables.suffix.lower() == ".json":
        library = catalogue(document)
        presets = [rows for _, zones in library.values() for rows in zones.values()]
        result["catalogue"] = dict(build=25480438, biomes=len(library), presets=len(presets),
                                   bands=sum(len(row[4]) for preset in presets for row in preset))
        if args.prepare_config:
            result["prepared"] = str(prepare(document, args.prepare_config))
    if args.show:
        result["rows"] = [(f"0x{resource:016x}", *fields) for resource, *fields in rows]
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
