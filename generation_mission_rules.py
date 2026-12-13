"""Read the build's static operation, mission, objective and difficulty records."""
from collections import Counter
import hashlib
import json
import struct
from typing import NamedTuple

from mission_objectives import Candidate, Mission, _advance, _pick, mission_seed, select_objectives


MISSION_DELTAS_SHA256 = "203640f20161c11b8a8c4f40f59a53a55411126e77bdb4b4188d3befa28d44d2"
MISSION_MODIFIERS_SHA256 = "1ba021cfd93e72d85dbe727ff1053c9166ff595897cdba3a122334b8287672da"
STRUCTURED_DISTANCES_SHA256 = "a208698d5accf3c66c22703b0c5e945c3acacb2677b67dcc3069f738cb048dda"
MISSION_RULES_SHA256 = "6b2ced2d042dab61f07b24792e31a2f16a48e8e8a23164e078c3c34666ec57a2"
LEGACY_RULES_SHA256 = "e833b9f3eeae7fd7997bbab4ee79d7ded35882eb50971a327447c14160414157"

# The original projection omitted +108 in the difficulty table and +2C
# in the objective table. Only seven nonzero masks occur in random pools.
_LEGACY_MISSION_COUNTS = (1, 1, 2, 2, 3, 3, 3, 3, 3, 3, 3)
_LEGACY_EXCLUSIONS = {
    "bug_retrieve_larva": 1,
    "bug_hive_world_retrieve_se_equipment": 1,
    "bug_hive_world_retrieve_se_equipment_briefcase": 1,
    "bug_kill_world": 2,
    "cy_convoy_assault": 4,
    "gen_destroy_research_station": 5,
    "gen_raise_flag": 6,
}


