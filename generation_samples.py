"""Sample marker allocation for normal Automaton missions, build 25480438."""
from pathlib import Path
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
_RESEARCH = "content/env_super_earth/samples/research_"
_RESEARCH_MARKER = id_string64(_RESEARCH+"sample_marker_common_01")
_CYCLE = tuple((kind, id_string64(_RESEARCH+name+"_sample_01"))
               for kind, name in ((1, "bio"), (4, "tech"), (5, "artifact")))
_MARKERS = {
    id_string64(_SAMPLES+"markers/sample_"+name+"_marker"): (kind, id_string64(_SAMPLES+path))
    for name, kind, path in (
        ("bio", 1, "bio_sample_01/bio_sample_01"),
        ("legendarium", 2, "legendarium_sample_01/legendarium_sample_01"),
        ("uranium", 3, "super_uranium/super_uranium_sample_01"),
        ("oil", 6, "crystalized_e710_sample_01/crystalized_e710_sample_01"),
        ("spice", 7, "blacksaffron_sample_01/blacksaffron_sample_01"),
    )
}
# Both marker .units declare type "tech", including the rare-named resource.
for _rarity in ("common", "rare"):
    _MARKERS[id_string64(_CYBORG+"marker_"+_rarity+"_01")] = (4, id_string64(_CYBORG+"01"))
SAMPLE_MARKERS = frozenset(_MARKERS) | {_RESEARCH_MARKER}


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


def allocate_samples(candidates, difficulty, seed, entities=None):
    """Yield (item resource, source marker) from the accepted level seed.

    Input is direct units followed by prefab units, restricted to SAMPLE_MARKERS.
    The supported planet has both type filters set to 9 (unrestricted).
    """
    if not 1 <= difficulty <= 10:
        raise ValueError("Expected a difficulty from 1 to 10")
    pools = {}
    # Stable sort keeps the direct markers before prefabs for each level.
    for index, unit in enumerate(sorted(candidates, key=_level)):
        key = int(unit["hash"], 16)
        kind, resource = _CYCLE[index % 3] if key == _RESEARCH_MARKER else _MARKERS[key]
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
