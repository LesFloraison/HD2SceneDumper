"""Forward selection of objectives on ordinary maps, HellForge build 25480438.

The compact candidate lists below are a projection of the mission, objective
and difficulty tables for the supported mission IDs, not preselected outputs.
See docs/generation_seed.md for offsets and assumptions.
"""
from dataclasses import dataclass
import struct

from stingray_hash import id_string64


def _advance(state):
    return (state * 0x5851F42D4C957F2D + 0x14057B7EF767814F) & 0xffffffffffffffff


def mission_seed(operation_seed: int, mission_index: int) -> int:
    """Three-mission operations with one kind draw for each later mission."""
    if type(mission_index) is not int or mission_index not in (0, 1, 2):
        raise ValueError("Only operation mission indices 0..2 have been checked")
    if type(operation_seed) is not int or not -(1 << 31) <= operation_seed < 1 << 32:
        raise ValueError("Expected a signed or unsigned 32-bit operation seed")
    state = operation_seed & 0xffffffff
    for _ in range(2 * mission_index + 1):
        state = _advance(state)
    return state >> 32


def _f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _fraction(state):
    return _f32(state >> 32) * 2.0**-32


def mission_roll(seed: int) -> int:
    """Selection float at 0x12D28E6, quantization at 0xFC2ED8."""
    return int(_f32(_fraction(_advance(seed)) * 255.0))


# Candidate order is significant. Ordinary maps (type 1) and difficulty 1..10
# only. For each objective use the lower of mission and objective slot caps.
@dataclass(frozen=True)
class Candidate:
    name: str
    maximum: int = 1
    start: int = 0
    weight: float = 1.0
    minimum_level: int = 1
    maximum_level: int = 11
    exclusion: int = 0
    fixed: bool = False

    @property
    def id(self):
        return id_string64(self.name) >> 32


_CY_OPTIONAL = (
    Candidate("cy_aa_emplacement", 4, weight=.5, minimum_level=4),
    Candidate("cy_mortar_emplacement", 4, minimum_level=4),
    Candidate("gen_samsite"),
    Candidate("cy_destroy_detector_tower", 4, minimum_level=4),
    Candidate("cy_destroy_stratagem_blocker", 4, minimum_level=4),
    Candidate("gen_seaf_gun", weight=.6),
    Candidate("gen_radar_station"),
    Candidate("cy_destroy_gunship", 4, minimum_level=5),
    Candidate("cy_hack_turrets", weight=.8, minimum_level=4),
    Candidate("cy_optional_extraction_zone"),
)
_BUG_OPTIONAL = (
    Candidate("bug_destroy_stalker_lair", 4, minimum_level=4),
    Candidate("bug_foggenerator", 4, minimum_level=2),
    Candidate("bug_shrieker_nest", 3, minimum_level=5),
    Candidate("gen_seaf_gun"),
    Candidate("gen_radar_station"),
)
_IL_OPTIONAL = (
    Candidate("il_disable_stratagem_scrambler"),
    Candidate("gen_seaf_gun"),
    Candidate("gen_samsite"),
    Candidate("gen_radar_station"),
    Candidate("il_optional_extraction_zone"),
)
_POD = Candidate("gen_find_escape_pod", 4)
_RESEARCH = Candidate("gen_destroy_research_station", 4)
_TRUTH = Candidate("gen_truth_transmitter", 4)
_CY_SECONDARY = (_TRUTH, _RESEARCH, _POD, Candidate("cy_shutdown_grinder", 4),
                 Candidate("cy_convoy_assault", weight=2, minimum_level=7))
_BUG_SECONDARY = (Candidate("bug_retrieve_larva"), _RESEARCH, _TRUTH, _POD,
                  Candidate("bug_hive_world_retrieve_se_equipment"),
                  Candidate("bug_hive_world_retrieve_se_equipment_briefcase"))
