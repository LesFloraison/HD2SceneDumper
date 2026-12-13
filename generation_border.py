"""Map-border placeholders and the ordinary cyborg zone pass, build 25480438."""
import numpy as np

from generation_clusters import variant
from generation_locations import Location, Random
from generation_math import F
from generation_passes import pass_seed


def border_locations(config, fields, seed):
    """Op 133, +F77F30. The spacing test includes only new border points."""
    rng = Random(seed, "generate_map_border")
    flags = config.region(fields).u8(0x58)
    if not flags & 1:
        return [], rng.state
    if not flags & 2:
        raise ValueError("Ocean-clipped borders require an ocean direction")
    world = F(config.parameters(fields)["world"])
    lo, hi = world*F(.1), world*F(.9)
    group = 0xb99821b3 if 0xb99821b3 in config.locations else 0
    result = []
    for axis, fixed in ((0, lo), (1, lo), (0, hi), (1, hi)):
        # +C1F23F sets distance 100 and counts [1,2]. At +F780DA the
        # difference is the dividend, the random high word is the divisor.
        count = 1 + (2-1) % (rng.draw() >> 32)
        for _ in range(1024):
            # Both draws advance even for the coordinate fixed by the edge.
            value = (F(rng.fraction()), F(rng.fraction()))[axis] * world
            value = min(hi, max(lo, value))
            x, y = (value, fixed) if axis == 0 else (fixed, value)
            if any(np.sqrt((x-F(p.x))**2 + (y-F(p.y))**2) < F(100) for p in result):
                continue
            result.append(Location(group, 255, 255, float(x), float(y), 0, 1, 8, 0, 0.))
            count -= 1
            if not count:
                break
    return result, rng.state


def paint_faction_zone(config, fields, seed, locations):
    """Op 40. Verify that the selected templates request no zone changes."""
    if fields["mission_mode"] != "0x0b2bbb282ac9bfda":
        raise ValueError("Only the add_cyborg_zone branch is supported")
    state = pass_seed(seed, "add_cyborg_zone")
    if config.region(fields).u8(0x684) & 1:
        return state
    groups = {r.u32(0): r.array(8, 0x1e8) for r in config.records("satellite_groups")}
    for loc in locations:
        if loc.variant == 255 or loc.category == 255:
            continue
        v = groups[loc.group][loc.variant] if loc.group in groups else variant(config, loc)
        # +F39641 returns immediately for a null override. Extra overrides
        # additionally filter by subregion when the byte at +0x0d is nonzero.
        if v.u32(0x138) or any(row.u32(0) and row.u8(13) in (0, loc.subregion)
                              for row in v.array(0x1a8, 16)):
            raise ValueError(f"Unsupported zone override on stamp {loc.stamp_id:016x}")
    return state
