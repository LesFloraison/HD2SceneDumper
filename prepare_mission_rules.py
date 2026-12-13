"""Project build 25480438 static table exports into portable, pointer-free mission rules.

Inputs are previously exported arrays in the workspace, never a live process.
The image supplies read-only strings, region flags, distance scales and mission modifiers.
"""
import argparse
from pathlib import Path
import struct
import math

from generation_mission_rules import (MISSION_DELTAS_SHA256, MISSION_MODIFIERS_SHA256,
                                      STRUCTURED_DISTANCES_SHA256, MissionRules, mission_delta_ids,
                                      mission_modifiers, serialize, structured_distances)
from stingray_hash import id_string64


def _rows(data, start, count, stride):
    if start + count * stride > len(data):
        raise ValueError("Truncated static mission data")
    for index in range(count):
        at = start + index * stride
        yield data[at:at + stride]


def _u32(row, pos):
    return struct.unpack_from("<I", row, pos)[0]


def _ptr(row, pos):
    return struct.unpack_from("<Q", row, pos)[0]


def _positive(weight):
    if not math.isfinite(weight) or weight < 0:
        raise ValueError("Invalid native selection weight")
    return weight > 0


def project(tables, operations, image):
    """Static export layout documented in docs/generation_seed.md."""
    difficulty_start = 162 * 0x380 + 0x9000
    company_start = difficulty_start + 11 * 0x330
    if len(tables) != company_start + 9 * 0x40:
        raise ValueError("Expected the 25480438 mission, objective, difficulty and company arrays")
    # The string block is position-independent. Recover the base from a
    # known identifier, then verify the ID of every resolved name.
    first = 162 * 0x380 + 0xa0
    anchor = b"Objective_bug_purge_hatchery\0"
    offset = image.find(anchor, 0x2111000, 0x263c000)
    if offset < 0:
        raise ValueError("Missing objective string table")
    base = _ptr(tables, first + 8) - offset

    def ref(row, pos, count):
        start = _ptr(row, pos) - base
        if not 0x2111000 <= start <= min(len(image), 0x263c000) - count:
            raise ValueError("Static table reference outside the read-only image")
        return image[start:start+count]

    objectives = {}
    for row in _rows(tables, first, 152, 0xa0):
        name = ref(row, 8, 128).split(b"\0", 1)[0].decode("ascii")
        key = _u32(row, 0)
        label = name.removeprefix("Objective_")
        if label == name or id_string64(label) >> 32 != key or key in objectives:
            raise ValueError("Objective ID disagrees with the static string table")
        objectives[key] = dict(name=label, cap=_u32(row, 32), low=_u32(row, 36), unplaced=row[0x2d],
                               high=_u32(row, 40), flags=list(filter(None, row[152:])),
                               exclusion=row[0x2c])
    missions = {}
    for row in _rows(tables, 0, 162, 0x380):
        key, enabled, race, low, high = struct.unpack_from("<5I", row)
        size = _u32(row, 0x370)
        if not 1 <= size <= 8:
            raise ValueError("Invalid mission region list")
        flags = list(ref(row, 0x368, size))
        slots = []
        for entry in _rows(row, 64, 32, 24):
            oid, weight, toggle, category, start, cap = struct.unpack("<If4I", entry)
            if oid and _positive(weight) and cap:
                if oid not in objectives:
                    raise ValueError("Missing objective definition")
                slots.append([oid, weight, toggle, category, start, cap])
        missions[key] = dict(enabled=enabled, race=race, low=low, high=high, kind=_u32(row, 52),
                             mode=_ptr(row, 56), tags=list(filter(None, row[0x350:0x358])),
                             flags=flags, slots=slots)
    ops = {}
    for row in _rows(operations, 0, 25, 0x490):
        key, enabled, race, low, high = struct.unpack_from("<5I", row)
        entries = []
        for mid, weight in struct.iter_unpack("<If", row[0x38:0x138]):
            if mid and _positive(weight):
                if mid not in missions:
                    raise ValueError("Missing mission definition")
                entries.append([mid, weight])
        n = _u32(row, 0x208)
        if not 1 <= n <= 9:
            raise ValueError("Invalid operation quota count")
        quotas = [struct.unpack("<3If", x) for x in _rows(row, 0x178, n, 16)]
        ops[key] = dict(enabled=enabled, race=race, low=low, high=high,
                        entries=entries, quotas=quotas)
    difficulty = []
    for i, row in enumerate(_rows(tables, difficulty_start, 11, 0x330), 1):
        if _u32(row, 4) != i:
            raise ValueError("Invalid difficulty index")
        difficulty.append(dict(quotas=struct.unpack_from("<43I", row, 0x28),
                               distances=struct.unpack_from("<4f", row, 0xf0),
                               mission_count=_u32(row, 0x108)))
    tags = [row[4] for row in _rows(tables, company_start, 9, 64)]
    return dict(build=25480438, schema=2, objectives=objectives, missions=missions,
                operations=ops, difficulty=difficulty, company_tags=tags)


