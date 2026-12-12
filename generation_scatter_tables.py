"""Read build 25480438 sandy/default rule constants from a local table export.

The binary form is the 0x4d000-byte static data slice starting at RVA
0x2a42000. No function pointers are read and no game code is run. A prior
HF_analysis all_biomes_scatter_rules.json export can be checked separately.
"""
import argparse
import json
from pathlib import Path
import struct

from generation_scatter_rules import SANDY_DEFAULT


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


def _row(resource, tile, rules):
    if not resource or tile != (32, 1., 1.):
        raise ValueError("Unexpected resource or pattern tile")
    bands = []
    common = set()
    for slot, lo, hi, smin, smax, rotation, filt in rules:
        if hi <= lo:
            continue
        if not (0 <= slot < 32 and 0 <= lo < hi <= 65535 and 0 < smin <= smax <= 10 and rotation == 3):
            raise ValueError("Unsupported material, scale or rotation")
        common.add((smin, smax, filt))
        bands.append((slot, lo, hi))
    if len(common) != 1:
        raise ValueError("Expected active rules with one scale range and filter per species")
    return resource, *common.pop(), tuple(bands)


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


def from_json(document):
    sandy = document["biomes"]["sandy"]
    zone = sandy["zones"]["default"]
    if (int(sandy["planet_hash"], 16), int(zone["zone_hash"], 16)) != (0x850b200c, 0xf2760503):
        raise ValueError("Unexpected planet or zone")
    rows = []
    for species in zone["species"]:
        tile = species["N"], species["spacing"], species["min_dist"]
        rules = ((r["mat"], r["pmin"], r["pmax"], r["smin"], r["smax"], r["rot"], r["filter"])
                 for r in species["rules"])
        rows.append(_row(int(species["speedtree_id"], 16), tile, rules))
    return tuple(rows)


def verify(rows):
    def canonical(row):
        resource, lo, hi, filt, bands = row
        return struct.pack("<QffI", resource, lo, hi, filt), bands

    return tuple(map(canonical, rows)) == tuple(map(canonical, SANDY_DEFAULT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path)
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    if args.tables.suffix.lower() == ".json":
        rows = from_json(json.loads(args.tables.read_text(encoding="utf-8")))
    else:
        rows = from_binary(args.tables.read_bytes())
    result = dict(verified=verify(rows), species=len(rows), bands=sum(len(r[4]) for r in rows))
    if args.show:
        result["rows"] = [(f"0x{resource:016x}", *fields) for resource, *fields in rows]
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
