"""Sample marker allocation for ordinary missions, build 25480438."""
from pathlib import Path
import math
import struct

from mission_objectives import _advance
from stingray_hash import id_string64


# generated_entities.dl_bin, LDLD 7f05d34e. All 19 templates have these
# same three records: marker types, minima, maxima and allocation mode.
_QUOTAS = (
    ((1, 4, 5), (12, 14, 17, 20, 25, 30, 35, 40, 40, 40),
                (15, 17, 22, 25, 30, 35, 40, 40, 40, 40), 0),
    ((6, 7, 2), (0, 0, 0, 12, 15, 20, 25, 30, 35, 40),
                (0, 0, 0, 15, 20, 25, 30, 35, 40, 40), 1),
    ((3,),      (0, 0, 0, 0, 0, 2, 3, 5, 6, 7),
                (0, 0, 0, 0, 0, 3, 4, 5, 6, 7), 1),
)

_SAMPLES = "content/env_shared/assets/samples/"
_CYBORG = "content/env_cyborg/samples/automaton_sample_"
_BUG = "content/env_bugs/assets/samples/bug_sample_"
_MINERAL = "content/env_shared_desert/assets/samples/mineral_sample_"
_RESEARCH = "content/env_super_earth/samples/research_"
_RARITIES = ("common", "rare")
_RESEARCH_MARKERS = frozenset(id_string64(_RESEARCH+"sample_marker_"+r+"_01") for r in _RARITIES)
_CYCLE = tuple((kind, id_string64(_RESEARCH+name+"_sample_01"))
               for kind, name in ((1, "bio"), (4, "tech"), (5, "artifact")))
# +AD2AEB..+AD2B1F uses entity templates distinct from their visual models.
_RESEARCH_ENTITIES = {model: key for (_, model), key in zip(
    _CYCLE, (0x4932cbf33cd47ef9, 0x92bcc263e751bd45, 0x4c63119f69165321))}
_MARKERS = {
    id_string64(_SAMPLES+"markers/sample_"+name+"_marker"): (kind, id_string64(_SAMPLES+path))
    for name, kind, path in (
        ("bio", 1, "bio_sample_01/bio_sample_01"),
        ("legendarium", 2, "legendarium_sample_01/legendarium_sample_01"),
        ("uranium", 3, "super_uranium/super_uranium_sample_01"),
        ("tech", 4, "tech_sample_01/tech_sample_01"),
        ("artifact", 5, "artifact_sample_01/artifact_sample_01"),
        ("oil", 6, "crystalized_e710_sample_01/crystalized_e710_sample_01"),
        ("spice", 7, "blacksaffron_sample_01/blacksaffron_sample_01"),
    )
}
# The marker's type and faction come from the .unit metadata. Both
# rarities within each faction have the same type and visual reference.
_FACTIONS = {}
for _prefix, _race, _kind in ((_CYBORG, 3, 4), (_BUG, 2, 1)):
    for _rarity in _RARITIES:
        _marker = id_string64(_prefix+"marker_"+_rarity+"_01")
        _MARKERS[_marker] = (_kind, id_string64(_prefix+"01"))
        _FACTIONS[_marker] = _race
_MARKERS[id_string64(_MINERAL+"marker_common_01")] = (1, id_string64(_MINERAL+"01"))
_MARKERS[id_string64("content/env_cyborg/samples/automaton_intel_sample_01_pickup")] = (
    4, id_string64("content/env_super_earth/samples/se_intel_sample_01"))
SAMPLE_MARKERS = frozenset(_MARKERS) | _RESEARCH_MARKERS


def _entity_table(path, type_id):
    # Each LDLD header repeats its u32 type ID. Starting with the third
    # header a u32 component ordinal precedes that ID.
    header = struct.Struct("<I4s5I")
    with Path(path).open("rb") as stream:
        index = 0
        while True:
            if index >= 2:
                stream.seek(4, 1)
            chunk = stream.read(header.size)
            if len(chunk) != header.size:
                raise ValueError(f"Missing entity type {type_id:#x}")
            tag, magic, version, key, size, wide, reserved = header.unpack(chunk)
            if (magic != b"LDLD" or version != 1 or tag != key or not size
                    or wide != 1 or reserved):
                raise ValueError("Invalid generated_entities header")
            if tag == type_id:
                return stream.read(size)
            stream.seek(size, 1)
            index += 1