def project_modifiers(image):
    # +F419FD..+F41AC7 uses the same row number for both tables.
    rows = _rows(image, 0x21437d0, 4, 0x50)
    patterns = _rows(image, 0x2142658, 4, 12)
    data = b"".join(row[:4] + row[0xc:0x10] + row[0x14:0x24] + pattern
                    for row, pattern in zip(rows, patterns, strict=True))
    mission_modifiers(data)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Directory containing the static exports")
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    args = parser.parse_args()
    tables = (args.source/"tables.bin").read_bytes()
    image = (args.source/"level.bin").read_bytes()
    doc = project(tables, (args.source/"operations.bin").read_bytes(), image)
    distances = image[0x2143170:0x2143170+120]
    structured_distances(distances)
    modifiers = project_modifiers(image)
    payload = serialize(doc)
    rules = MissionRules(payload)
    # +F41E6C reads a resource key, not a pointer. Keep the old mission
    # projection usable when the optional component tables are unavailable.
    keys = {_u32(m, 0): _ptr(m, 0x360) for m in _rows(tables, 0, 162, 0x380) if _ptr(m, 0x360)}
    deltas = serialize(dict(build=25480438, mission_deltas=keys))
    mission_delta_ids(deltas)
    args.config.mkdir(parents=True, exist_ok=True)
    current = args.config / "mission_rules.json"
    existing = current.read_bytes() if current.is_file() else None
    if existing is not None and existing != payload:
        # A preparation run may be filling in mission_deltas.json beside
        # an older configuration. Keep its exact bytes for existing manifests.
        try:
            rules = MissionRules(existing)
        except ValueError:
            parser.error("Conflicting mission_rules.json. Choose a fresh configuration")
        payload = existing
        print("Preserving legacy mission_rules.json. Use a fresh --config for schema 2.")
    files = (("mission_rules.json", payload), ("mission_deltas.json", deltas),
             ("structured_distances.bin", distances), ("mission_modifiers.bin", modifiers))
    for name, data in files:
        target = args.config / name
        if target.exists() and target.read_bytes() != data:
            parser.error(f"Conflicting {name}. Choose a fresh configuration")
    for name, data in files:
        target = args.config / name
        if not target.exists():
            with target.open("xb") as out:
                out.write(data)
    print(f"Schema {rules.schema}, {len(rules.missions)} missions, {len(rules.objectives)} objectives, "
          f"{len(rules.operations)} operations, sha256={rules.sha256}\n"
          f"{len(keys)} mission delta references, sha256={MISSION_DELTAS_SHA256}\n"
          f"Structured distances, sha256={STRUCTURED_DISTANCES_SHA256}\n"
          f"Mission modifiers, sha256={MISSION_MODIFIERS_SHA256}")


if __name__ == "__main__":
    main()