_STEAL_SECONDARY = (
    Candidate("cy_convoy_assault", minimum_level=7), _POD,
    Candidate("cy_assassinate_devastator", 4, maximum_level=2),
    Candidate("cy_destroy_ammo", 4), Candidate("cy_destroy_fuel", 4),
    Candidate("cy_destroy_communication", 4),
    Candidate("cy_assassinate_lt", 4, minimum_level=3, maximum_level=3),
)
_OPTIONAL = {2: _BUG_OPTIONAL, 3: _CY_OPTIONAL, 4: _IL_OPTIONAL}
_MODE = {2: 0x68C82F6B46E7F5DB, 3: 0x0B2BBB282AC9BFDA, 4: 0x003621037EC6FFEE}
_HORDE = 0x054C5FDE95A9EAEA


@dataclass(frozen=True)
class Mission:
    race: int
    kind: int
    minimum_level: int
    maximum_level: int
    main: tuple[Candidate, ...]
    secondary: tuple[Candidate, ...] = ()
    tags: tuple[int, ...] = (2, 1)


def _main(name, maximum=1, start=1):
    return Candidate(name, maximum, start)


_FLAG = (_main("gen_raise_flag", 3),)
_EVAC = (_main("gen_evacuate_civilians"), _main("gen_military_uplink", 2))
_IL_SECONDARY = (_RESEARCH, _POD)
# game.dll+3773420, stride 0x380. Keep the in-game difficulty interval for
# interpolation even where the upper endpoint exceeds our supported levels.
_MISSIONS = {
    0x6E079048: Mission(3, 2, 2, 10, (_main("cy_kill"),)),
    0xDDD086E1: Mission(3, 2, 2, 10, (_main("cy_transport_shuttle_theft_horde"),)),
    0xA41D64AC: Mission(3, 6, 1, 10, (_main("cy_destroy_spawners"),)),
    0xE7A328AC: Mission(3, 1, 3, 11, (_main("gen_prospecting_drill"), _main("gen_seismic_probe", 2)),
                        _CY_SECONDARY),
    0x2EB0A566: Mission(3, 1, 1, 11, (_main("cy_destroy_ammo", 2), _main("cy_destroy_fuel", 2)),
                        _CY_SECONDARY),
    0x867A4377: Mission(3, 1, 4, 11, _EVAC, _CY_SECONDARY),
    0xB1423C35: Mission(3, 1, 1, 11, _FLAG, _CY_SECONDARY),
    0x66973339: Mission(3, 1, 1, 11, (_main("cy_steal_coordinates"), _main("gen_prospecting_drill")),
                        _STEAL_SECONDARY),
    0x485A673C: Mission(3, 1, 1, 11, (_main("cy_steal_battery_cores"), _main("cy_steal_platinum")),
                        _STEAL_SECONDARY, (1, 2)),
    0x8EC2C315: Mission(2, 1, 3, 11, (_main("gen_icbm"), _main("gen_restore_power", start=0),
                                     _main("gen_retrieve_codes"), _main("gen_refueling_station", start=0)),
                        (_POD, _RESEARCH, _TRUTH)),
    0xC4E5F4E1: Mission(2, 1, 3, 11, (_main("gen_upload_data"), _main("gen_collect_data"),
                                     _main("gen_restore_power", start=0)), _BUG_SECONDARY),
    0x23CDB47A: Mission(2, 1, 4, 11, (_main("gen_oilpump", 2), _main("gen_oil_pickup")), _BUG_SECONDARY),
    0x11A97E22: Mission(2, 2, 2, 10, (_main("bug_kill"),)),
    0x8E5F365D: Mission(2, 1, 2, 11, (_main("bug_purge_hatchery", 3, 2),), _BUG_SECONDARY),
    0xB616AB38: Mission(2, 6, 1, 10, (_main("bug_destroy_spawners"),)),
    0x81B2E179: Mission(2, 1, 4, 5, (_main("bug_assassinate_striders", 2),), _BUG_SECONDARY),
    0x11670381: Mission(2, 1, 3, 11, _EVAC, _BUG_SECONDARY),
    0x0CA9FFC6: Mission(2, 1, 1, 11, _FLAG, _BUG_SECONDARY),
    0x18C5639C: Mission(2, 1, 1, 2, (_main("gen_refueling_station"),)),
    0x6E7FDB62: Mission(4, 1, 1, 11, (_main("gen_upload_data"), _main("gen_restore_power"),
                                     _main("gen_collect_data")), _IL_SECONDARY),
    0x33C4A88B: Mission(4, 1, 3, 11, (_main("gen_icbm"), _main("gen_refueling_station", start=0),
                                     _main("gen_retrieve_codes"), _main("gen_restore_power", start=0)),
                        _IL_SECONDARY),
    0x937B735F: Mission(4, 2, 5, 11, (_main("gen_horde_defend"),)),
}
OBJECTIVE_NAMES = {item.id: item.name for m in _MISSIONS.values()
                   for item in m.main + _OPTIONAL[m.race] + m.secondary}