def serialize(data):
    return (json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def structured_distances(payload):
    """Ten rows of three float32 urban pattern scales, before mod extensions."""
    if hashlib.sha256(payload).hexdigest() != STRUCTURED_DISTANCES_SHA256:
        raise ValueError("Unexpected structured distance table for build 25480438")
    return tuple(struct.iter_unpack("<3f", payload))


class MissionModifier(NamedTuple):
    outposts: float
    maps: tuple
    patterns: tuple


def mission_modifiers(payload):
    """Mission kind, outpost quota multiplier, map and structured pattern scales."""
    if hashlib.sha256(payload).hexdigest() != MISSION_MODIFIERS_SHA256:
        raise ValueError("Unexpected mission modifiers for build 25480438")
    return {row[0]: MissionModifier(row[1], row[2:6], row[6:])
            for row in struct.iter_unpack("<I8f", payload)}


# Preserve old configuration directories. Parse the same float32 values and
# require their fingerprint to match the projection from the original image.
LEGACY_MODIFIERS = mission_modifiers(b"".join(struct.pack("<I8f", *row) for row in (
    (6, 1., .75, .875, .85, .75, .85, .85, .85),
    (2, 0., .2, .2, .2, .2, .2, .2, .2),
    (7, 1.25, 1., 1., .85, 1., .85, .85, .85),
    (8, 1., .9, 1., .85, 1., 1., 1., 1.),
)))


def mission_delta_ids(payload):
    """Nonzero mission +0x360 references for the same build as mission_rules.json."""
    if hashlib.sha256(payload).hexdigest() != MISSION_DELTAS_SHA256:
        raise ValueError("Unexpected mission delta references for build 25480438")
    return {int(k): v for k, v in json.loads(payload)["mission_deltas"].items()}


def _component_delta(base, table, key):
    """+4F3990 and +515540. Apply component 8's byte patches in source order."""
    if not key:
        return base
    index = next((r.u32(8) for r in table.array(0, 16) if r.u64(0) == key), None)
    groups = table.array(16, 8)
    if index is None or index >= len(groups):
        raise ValueError("Missing mission entity delta")
    group = groups[index]
    types = table.array(32, 12)
    edits = table.array(48, 12)
    offset, nbytes = table.u64(64), table.u32(72)
    if offset + nbytes > table.size or group.u32(4) + group.u32(0) > len(types):
        raise ValueError("Invalid mission delta range")
    result = bytearray(base)
    for item in types[group.u32(4):group.u32(4)+group.u32(0)]:
        if item.u32(0) != 8:
            continue
        start, count = item.u32(4), item.u32(8)
        if start + count > len(edits):
            raise ValueError("Invalid mission edit range")
        for edit in edits[start:start+count]:
            dst, size, src = edit.u32(0), edit.u32(4), edit.u32(8)
            if src + size > nbytes or dst + size > len(base):
                raise ValueError("Invalid mission component edit")
            pos = table.offset + offset + src
            result[dst:dst+size] = table.data[pos:pos+size]
    return bytes(result)


def mission_distances(directory, missions, kind):
    """Resolve the mission settings component before applying its byte edits."""
    from generation_config import DLRecord
    from generation_samples import _entity_table

    ids = mission_delta_ids((directory/"mission_deltas.json").read_bytes())
    tables = directory/"visibility"
    data = _entity_table(tables/"generated_entities.dl_bin", 0x09e13fac)
    changes = _entity_table(tables/"generated_entity_deltas.dl_bin", 0x683e604f)
    if len(data) != 0x260 + 20*0x4c:
        raise ValueError("Unexpected mission settings component size")
    slots = {key: i for key, i in struct.iter_unpack("<QQ", data[:0x260]) if key}
    if sorted(slots.values()) != list(range(19)):
        raise ValueError("Invalid mission settings component index")
    deltas = DLRecord(changes, 0x683e604f, 0, len(changes))
    # +F41E13..+F41E5C converts the mission kind to an entity type
    # before +ACF5E0 resolves the faction. Kind 3 uses the type 1 default.
    keys = {
        2: {2: 0x0e5f20cab6e2ea5d, 3: 0x014814c021721d41, 4: 0x7d6cfdb4f41ad1c1},
        3: {2: 0xd47affee94bd098f, 3: 0x9ba2e41c218b41ff, 4: 0x392c6d2a6b9934ff},
    }[kind]
    scales = {}
    for mid, item in missions.items():
        if item["kind"] != kind:
            continue
        offset = 0x260 + slots[keys[item["race"]]]*0x4c
        settings = _component_delta(data[offset:offset+0x4c], deltas, ids.get(mid))
        scales[mid] = struct.unpack_from("<f", settings, 0x28)[0]
    return scales


def horde_distances(directory, missions):
    return mission_distances(directory, missions, 2)


class MissionRules:
    def __init__(self, payload):
        self.sha256 = hashlib.sha256(payload).hexdigest()
        # Only normalized rule columns are hashed. Native pointers vary by session.
        if self.sha256 not in (LEGACY_RULES_SHA256, MISSION_RULES_SHA256):
            raise ValueError("Unexpected mission rules for build 25480438")
        doc = json.loads(payload)
        if doc["build"] != 25480438:
            raise ValueError("Unsupported mission rules build")
        self.schema = doc.get("schema", 1)
        if self.sha256 == LEGACY_RULES_SHA256:
            for item, count in zip(doc["difficulty"], _LEGACY_MISSION_COUNTS, strict=True):
                item["mission_count"] = count
            for item in doc["objectives"].values():
                item["exclusion"] = _LEGACY_EXCLUSIONS.get(item["name"], 0)
        self.missions = {int(k): v for k, v in doc["missions"].items()}
        self.objectives = {int(k): v for k, v in doc["objectives"].items()}
        self.operations = {int(k): v for k, v in doc["operations"].items()}
        self.tags = doc["company_tags"]
        self.mission_counts = tuple(item["mission_count"] for item in doc["difficulty"])
        self.difficulty = []
        for item in doc["difficulty"]:
            row = bytearray(0x10c)
            struct.pack_into("<43I", row, 0x28, *item["quotas"])
            struct.pack_into("<4f", row, 0xf0, *item["distances"])
            struct.pack_into("<I", row, 0x108, item["mission_count"])
            self.difficulty.append(bytes(row))
        if (len(self.missions), len(self.objectives), len(self.operations),
                len(self.tags), len(self.difficulty)) != (162, 152, 25, 9, 11):
            raise ValueError("Incomplete mission rules")

    def region_flags(self, key):
        if key not in self.missions:
            raise ValueError("Unknown mission region flags")
        flags = self.missions[key]["flags"]
        # +11E6884..+11E690A treats a zero in the allowed list as a wildcard.
        return (1, 2, 3, 4, 5) if 0 in flags else flags

    def operation(self, key, difficulty, seed, index, flags):
        """Return both selected ID and seed. Kind draws depend on the active quotas."""
        mission_seed(seed, index)  # validate only, do not assume fixed draw count
        op = self.operations.get(key)
        if (not op or not op["enabled"] or type(difficulty) is not int
                or not op["low"] <= difficulty <= min(op["high"], len(self.mission_counts))):
            raise ValueError("No eligible operation settings")
        # +11E2B60 uses difficulty +108 for ordinary operations.
        if index >= self.mission_counts[difficulty-1]:
            raise ValueError("Mission index outside the operation's difficulty budget")
        quotas = {kind: (low, high, weight) for kind, low, high, weight in op["quotas"]}
        pools, eligible = {}, []
        for mid, weight in op["entries"]:
            m = self.missions[mid]
            if (m["enabled"] and m["race"] in (0, op["race"])
                    and m["low"] <= difficulty <= m["high"] and flags.intersection(self.region_flags(mid))):
                pools.setdefault(m["kind"], []).append((mid, weight))
                eligible.append((mid, weight))
        if not eligible:
            raise ValueError("No eligible mission for this difficulty and region")
        state = seed & 0xffffffff
        used, counts = Counter(), Counter()
        for _ in range(index + 1):
            # +11E5271 uses quota order for minima, then first encounter
            # order for the weighted draw. A kind absent from the quota
            # table still counts toward the pool size but has no weight.
            kind = next((k for k, (low, _, _) in quotas.items() if counts[k] < low), None)
            if kind is None:
                kinds = [k for k in pools if k not in quotas or not quotas[k][1] or counts[k] < quotas[k][1]]
                if len(kinds) == 1:
                    kind = kinds[0]
                elif len(kinds) > 1:
                    weighted = [k for k in kinds if k in quotas]
                    weights = [quotas[k][2] for k in weighted]
                    if any(weights):
                        state = _advance(state)
                        kind = weighted[_pick(weights, state)]
            # +11E55C8 retries with no kind filter if the required kind
            # has no eligible mission. Preserve original interleaved order.
            pool = pools.get(kind, eligible)
            state = _advance(state)
            if len(pool) == 1:
                mid = pool[0][0]
            else:
                roll = _advance(((state >> 32) + seed) & 0xffffffff)
                least = min(used[mid] for mid, _ in pool)
                candidates = [(mid, weight) for mid, weight in pool if used[mid] == least]
                mid = candidates[_pick([w for _, w in candidates], roll)][0]
                used[mid] += 1
            counts[self.missions[mid]["kind"]] += 1
        return mid, state >> 32

    def fields(self, key, difficulty, seed, flag):
        if key not in self.missions or type(seed) is not int or not 0 <= seed <= 0xffffffff:
            raise ValueError("Invalid mission ID or seed")
        m = self.missions[key]
        if (type(difficulty) is not int or not m["low"] <= difficulty <= min(m["high"], len(self.difficulty))
                or flag not in self.region_flags(key)):
            raise ValueError("Mission outside the difficulty or region interval")
        ordered, optional, secondary = [], [], []
        primary = False
        for oid, weight, _, category, start, cap in m["slots"]:
            obj = self.objectives[oid]
            if ((obj["flags"] and flag not in obj["flags"]) or difficulty < obj["low"]
                    or obj["high"] and difficulty > obj["high"]):
                continue
            limit = min(cap, obj["cap"])
            candidate = Candidate(obj["name"], limit, start, weight, obj["low"], obj["high"] or 11,
                                  exclusion=obj["exclusion"], fixed=category == 4)
            if category in (0, 1):
                primary |= category == 0
                ordered.append(candidate)
            elif category == 4 and start == limit:
                # Every class-4 slot in this build is already at its cap.
                ordered.append(candidate)
            elif category == 3:
                optional.append(candidate)
            elif category == 2:
                secondary.append(candidate)
            else:
                raise ValueError("Unsupported objective slot category")
        if not primary:
            raise ValueError("No primary objectives for the selected region")
        row = Mission(m["race"], m["kind"], m["low"], m["high"],
                      tuple(ordered), tuple(secondary), tuple(m["tags"]))
        budget = struct.unpack_from("<3I", self.difficulty[difficulty-1], 0x28)
        return select_objectives(key, difficulty, seed, row, optional, budget, m["mode"])
