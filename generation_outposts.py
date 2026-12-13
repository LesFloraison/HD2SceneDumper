"""Standalone initial outpost placement, HD2 build 25480438, operation 130."""
from generation_locations import Location, Random, allowed_map, eligible, rotation, subregions
from generation_locations import retry_scale, retry_weights
from mission_objectives import _f32


_GROUP = 0x495D456D
# +F7EB5A. Difficulty rows have stride 0x330, four counts per faction
# at +0x34 + 0x10 * race. Values below cover race 3, ordinary missions.
_COUNTS = (
    (0, 0, 0, 0), (4, 0, 0, 0), (2, 2, 0, 0), (2, 1, 1, 0), (2, 1, 1, 0),
    (1, 2, 1, 0), (1, 2, 1, 0), (1, 1, 2, 0), (0, 2, 2, 0), (0, 1, 2, 1),
)
# Second invocation uses difficulty row +0x84 + 0x10 * race.
_SECONDARY = (
    (0, 0, 0, 0), (2, 0, 0, 0), (4, 1, 0, 0), (3, 2, 0, 0), (3, 2, 1, 0),
    (3, 2, 1, 0), (3, 2, 1, 0), (3, 2, 1, 0), (2, 2, 2, 0), (3, 2, 1, 0),
)
_FOUR_REQUIRED = {0xCB37DE71, 0xE4D3D6FA, 0x92944663}


def _counts(fields, secondary=False):
    difficulty = fields["difficulty"]
    if (fields["race"] != 3 or fields["mission_kind"] != 1 or
            not 1 <= difficulty <= len(_COUNTS)):
        raise ValueError("Only ordinary race 3 outpost counts are implemented")
    if secondary:
        return list(_SECONDARY[difficulty - 1])
    counts = list(_COUNTS[difficulty - 1])
    if _FOUR_REQUIRED.intersection(fields["objective_ids"]):
        counts[0] += max(0, 4 - sum(counts))
    return counts


def _choices(group, fields, settings, planet_type, subregion, flag_weight):
    """+F7F014. Preserve catalogue order and original indices after filtering."""
    maps = {r.u8(0): r.u16(2) for r in settings.array(0x180, 4)}
    filters = {r.u32(0): r for r in settings.array(0x170, 0x38)}
    result = {tier: [] for tier in range(1, 5)}
    for category, row in enumerate(group.array(0x28, 0x18)):
        for index, v in enumerate(row.array(8, 0x1c8)):
            if (not allowed_map(maps, fields["race"], planet_type, v)
                    or not eligible(v, fields, filters, set(), subregion)):
                continue
            if subregions(v) != (subregion,):
                raise ValueError("Unsupported outpost flag mix")
            # +F7F153..+F7F15C. Only one active LocationFlag on this map.
            weight = _f32(_f32(v.f32(0x68) * flag_weight) / flag_weight)
            if weight > 0:
                result[v.u8(0x15e)].append((category, index, v.u64(8), weight))
    return result


def _generate(config, fields, seed, secondary):
    counts = _counts(fields, secondary)
    params = config.parameters(fields)
    mode = config.mode_settings(fields)
    settings, = config.records("generation_settings")
    active = [(i + 1, mode.f32(0xf0 + i * 4)) for i in range(5) if mode.f32(0xf0 + i * 4) > 0]
    if params["map_type"] != 0 or len(active) != 1:
        raise ValueError("Expected an ordinary map with one active outpost subregion")
    subregion, weight = active[0]
    if settings.u32(0xa4 + (subregion - 1) * 0x10) != 1:
        raise ValueError("Unsupported minimum outposts per subregion")
    planet_type = config.planet(fields["planet_settings"]).u32(0x2d0)
    choices = _choices(config.locations[_GROUP], fields, settings, planet_type,
                       subregion, weight)
    rng = Random(seed, "generate_outpost_locations")
    result = []
    center = params["world"] / 2
    scale = retry_scale(fields["mission_seed"], seed)
    for tier in range(4, 0, -1):
        if not counts[tier - 1]:
            continue
        pool = retry_weights(choices[tier], config.stamps, scale)
        for _ in range(counts[tier - 1]):
            # +F7FEA8 rebuilds the whole candidate list, allowing repeat picks.
            category, index, stamp_id, _weight = rng.weighted(pool, lambda c: c[3])
            angle = rotation(config.stamps[stamp_id], rng) if stamp_id and not secondary else 0.
            result.append(Location(_GROUP, category, index, center, center, 3, subregion,
                                   0x40, stamp_id, angle))
    return result


def outposts(config, fields, seed, locations):
    """Return new locations before the first spread, leaving existing locations intact."""
    return _generate(config, fields, seed, False)


def secondary_outposts(config, fields, seed):
    """+F807C1 queues templates. SpreadLocations assigns the actual pose later."""
    return _generate(config, fields, seed, True)