# Difficulty rows +28/+2c/+30. Optional, secondary, upper limit for main+steps.
_BUDGETS = ((0, 0, 2), (1, 0, 2), (1, 1, 2), (2, 1, 3), (2, 1, 3),
            (3, 1, 3), (3, 1, 4), (4, 1, 4), (4, 1, 4), (4, 1, 5))


def _pick(weights, state):
    total = 0.0
    for weight in weights:
        total = _f32(total + _f32(weight))
    cut = _f32(_fraction(state) * total)
    cumulative = 0.0
    for i, weight in enumerate(weights):
        cumulative = _f32(cumulative + _f32(weight))
        if cumulative >= cut:
            return i
    raise ValueError("Empty or invalid weighted pool")


# Operation settings at +32FEF10, stride 0x490. Projected to difficulties
# 5..8, available planet map types {1, 2}, default enable flags. Kind order
# follows first encounter in the candidate list, not the quota table.
# (kind, weight, maximum selections, ordered mission IDs of equal weight)
_OPERATIONS = {
    0xA7508E58: (
        (1, 1., 2, (0xC8859069, 0xFC3E2092, 0x2EB0A566, 0x19E3E290, 0xE7A328AC,
                    0x867A4377, 0x78298D39, 0xFBEDADBB, 0x2EF80B86, 0xB1423C35,
                    0xB891BC91, 0x66973339, 0x485A673C, 0x2AE58458, 0x3742151C)),
        (2, .4, 1, (0x6E079048, 0xDDD086E1)),
        (6, .4, 1, (0xA41D64AC, 0x8B411340)),
    ),
    0x8C136427: (
        (1, 1., 2, (0x8EC2C315, 0x81B2E179, 0x8E5F365D, 0xC4E5F4E1, 0x23CDB47A,
                    0x9EFB40B4, 0x11670381, 0x0CA9FFC6, 0xF625A59B, 0xE31043D3,
                    0xF1A8DA3F)),
        (2, .4, 1, (0x11A97E22,)),
        (6, .4, 1, (0xB616AB38,)),
    ),
    0xA6B6B774: (
        (6, 1., 1, (0x55D4F6E4,)),
        (1, 1., 3, (0xC3D63B66, 0x9DE370F0, 0x890DA150, 0x33C4A88B, 0xD9D547BA, 0x6E7FDB62)),
        (2, 1., 1, (0x937B735F,)),
    ),
}
_LAST_DIFFICULTY = {0xFBEDADBB: 6, 0x81B2E179: 5, 0xE31043D3: 5}


