"""Forward location selection, game build 25480438. Inputs are unplaced assets."""
from dataclasses import dataclass
import math
import struct

from generation_config import LAYOUT_MISSIONS
from generation_passes import pass_seed
from generation_math import stamp_radius
from mission_objectives import _MISSIONS, _advance, _f32 as f, _fraction
from stingray_hash import id_string64


@dataclass
class Location:
    group: int
    category: int
    variant: int
    x: float
    y: float
    kind: int
    subregion: int
    flags: int
    stamp_id: int
    angle: float
    objective: int = 0
    layer: int = 0
    z: float = 0.
    exploration_tag: int = 0


class Random:
    def __init__(self, seed, name):
        self.state = pass_seed(seed, name)

    def draw(self):
        self.state = _advance(self.state)
        return self.state

    def fraction(self):
        return _fraction(self.draw())

    def index(self, size):
        return (self.draw() >> 32) % size

    def weighted(self, items, weight):
        total = 0.
        bounds = []
        for item in items:
            total = f(total + weight(item))
            bounds.append(total)
        if total <= 0:
            raise ValueError("Empty weighted selection")
        threshold = f(self.fraction() * total)
        return next(item for item, end in zip(items, bounds) if end >= threshold)

    def point(self, world, inset):
        width = f(world - f(inset + inset))
        return tuple(f(inset + f(self.fraction() * width)) for _ in range(2))


def subregions(v):
    # +FBE7DA replaces element zero during setup.
    entries = tuple(row.u8(0) for row in v.array(0x198, 1))
    return (v.u8(0x190),) + entries[1:] if v.u8(0x190) else entries


def rotation(stamp, rng):
    # +F28AA0. Cardinal rotation increments the entire state without an MMIX step.
    mode = stamp.u8(0x60)
    pi = f(math.pi)
    if mode == 2:
        rng.state = (rng.state + 1) & 0xffffffffffffffff
        return (0., -pi/2, -pi, pi/2)[rng.state & 3]
    if 3 <= mode <= 6:
        return (-pi/2, -pi, pi/2, 0.)[mode - 3]
    return f(rng.fraction() * pi) * 2


def marker_hash(name, *, shared=False):
    folder = "obj_common" if shared else {
        "gen": "obj_common", "cy": "obj_cyborgs", "bug": "obj_bugs",
        "il": "obj_illuminate", "tut": "obj_common"}.get(name.split("_")[0])
    if not folder:
        raise ValueError(f"Unknown objective marker family for {name}")
    return id_string64(f"content/objectives/{folder}/entities/{name}/obj_marker_{name}")


def level_markers(data, stamp_id, markers):
    """Find direct objective instances in a raw .level and resolve their owning layer."""
    def u32(offset):
        return struct.unpack_from("<I", data, offset)[0]

    if (len(data) < 0x110 or u32(0) != 0x014a1a7f or
            struct.unpack_from("<Q", data, 0xf0)[0] != stamp_id):
        raise ValueError(f"Invalid .level for {stamp_id:016x}")
    offset = u32(0x84)
    if offset + 4 > len(data) or u32(4) * 96 > len(data) - 0x110:
        raise ValueError("Invalid level offsets")
    count = u32(offset)
    if offset + 4 + 12*count > len(data):
        raise ValueError("Truncated level layer list")
    layers = tuple(struct.iter_unpack("<3I", data[offset+4:offset+4+12*count]))
    for i in range(u32(4)):
        unit, = struct.unpack_from("<Q", data, 0x110 + 96*i)
        if unit in markers:
            layer = next((hash32 for hash32, start, end in layers if start <= i < end), None)
            if layer is None:
                raise ValueError(f"Marker at unit {i} has no owning layer")
            yield markers[unit], layer


def allowed_map(settings, race, planet_type, variant):
    if not variant.u8(0xe8) & (1 << (race - 2)):
        return False
    if planet_type > 16:
        return True
    bit = (0, 2, 1, 2, 3, 4, 5, 8, 6, 7, 9, 10, 11, 12, 13, 14, 15)[planet_type]
    return bool(settings[variant.u8(0xe9)] & (1 << bit))


