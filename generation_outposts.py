"""Standalone initial outpost placement, HD2 build 25480438, operation 130."""
from collections import Counter

from generation_config import OUTPOST_MISSIONS
from generation_locations import Location, LocationFilter, Random, rotation, subregions
from generation_locations import retry_scale, retry_weights
from generation_mission_rules import LEGACY_MODIFIERS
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


def _counts(fields, secondary=False, *, config=None):
    difficulty = fields["difficulty"]
    race = fields["race"]
    if (race not in (2, 3, 4) or fields["mission_kind"] not in OUTPOST_MISSIONS or
            type(difficulty) is not int or difficulty < 1):
        raise ValueError("Expected a supported outpost mission and difficulty")
    row = config.difficulty(difficulty) if config is not None else None
    if row is not None:
        offset = (0x84 if secondary else 0x34) + 0x10 * race
        counts = [row.u32(offset + i*4) for i in range(4)]
    else:
        if race != 3 or difficulty > len(_COUNTS):
            raise ValueError("Missing faction outpost quotas. Prepare the static mission rules")
        counts = list((_SECONDARY if secondary else _COUNTS)[difficulty-1])
    modifiers = getattr(config, "mission_modifiers", None) or LEGACY_MODIFIERS
    modifier = modifiers.get(fields["mission_kind"])
    if modifier and modifier.outposts != 1.:
        # +F7DA1E..+F7DB5C. Round the scaled combined count to
        # nearest, ties up. Cycle populated tiers, reserving the top
        # tier in the first pass. The objective minimum is applied later.
        total = sum(counts)
        extra = int(_f32(total * modifier.outposts) + .5) - total
        if extra < 0:
            raise ValueError("Unexpected outpost quota reduction")
        tiers = [i for i in range(4 if secondary else 3) if counts[i]]
        if extra and not tiers:
            raise ValueError("No eligible outpost tier for the mission multiplier")
        for i in range(extra):
            counts[tiers[i % len(tiers)]] += 1
    if not secondary and _FOUR_REQUIRED.intersection(fields["objective_ids"]):
        counts[0] += max(0, 4 - sum(counts))
    return counts


def _choices(group, allowed):
    """+F7F014. Preserve catalogue order and original indices after filtering."""
    result = {tier: [] for tier in range(1, 5)}
    for category, row in enumerate(group.array(0x28, 0x18)):
        for index, v in enumerate(row.array(8, 0x1c8)):
            if not allowed(v):
                continue
            # +F7F153..+F7F15C. All build 25480438 outpost variants have
            # one flag each. A mode can mix variants from several flags.
            subregion, = subregions(v)
            flag_weight = allowed.weights[subregion]
            weight = _f32(_f32(v.f32(0x68) * flag_weight) / flag_weight)
            if weight > 0:
                result[v.u8(0x15e)].append((subregion, (category, index, v.u64(8), weight)))
    return result


def _outpost_flags(rng, minima, taken):
    # +F7EE06..+F7EFF0. The first pick spans all flags with a positive
    # minimum. Until all are met, draw a single remaining flag per pick.
    pending = [flag for flag, quota in minima.items() if taken[flag] < quota]
    if not pending:
        return set(minima)
    if not taken:
        return set(pending)
    return {pending[rng.index(len(pending))]}


def _generate(config, fields, seed, secondary):
    if fields["mission_kind"] in (2, 3):
        return []
    counts = _counts(fields, secondary, config=config)
    params = config.parameters(fields)
    settings, = config.records("generation_settings")
    allowed = LocationFilter(config, fields)
    minima = {flag: settings.u32(0xa4 + (flag-1)*16) for flag in allowed.weights}
    taken = Counter()
    choices = _choices(config.locations[_GROUP], allowed)
    rng = Random(seed, "generate_outpost_locations")
    result = []
    center = params["world"] / 2
    scale = retry_scale(fields["mission_seed"], seed)
    for tier in range(4, 0, -1):
        if not counts[tier - 1]:
            continue
        for _ in range(counts[tier - 1]):
            # +F7FEA8 rebuilds the whole candidate list, allowing repeat picks.
            flags = _outpost_flags(rng, minima, taken)
            options = [candidate for flag, candidate in choices[tier] if flag in flags]
            if not options:
                break
            pool = retry_weights(options, config.stamps, scale)
            category, index, stamp_id, _weight = rng.weighted(pool, lambda c: c[3])
            subregion = next(flag for flag, option in choices[tier] if option[:2] == (category, index))
            taken[subregion] += 1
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