def operation_mission_id(operation_settings_id, difficulty, operation_seed, mission_index):
    """Select a mission from the operation, including preceding choices."""
    if type(operation_settings_id) is not int or operation_settings_id not in _OPERATIONS:
        raise ValueError("Unsupported operation settings ID")
    if type(difficulty) is not int or not 5 <= difficulty <= 8:
        raise ValueError("Operation selection requires difficulty 5..8")
    mission_seed(operation_seed, mission_index)  # Validate before stepping.
    state = operation_seed & 0xffffffff
    kinds = _OPERATIONS[operation_settings_id]
    chosen = []
    counts = {kind: 0 for kind, *_ in kinds}
    for index in range(mission_index + 1):
        # +11E5100. Each supported operation requires a regular mission
        # first. At least two kinds remain for each subsequent choice.
        if index == 0:
            kind, _, _, candidates = next(row for row in kinds if row[0] == 1)
        else:
            pool = [row for row in kinds if counts[row[0]] < row[2]]
            state = _advance(state)
            kind, _, _, candidates = pool[_pick([row[1] for row in pool], state)]
        counts[kind] += 1
        state = _advance(state)
        # +11E6340. Unused candidates have the minimum use count in all
        # supported pools. Fork the draw from the wrapped sum of two u32s.
        eligible = [k for k in candidates if k not in chosen and
                    difficulty <= _LAST_DIFFICULTY.get(k, 8)]
        fork = _advance(((state >> 32) + operation_seed) & 0xffffffff)
        chosen.append(eligible[_pick([1.] * len(eligible), fork)])
    return chosen[-1]


def mission_fields(mission_id: int, difficulty: int, seed: int) -> dict:
    """Compute the row-dependent fields and ordered list without consulting a log."""
    if type(mission_id) is not int or mission_id not in _MISSIONS:
        raise ValueError(f"Unsupported ordinary-map mission id {mission_id!r}")
    if type(seed) is not int or not 0 <= seed <= 0xffffffff:
        raise ValueError("Expected a uint32 mission seed")
    row = _MISSIONS[mission_id]
    if type(difficulty) is not int or not row.minimum_level <= difficulty <= min(10, row.maximum_level):
        raise ValueError("Difficulty outside the supported mission interval")
    mode = _HORDE if row.kind == 2 else _MODE[row.race]
    return select_objectives(mission_id, difficulty, seed, row, _OPTIONAL[row.race],
                             _BUDGETS[difficulty - 1], mode)


def select_objectives(mission_id, difficulty, seed, row, optional_pool, budget, mode):
    """Consume the ordered candidate rows supplied by the selected build."""
    optional, secondary, cap = budget
    if row.kind == 2:
        optional = 0
    # +175708D. Interpolate a total, then roll extra main/step slots. All
    # supported main candidates have weight one. Keep the original row order.
    counts = {item: item.start for item in row.main if not item.fixed}
    lo = sum(counts.values())
    hi = sum(item.maximum for item in counts)
    span = row.maximum_level - row.minimum_level
    t = _f32((difficulty - row.minimum_level) / span) if span else 0.
    target = _f32(_f32(_f32(1 - t) * lo) + _f32(t * hi))
    state = seed
    for _ in range(min(cap, int(target + 0.5)) - lo):
        pool = [item for item in counts if counts[item] < item.maximum]
        state = _advance(state)
        counts[pool[_pick([item.weight for item in pool], state)]] += 1
    # +1757370 writes preallocated objectives in their original slot order,
    # including steps that precede the main objective and fixed class 4.
    ids = [item.id for item in row.main for _ in range(counts.get(item, item.start))]
    # +1757870. Class 3 precedes class 2. Capped entries are removed by
    # swapping in the last active element, which changes subsequent rolls.
    for entries, amount in ((optional_pool, optional), (row.secondary, secondary)):
        pool = [item for item in entries if item.minimum_level <= difficulty <= item.maximum_level]
        excluded = 0
        for _ in range(amount):
            if excluded:
                i = 0
                while i < len(pool):
                    if pool[i].exclusion & excluded:
                        pool[i] = pool[-1]
                        pool.pop()
                    else:
                        i += 1
            if not pool:
                break
            state = _advance(state)
            index = _pick([item.weight for item in pool], state)
            item = pool[index]
            ids.append(item.id)
            excluded |= item.exclusion
            if ids.count(item.id) >= item.maximum:
                pool[index] = pool[-1]
                pool.pop()
    return dict(mission_id=mission_id, mission_kind=row.kind, mission_mode=f"0x{mode:016x}",
                race=row.race, objective_ids=ids, mission_tags=list(row.tags))