def location_weights(config, fields):
    """Return the active LocationFlag weights of the selected generation mode."""
    mode = config.mode_settings(fields)
    weights = {i+1: mode.f32(0xf0+4*i) for i in range(5)}
    if any(not math.isfinite(w) or w < 0 for w in weights.values()) or not any(weights.values()):
        raise ValueError("Invalid location subregion weights")
    return {flag: weight for flag, weight in weights.items() if weight > 0}


def mode_flags(mode):
    """+F71D00. The four optional mode flags are terminated by zero."""
    flags = set()
    for offset in range(0xc, 0x1c, 4):
        key = mode.u32(offset)
        if not key:
            break
        flags.add(key)
    return flags


class LocationFilter:
    """Shared planet and mode constraints for every authored location family."""

    def __init__(self, config, fields):
        self.fields = fields
        self.planet = config.planet(fields["planet_settings"])
        self.planet_type = self.planet.u32(0x2d0)
        self.weights = location_weights(config, fields)
        self.enabled = mode_flags(config.mode_settings(fields))
        settings, = config.records("generation_settings")
        self.maps = {r.u8(0): r.u16(2) for r in settings.array(0x180, 4)}
        self.filters = {r.u32(0): r for r in settings.array(0x170, 56)}

    def on_map(self, v):
        return allowed_map(self.maps, self.fields["race"], self.planet_type, v)

    def eligible(self, v):
        return eligible(v, self.fields, self.filters, self.enabled, self.weights, planet=self.planet)

    def __call__(self, v):
        return self.on_map(v) and self.eligible(v)


def eligible(v, fields, filters, enabled_flags, region=1, *, planet=None):
    # +F292B0. An unspecified endpoint is the 4-bit sentinel 15.
    lo, hi = (v.u16(0x60) >> 2) & 15, (v.u16(0x60) >> 6) & 15
    if ((lo < 15 and fields["difficulty"] < lo) or
            (hi < 15 and fields["difficulty"] > hi) or v.u16(0x160) & 8):
        return False
    rule = filters.get(v.u32(0x70), v.inline(0x70, 0x38))
    all_of, any_of, none_of = ({r.u32(0) for r in rule.array(offset, 4)} for offset in (8, 24, 40))
    if (all_of - enabled_flags or (any_of and not any_of & enabled_flags)
            or none_of & enabled_flags):
        return False
    tags = {x.u8(0) for x in v.array(0xc0, 1)}
    if tags and not tags.intersection(fields["mission_tags"]):
        return False
    # +F294E0..+F29674. The two planet filters are distinct from mission
    # tags. The wildcard 9 applies only to the second planet list.
    if v.u32(0xb8) or v.u32(0xd4):
        if planet is None:
            raise ValueError("Planet data required for this location filter")
        if v.u32(0xb8) and not {r.u8(0) for r in v.array(0xb0, 1)}.intersection(
                r.u8(0) for r in planet.array(0x2d8, 1)):
            return False
        if v.u32(0xd4) and not any(r.u32(0) in (9, v.u32(0xd4)) for r in planet.array(0x328, 4)):
            return False
    if ((v.u32(0xd0) and v.u32(0xd0) not in fields["field_a9"]) or
            (v.u8(0xa8) and v.u8(0xa8) not in fields["field_ad"])):
        return False
    regions = (region,) if isinstance(region, int) else region
    return any(flag in regions for flag in subregions(v))


def _category(config, fields, oid):
    category = config.objective_kind(fields["mission_id"], oid)
    if category is not None:
        return category
    # The compact mission projection keeps the primary at the start of
    # main, followed by its steps. A repeated primary is still a primary.
    mission = _MISSIONS.get(fields["mission_id"])
    if mission is None:
        raise ValueError("Missing mission rules for objective placement")
    for i, candidate in enumerate(mission.main):
        if candidate.id == oid:
            return 1 if i else 0
    return 2