def read_sample_quotas(path):
    """Read the common allocation rules from all 19 static templates."""
    data = _entity_table(path, 0x7f05d34e)
    if len(data) != 0x7548:
        raise ValueError("Unexpected sample table size")
    indices = [i for key, i in struct.iter_unpack("<QQ", data[:0x260]) if key]
    if sorted(indices) != list(range(19)):
        raise ValueError("Incomplete sample template index")
    templates = set()
    for index in indices:
        start = 0x260 + index*0x60c + 0x168
        groups = []
        for group in range(8):
            values = struct.unpack_from("<37I", data, start + group*0x94)
            mode = values[36]
            if mode == 2:
                break
            kinds = tuple(v for v in values[:16] if v)
            low, high = values[16:26], values[26:36]
            if mode > 1 or not kinds or any(a > b for a, b in zip(low, high)):
                raise ValueError("Invalid sample quota group")
            groups.append((kinds, low, high, mode))
        templates.add(tuple(groups))
    if len(templates) != 1 or () in templates:
        raise ValueError("Expected common sample quotas across entity templates")
    return templates.pop()


def _level(unit):
    return unit["level"]-1 if unit["level"] else unit["stamp_index"]


def sample_visuals(entities, resources):
    """Map selected samples to the visual model and independent world scale."""
    if not resources or not entities or not Path(entities).is_file():
        return {key: (key, 1.) for key in resources}
    data = _entity_table(entities, 0x4437574d)
    if len(data) != 0x45640:
        raise ValueError("Unexpected sample visual table size")
    indices = {key: i for key, i in struct.iter_unpack("<QQ", data[:0xd360]) if key}
    visuals = {}
    for key in resources:
        i = indices.get(_RESEARCH_ENTITIES.get(key, key))
        if i is None or i >= 1692:
            raise ValueError(f"Missing sample visual for {key:#x}")
        model, scale = struct.unpack_from("<Qf", data, 0xd360+0x88*i)
        if not model or not math.isfinite(scale) or scale <= 0:
            raise ValueError("Invalid sample visual or scale")
        visuals[key] = model, scale
    return visuals


def allocate_samples(candidates, difficulty, seed, entities=None, *, race=None, sample_kinds=(9,)):
    """Yield (item resource, source marker) from the accepted level seed.

    Input is direct units followed by prefab units, restricted to SAMPLE_MARKERS.
    Planet settings +0x328 supply the type filters. Type 9 is unrestricted.
    """
    if not 1 <= difficulty <= 10:
        raise ValueError("Expected a difficulty from 1 to 10")
    pools = {}
    # Stable sort keeps the direct markers before prefabs for each level.
    index = 0
    for unit in sorted(candidates, key=_level):
        key = int(unit["hash"], 16)
        # +AD28C4 rejects a mismatched faction before +AD2ACB assigns
        # cyclic research types. +79CE63 filters the assembled list later.
        if key in _FACTIONS and race is not None and race != _FACTIONS[key]:
            continue
        kind, resource = _CYCLE[index % 3] if key in _RESEARCH_MARKERS else _MARKERS[key]
        index += 1
        if (9 not in sample_kinds and kind not in sample_kinds and
                key not in _RESEARCH_MARKERS and key not in _FACTIONS):
            continue
        pools.setdefault(_level(unit), []).append((kind, resource, unit))

    def rand(count):
        nonlocal seed
        seed = _advance(seed)
        return (seed >> 32) % count

    # +79cca0, +79fd60. Only varying quotas consume a draw. Shuffle with
    # a constant bound, then remove by swapping with the last array element.
    quotas = read_sample_quotas(entities) if entities and Path(entities).is_file() else _QUOTAS
    for kinds, minima, maxima, mode in quotas:
        low, high = minima[difficulty-1], maxima[difficulty-1]
        quota = low + (rand(high-low+1) if high > low else 0)
        levels = [pool for pool in pools.values() if any(m[0] in kinds for m in pool)]
        for i in range(len(levels)-1):
            j = rand(len(levels))
            levels[i], levels[j] = levels[j], levels[i]
        cursor = 0
        for _ in range(quota):
            if not levels:
                break
            cursor = rand(len(levels)) if mode == 0 else cursor % len(levels)
            pool = levels[cursor]
            slot = next(i for i, m in enumerate(pool) if m[0] in kinds)
            _, resource, unit = pool[slot]
            yield resource, unit
            # The full mixed pool survives between rarity groups.
            pool[slot] = pool[-1]
            pool.pop()
            if not any(m[0] in kinds for m in pool):
                levels[cursor] = levels[-1]
                levels.pop()
            elif mode == 1:
                cursor += 1