def _assign_regions(rng, settings, weights, categories, options):
    """+F8F9C0. Reserve primary or step objectives in shuffled region order."""
    regions = [1, 2, 3, 4, 5]
    for i in range(4, 0, -1):
        j = rng.index(len(regions))
        regions[i], regions[j] = regions[j], regions[i]
    assigned = {}
    for flag in regions:
        if flag not in weights:
            continue
        for _ in range(settings.u32(0xa0+16*(flag-1))):
            candidates = [i for i, category in enumerate(categories)
                          if category <= 1 and i not in assigned and flag in options[i]]
            if not candidates:
                break
            single = [i for i in candidates if len(options[i]) == 1]
            pool = single or candidates
            assigned[pool[rng.index(len(pool))]] = flag
    return assigned


class Catalogue:
    """Objective and extraction templates filtered for a planet and mission."""

    def __init__(self, config, fields, levels=None):
        self.config, self.fields = config, fields
        self.groups = config.records("location_groups")
        self.params = config.parameters(fields)
        if fields["mission_kind"] not in LAYOUT_MISSIONS or self.params["map_type"] not in (0, 1, 2, 3):
            raise ValueError("Unsupported location pipeline")
        settings, = config.records("generation_settings")
        self.settings = settings
        allowed = LocationFilter(config, fields)
        self.weights = allowed.weights
        objectives = fields["objective_ids"]
        # A faction-specific objective may own a common marker (e.g. the
        # Illuminate black box). Match the actual unit in the unplaced level.
        markers = {marker_hash(config.objective_name(oid), shared=shared): oid
                   for oid in objectives for shared in (False, True)}
        self.categories = [_category(config, fields, oid) for oid in objectives]
        self.variants, self.valid = {}, set()
        self.candidates = {oid: [] for oid in objectives}
        levels = levels or config.directory.parent / "levels"
        omitted = set()
        for i, g in enumerate(self.groups):
            for j, cat in enumerate(g.array(0x28, 24)):
                for k, v in enumerate(cat.array(8, 456)):
                    if not allowed.on_map(v):
                        omitted.add(v.u64(8))
                        continue
                    key = i, j, k
                    self.variants[key] = v
                    sid = v.u64(8)
                    found = list(level_markers((levels / f"{sid:016x}").read_bytes(), sid, markers))
                    for oid, layer in found:
                        self.candidates[oid].append((key, layer))
                    if found or g.u32(0) == 0x6791752a:
                        if allowed.eligible(v):
                            self.valid.add(key)
        # A known marker can be restricted to another planet. Its absence
        # here means no placement and no draw. An unknown marker is an error.
        missing = {oid for oid in objectives if not self.candidates[oid]}
        for oid in missing.copy():
            unplaced = config.objective_unplaced(oid)
            if unplaced is None:
                unplaced = config.objective_name(oid) in ("cy_destroy_spawners", "bug_destroy_spawners")
            if unplaced:
                missing.remove(oid)
        for sid in sorted(omitted):
            if not missing:
                break
            data = (levels / f"{sid:016x}").read_bytes()
            missing.difference_update(oid for oid, _ in level_markers(data, sid, markers))
        if missing:
            raise ValueError(f"No level marker for objective {min(missing):08x}")
        self.options = []
        for oid in objectives:
            self.options.append({flag for key, _ in self.candidates[oid] if key in self.valid
                                 for flag in subregions(self.variants[key])})

    def weight(self, candidate):
        return self.variants[candidate[0]].f32(0x68)

    def place(self, seed):
        result, states = [], {}
        # +C1B006 uses a 900 m inset for ops 22, 6 and 23. The Horde
        # branch at +C1B724 schedules only op 22 with a 100 m inset.
        horde = self.fields["mission_kind"] == 2
        world, boundary = self.params["world"], 100. if horde else 900.
        rng = Random(seed, "place_the_objective_missions")
        assigned = _assign_regions(rng, self.settings, self.weights, self.categories, self.options)
        for slot, oid in enumerate(self.fields["objective_ids"]):
            choices = []
            for key, layer in self.candidates[oid]:
                if key not in self.valid:
                    continue
                if slot in assigned and assigned[slot] not in subregions(self.variants[key]):
                    continue
                i, j, k = key
                count = sum((t.group, t.category, t.variant) == (self.groups[i].u32(0), j, k)
                            for t in result)
                if count < self.variants[key].u8(0x15c):
                    choices.append((key, layer))
            # +F8FDD3 advances to the next objective without a random draw
            # when no compatible location exists (e.g. hive-only templates).
            if not choices:
                continue
            key, layer = rng.weighted(choices, self.weight)
            i, j, k = key
            v = self.variants[key]
            stamp = self.config.stamps[v.u64(8)]
            x, y = rng.point(world, f(boundary + stamp_radius(stamp)))
            flag = rng.weighted([r for r in subregions(v) if r in self.weights], self.weights.__getitem__)
            angle = rotation(stamp, rng)
            category = self.categories[slot]
            kind = 7 if category == 0 else 9 if category == 4 else 8
            result.append(Location(self.groups[i].u32(0), j, k, x, y, kind,
                                   flag, 65, v.u64(8), angle, oid, layer))
        states[22] = rng.state
        if self.fields["mission_kind"] == 3:
            # +C1C834..+C1CAC5 goes directly from objective placement
            # (900 m inset) to clustering, without a pre-spread freeze.
            if not result:
                raise ValueError("Missing kind 3 mission location")
            return result, states
        if horde:
            if len(result) != 1:
                raise ValueError("Expected a single Horde objective")
            # +C1B8F1 freezes before clustering. +F7A367..+F7A39C puts a
            # single location in a single cluster at the centre of the map.
            result[0].flags |= 2
            result[0].x = result[0].y = world * .5
            return result, states
        rng = Random(seed, "generate_force_locations")
        for loc in result.copy():
            source = self.config.locations[loc.group].array(0x28, 24)[loc.category]
            variant = source.array(8, 456)[loc.variant]
            group = variant.u32(0x128)
            if group:
                target = self.config.locations[group].array(0x28, 24)[0].array(8, 456)
                if len(target) != 1 or variant.u32(0x12c) != 1 or variant.u32(0x130) != 1:
                    raise ValueError("Unsupported linked placement count")
                sid = target[0].u64(8)
                stamp = self.config.stamps[sid]
                x, y = rng.point(world, f(boundary + stamp_radius(stamp)))
                flag = rng.weighted([r for r in subregions(target[0]) if r in self.weights],
                                    self.weights.__getitem__)
                result.append(Location(group, 0, 0, x, y, 7, flag, 1, sid, rotation(stamp, rng)))
        states[6] = rng.state
        rng = Random(seed, "generate_extraction_locations")
        group = 0x6791752a
        choices = [(j, k, v.u64(8), v.f32(0x68)) for (i, j, k), v in self.variants.items()
                   if self.groups[i].u32(0) == group and (i, j, k) in self.valid]
        choices = retry_weights(choices, self.config.stamps, retry_scale(self.fields["mission_seed"], seed))
        rng.index(1)  # min == max == 1
        j, k, sid, _ = rng.weighted(choices, lambda choice: choice[3])
        x, y = rng.point(world, boundary)
        v = self.config.locations[group].array(0x28, 24)[j].array(8, 456)[k]
        flag, = subregions(v)
        result.append(Location(group, j, k, x, y, 6, flag, 1, sid, 0.))
        states[23] = rng.state
        return result, states


def initial_locations(config, fields, seed):
    from generation_outposts import outposts
    locations, _ = Catalogue(config, fields).place(seed)
    if fields["mission_kind"] == 2:
        return locations
    return locations + outposts(config, fields, seed, locations)


def retry_scale(initial, seed):
    from generation_passes import retry_seed

    # +F7F3BA. After ten retries the attenuation stops changing.
    for attempt in range(10):
        if initial == seed:
            base = f(1. - f(attempt * f(.1)))
            return f(base + f(f(1. - base) * f(.01)))
        initial = retry_seed(initial)
    return f(.01)


def retry_weights(pool, stamps, scale):
    if len(pool) < 2 or scale == 1.:
        return pool
    # +FBE740 fills the runtime field at +D8 with a computed radius.
    radii = [float(stamp_radius(stamps[sid])) for _, _, sid, _ in pool]
    low, high = min(radii), max(radii)
    if high == low:
        return pool
    result = []
    for (category, index, stamp_id, weight), radius in zip(pool, radii):
        t = f(f(radius - low) / f(high - low))
        factor = f(f(1. - t) + f(t * scale))
        result.append((category, index, stamp_id, f(weight * factor)))
    return result
