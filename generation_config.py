"""Standalone HD2 build 25480438 DataLibrary tables. See docs/standalone_config.md."""
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
import re
import struct

from generation_mission_rules import LEGACY_MODIFIERS, MISSION_MODIFIERS_SHA256, STRUCTURED_DISTANCES_SHA256
from stingray_hash import id_string64


_RESOURCE_TYPES = {id_string64(name): name for name in
                   ("level", "prefab", "unit", "speedtree", "material", "texture", "particles")}

OUTPOST_MISSIONS = (1, 6, 7, 8)
COMPONENT_MISSIONS = (2, 3)
LAYOUT_MISSIONS = (*OUTPOST_MISSIONS, *COMPONENT_MISSIONS)


def dl_hash(name):
    """DataLibrary type names use a different hash from Stingray assets."""
    value = 5381
    for byte in name.encode("utf-8"):
        value = (value * 33 + byte) & 0xffffffff
    return (value - 5381) & 0xffffffff


_NAMES = {dl_hash(name): name for name in (
    "LevelGenerationSettings", "LevelGenerationPlanetData", "LevelGenerationRegion",
    "GenerationRegionGroup", "GenerationRegionSettings", "GenerationRegionVariantSettings",
    "GenerationRegionVariantList", "SubRegionSettings", "SubRegionSettingsOverride",
    "LevelGenerationLocation", "LevelGenerationLocationGroup", "LocationStampInfo",
    "LevelGenerationSatelliteGroup", "LevelGenerationSatellite", "StampGroup",
    "StampInfo", "Stamp", "StampCircle", "StampRectangle", "StampEntry", "StampSpline",
    "StampExtension", "StampProxy", "StampHashMap", "StampHashEntry",
    "RouteSettings", "ScenarioSettings", "PlanetRegionSettings",
    "ZoneSettings", "TerritoryCell", "TerritoryEdge", "SavedPlanetTerritoryGraph",
    "SolarSystemObjectTypes", "SolarSystemSettings", "EnvironmentSettings",
    "PackageLayerTagIndirection", "PlanetOverrideSettings", "SkySettings", "WeatherSettings", "WeatherColorSets",
    "DestructionSettings", "DestructionTemplates", "DestructionHashMap",
)}
_NULL = 0xffffffffffffffff
_HEADER = struct.Struct("<4s5I")


@dataclass(frozen=True)
class DLRecord:
    """A bounded view within one LDLD body. Every offset argument is in bytes."""
    data: bytes = field(repr=False)
    type_id: int
    offset: int
    size: int
    key: int | None = None

    def __post_init__(self):
        if self.offset < 0 or self.size < 0 or self.offset + self.size > len(self.data):
            raise ValueError("Record outside its DataLibrary body")

    @property
    def type_name(self):
        return _NAMES.get(self.type_id, f"0x{self.type_id:08x}")

    def _at(self, off, size):
        if off < 0 or size < 0 or off + size > self.size:
            raise ValueError(f"Read outside {self.type_name} at {off:#x}")
        return self.offset + off

    def u8(self, off):
        return self.data[self._at(off, 1)]

    def u16(self, off):
        return struct.unpack_from("<H", self.data, self._at(off, 2))[0]

    def u32(self, off):
        return struct.unpack_from("<I", self.data, self._at(off, 4))[0]

    def u64(self, off):
        return struct.unpack_from("<Q", self.data, self._at(off, 8))[0]

    def f32(self, off):
        return struct.unpack_from("<f", self.data, self._at(off, 4))[0]

    def text(self, off):
        """Resolve a UTF-8 string stored as a body-relative u64 offset."""
        start = self.u64(off)
        if start == _NULL:
            return None
        end = self.data.find(b"\0", start)
        if end < 0:
            raise ValueError("Invalid string pointer or missing terminator")
        return self.data[start:end].decode("utf-8")

    def inline(self, off, size, type_id=0):
        return DLRecord(self.data, type_id, self._at(off, size), size)

    def pointer(self, off, size, type_id=0):
        start = self.u64(off)
        if start == _NULL:
            return None
        return DLRecord(self.data, type_id, start, size)

    def array(self, off, stride, type_id=0):
        """Array offsets always refer to the root body, even in a nested record."""
        self._at(off, 16)
        start, count = self.u64(off), self.u32(off + 8)
        if stride <= 0:
            raise ValueError("Expected a positive array stride")
        if not count:
            return ()
        if start + stride * count > len(self.data):
            raise ValueError(f"Array outside {self.type_name} body")
        return tuple(DLRecord(self.data, type_id, start + i * stride, stride) for i in range(count))


def read_records(path):
    """Read an unrelocated generated_*.dl_bin with 64-bit offsets."""
    path = Path(path)
    data = path.read_bytes()
    start = {"generated_stamp_settings.dl_bin": 0, "generated_zone_data.dl_bin": 8}.get(path.name, 4)
    if data[start:start+4] != b"LDLD":
        raise ValueError(f"{path.name} needs an unpacked LDLD file, see docs/standalone_config.md")
    pos = 4 if start == 8 else 0
    result = []
    for _ in range(2 if path.name == "generated_region_settings.dl_bin" else 1):
        count = 1
        if start:
            if pos + 4 > len(data):
                raise ValueError(f"Missing record count in {path.name}")
            count = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            if path.name == "generated_destruction_settings.dl_bin":
                # Templates and a hash map follow the counted settings.
                count += 2
        for _ in range(count):
            if pos + _HEADER.size > len(data):
                raise ValueError(f"Truncated record header in {path.name}")
            magic, version, type_id, size, wide, reserved = _HEADER.unpack_from(data, pos)
            if magic != b"LDLD" or version != 1 or wide != 1 or reserved or not size:
                raise ValueError(f"Unsupported record header at {pos:#x} in {path.name}")
            pos += _HEADER.size
            result.append(DLRecord(data[pos:pos+size], type_id, 0, size))
            pos += size
    if path.name in ("generated_planet_data.dl_bin", "generated_planet_region_settings.dl_bin",
                     "generated_route_settings.dl_bin"):
        if len(data) - pos != 8 * len(result):
            raise ValueError(f"Expected one trailing key per record in {path.name}")
        keys = struct.iter_unpack("<Q", data[pos:])
        return tuple(DLRecord(row.data, row.type_id, 0, row.size, key)
                     for row, (key,) in zip(result, keys))
    if start == 8:
        if struct.unpack_from("<I", data)[0] != 3:
            raise ValueError("Unsupported zone data version")
        # Two trailing arrays. The second contains four bytes per item.
        for width in (1, 4):
            if pos + 4 > len(data):
                raise ValueError("Truncated zone data")
            pos += 4 + width * struct.unpack_from("<I", data, pos)[0]
    if pos != len(data):
        raise ValueError(f"Trailing data in {path.name}")
    return tuple(result)


def _f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def _structured_distance(region, row, difficulty, distances=None):
    """+F417BB. Map type 2 indexes by difficulty and the region's pattern type."""
    if distances is None:
        # Compatibility with configs prepared before structured_distances.bin.
        distances = ((.65, .65, .70), (.70, .70, .75), (.75, .75, .80),
                     (.80, .80, .85)) + ((.85, .85, .90),)*6
    if row is None or not 1 <= difficulty <= len(distances)+1:
        raise ValueError("Structured maps require matching build 25480438 difficulty settings")
    values = distances[min(difficulty, len(distances))-1]
    if difficulty > len(distances):
        # HellForge SDK 20 +6F508..+6F578 copies the final triplet and
        # multiplies it by the same map_scale as the normal +F0..FC row.
        scale = row.f32(0xf0)
        if not 1 <= scale <= 2 or row.f32(0xf4) != scale or row.f32(0xfc) != scale:
            raise ValueError("Inconsistent extended difficulty map scale")
        values = tuple(_f32(_f32(v)*scale) for v in values)
    if row.f32(0xf8) != _f32(values[0]):
        raise ValueError("Structured maps require matching build 25480438 difficulty settings")
    kind = region.u8(0x678)
    if kind >= len(values):
        raise ValueError("Unknown structured route pattern")
    return _f32(values[kind])


def _choose(seed, weights):
    # +1758E5F and +175920B. Use the whole u64 modulo the weight sum.
    units = [int(_f32(weight * 1000)) for weight in weights]
    if not sum(units) or min(units) < 0:
        raise ValueError("No eligible region or map mode")
    draw = ((seed * 0x5851f42d4c957f2d + 0x14057b7ef767814f) & 0xffffffffffffffff) % sum(units)
    for index, weight in enumerate(units):
        draw -= weight
        if weight and draw <= 0:
            return index
    raise ValueError("Invalid region weights")


# Mission table +0x368. Preserve the per-mission allowed region flags.
_FLAGS = {k: flags for flags, keys in (
    ((1,), (0x6E079048, 0xDDD086E1, 0xE7A328AC, 0xB1423C35, 0x66973339, 0x485A673C,
            0xC4E5F4E1, 0x11A97E22, 0x81B2E179, 0x18C5639C, 0x937B735F)),
    ((1, 2), (0xA41D64AC, 0x2EB0A566, 0x867A4377, 0x8EC2C315, 0x23CDB47A, 0x11670381, 0x6E7FDB62)),
    ((1, 2, 4), (0x8E5F365D, 0xB616AB38)),
    ((1, 4), (0x0CA9FFC6,)),
    ((2,), (0x33C4A88B,)),
) for k in keys}


def _modes(region):
    """Region loader +FBC800. Build the map mode views after legacy overrides."""
    entries = [region.inline(0x93c + i * 0x11c, 0x11c) for i in range(8)]
    if (region.u8(0x121c) or region.u8(0x121d) != 1 or region.f32(0x1224) != 1.
            or not any(item.f32(4) for item in entries)):
        data = bytearray(region.data)
        at = entries[0].offset
        struct.pack_into("<f", data, at + 4, 1.)
        struct.pack_into("<BB", data, at + 0x1c, region.u8(0x121d), region.u8(0x121c))
        data[at+0xf0:at+0x108] = data[region.offset+0x1224:region.offset+0x123c]
        return [DLRecord(bytes(data), 0, at, entries[0].size)]
    return [item for item in entries if item.f32(4) > 0]


class GenerationConfig:
    """Read source resources lazily. No gameplay state or scene data is needed."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self._tables = {}

    @cached_property
    def mission_rules(self):
        from generation_mission_rules import MissionRules
        path = self.directory.parent / "mission_rules.json"
        return MissionRules(path.read_bytes()) if path.is_file() else None

    @cached_property
    def mission_modifiers(self):
        from generation_mission_rules import mission_modifiers
        path = self.directory.parent / "mission_modifiers.bin"
        return mission_modifiers(path.read_bytes()) if path.is_file() else None

    @cached_property
    def structured_distances(self):
        from generation_mission_rules import structured_distances
        path = self.directory.parent / "structured_distances.bin"
        return structured_distances(path.read_bytes()) if path.is_file() else None

    def _distances(self, kind):
        from generation_mission_rules import mission_distances
        if not self.mission_rules or not (self.directory.parent/"mission_deltas.json").is_file():
            raise ValueError(f"Mission kind {kind} requires mission_deltas.json from prepare_mission_rules.py")
        return mission_distances(self.directory.parent, self.mission_rules.missions, kind)

    @cached_property
    def horde_distances(self):
        return self._distances(2)

    @cached_property
    def objective_distances(self):
        return self._distances(3)

    def difficulty(self, level):
        if not self.mission_rules:
            return None
        if type(level) is not int or not 1 <= level <= len(self.mission_rules.difficulty):
            raise ValueError("Invalid difficulty level")
        body = self.mission_rules.difficulty[level-1]
        return DLRecord(body, 0, 0, len(body))

    def objective_name(self, key):
        if self.mission_rules:
            return self.mission_rules.objectives[key]["name"]
        from mission_objectives import OBJECTIVE_NAMES
        return OBJECTIVE_NAMES[key]

    def objective_kind(self, mission_id, objective_id):
        if self.mission_rules:
            slots = self.mission_rules.missions[mission_id]["slots"]
            return next((slot[3] for slot in slots if slot[0] == objective_id), None)

    def objective_unplaced(self, key):
        if self.mission_rules:
            return self.mission_rules.objectives[key]["unplaced"]

    def region_flags(self, settings, branch, effects):
        return {m.u8(0x1c) for v, r in self.variants(settings, branch) if v.f32(0x10) > 0
                for m in _modes(r) if not m.u32(8) or m.u32(8) in effects}

    def records(self, table):
        if not re.fullmatch("[a-z0-9_]+", table):
            raise ValueError("Expected table name without generated_ prefix or .dl_bin suffix")
        if table not in self._tables:
            self._tables[table] = read_records(self.directory / f"generated_{table}.dl_bin")
        return self._tables[table]

    @cached_property
    def stamps(self):
        """u64 asset ID -> Stamp. Empty hash buckets have key 0."""
        root, = self.records("stamp_settings")
        return {r.u64(0): r.inline(8, 0x68, dl_hash("Stamp"))
                for r in root.array(0, 0x70) if r.u64(0)}

    @cached_property
    def locations(self):
        """u32 location-category ID -> LevelGenerationLocation."""
        return {r.u32(0): r for r in self.records("location_groups")}

    @cached_property
    def planets(self):
        return {r.key >> 32: r for r in self.records("planet_data")}

    def planet(self, settings):
        try:
            return self.planets[settings]
        except KeyError as exc:
            raise ValueError("Unknown planet settings ID") from exc

    @cached_property
    def _override_groups(self):
        groups = {}
        for table in self.records("planet_override_settings"):
            for group in table.array(0, 40):
                key = group.u32(8)
                name = group.text(0)
                if not name or id_string64(name) >> 32 != key or key in groups:
                    raise ValueError("Invalid or duplicate planet override group")
                groups[key] = group
        return groups

    def resource_overrides(self, fields):
        """Return per-type resource redirects for this planet and selected mission mode."""
        planet = self.planet(fields["planet_settings"])
        flag = self.mode_settings(fields).u8(0x1c)
        result = {name: {} for name in _RESOURCE_TYPES.values()}
        previous = {}
        # +F75597..+F755BD compares the selector to the region flag. City
        # and factory regions share map type 2 but use different flags.
        for ref in planet.array(0x350, 8):
            if ref.u8(4) not in (0, flag):
                continue
            group = self._override_groups.get(ref.u32(0))
            if group is None:
                raise ValueError(f"Unknown planet override group 0x{ref.u32(0):08x}")
            for row in group.array(24, 24):
                kind = _RESOURCE_TYPES.get(row.u64(0))
                source, target = row.u64(8), row.u64(16)
                if kind is None or not source or not target:
                    raise ValueError("Invalid planet override resource")
                # +F75700..+F75764 also redirects the earlier destination
                # when a variant overrides a shared resource a second time.
                prior = previous.setdefault((kind, source), [])
                for old_target in prior:
                    result[kind][old_target] = target
                result[kind][source] = target
                prior.append(target)
        return result

    def territory(self, settings, index):
        """Use the backend territoryIndex to locate the original planet cell."""
        layout = self.planet(settings).u32(0x18)
        for row in self.records("planet_territory_graphs"):
            if row.u32(0) == layout:
                cells = row.array(8, 0x88, dl_hash("TerritoryCell"))
                if type(index) is int and 0 <= index < len(cells):
                    return cells[index]
                break
        raise ValueError("Unknown territory or layout")

    def variants(self, settings, branch=0):
        """Resolve a planet to its ordered (variant, region settings) pairs."""
        if branch not in (0, 1):
            raise ValueError("Expected lowland or highland")
        parent = self.planet(settings).inline(0x60 + branch * 0x28, 0x28)
        records = self.records("region_settings")
        groups = [r for r in records if r.type_name == "GenerationRegionGroup"]
        lists = [item for group in groups for item in group.array(0x30, 0x30)]
        index = parent.u32(0xc)
        if not 1 <= index <= len(lists) or lists[index-1].u32(8) != parent.u32(8):
            raise ValueError("Unknown region list")
        result = []
        for variant in lists[index-1].array(0x20, 0x38, dl_hash("GenerationRegionVariantSettings")):
            index = variant.u32(0xc)
            if not 1 <= index <= len(records) or records[index-1].type_name != "GenerationRegionSettings":
                raise ValueError("Invalid region reference")
            result.append((variant, records[index-1]))
        return tuple(result)

    def selection(self, fields):
        """Choose the original region and mode once, before any placement retries."""
        flags = (self.mission_rules.region_flags(fields["mission_id"]) if self.mission_rules
                 else _FLAGS.get(fields["mission_id"]))
        if not flags:
            raise ValueError("Unknown mission region flags")
        seed = fields["mission_seed"]
        variants = self.variants(fields["planet_settings"], fields["flag_c5"])
        eligible = [(v, r) for v, r in variants if any(m.u8(0x1c) in flags for m in _modes(r))]
        variant, region = eligible[_choose(seed, [v.f32(0x10) for v, r in eligible])]
        modes = [m for m in _modes(region) if m.u8(0x1c) in flags and
                 (not m.u32(8) or m.u32(8) in fields["effect_ids"])]
        mode = modes[_choose(seed, [m.f32(4) for m in modes])]
        return variant, region, mode

    def region(self, fields):
        return self.selection(fields)[1]

    def mode_settings(self, fields):
        return self.selection(fields)[2]

    def parameters(self, fields, *, restarts=None):
        """InitLevel and SetupMissionDistance. No live scenario or campaign overrides."""
        config, = self.records("generation_settings")
        variant, region, mode = self.selection(fields)
        # game.dll+2150008 contains nine identical world widths.
        world = 2048.
        map_type = mode.u8(0x1d)
        difficulty = fields["difficulty"]
        kind = fields["mission_kind"]
        maximum = len(self.mission_rules.difficulty) if self.mission_rules else 10
        if (map_type not in (0, 1, 2, 3) or type(difficulty) is not int or
                not 1 <= difficulty <= maximum or kind not in LAYOUT_MISSIONS):
            raise ValueError("Unsupported mission size settings")
        override = -1.
        sources = {}
        if kind in COMPONENT_MISSIONS:
            distances = self.horde_distances if kind == 2 else self.objective_distances
            override = distances.get(fields["mission_id"])
            if override is None or (override != -1. and not 0 < override <= 1):
                raise ValueError(f"Invalid mission kind {kind} radius override")
        if override != -1.:
            mission = _f32(override * _f32(.38))
        elif kind == 2:
            # +F4168B and +F41E74. A sentinel keeps the Horde radius
            # in metres. Kind 3 instead keeps the ordinary difficulty row.
            mission = _f32(config.f32(0x44) / (world * .5))
        else:
            # Difficulty row +F0, type-indexed.
            row = self.difficulty(difficulty)
            if map_type == 2:
                scale = _structured_distance(region, row, difficulty, self.structured_distances)
                sources["structured_distances_sha256"] = (
                    STRUCTURED_DISTANCES_SHA256 if self.structured_distances is not None else None)
            elif row:
                scale = row.f32(0xf0 + 4*map_type)
            else:
                # Type 3 (hive world) has the same +FC values as type 1's +F4.
                limits = (.575, .7, .82) if map_type == 0 else (.7, .8, .9)
                scale = _f32(limits[difficulty-1]) if difficulty <= 3 else 1.
            modifiers = self.mission_modifiers or LEGACY_MODIFIERS
            if kind in modifiers:
                sources["mission_modifiers_sha256"] = (
                    MISSION_MODIFIERS_SHA256 if self.mission_modifiers is not None else None)
                # +F419FD..+F41B1D. The target is the maximum map multiplier.
                # The starting value for type 2 is indexed by route pattern.
                item = modifiers[kind]
                base = item.patterns[region.u8(0x678)] if map_type == 2 else item.maps[map_type]
                target = max(m.maps[map_type] for m in modifiers.values())
                if restarts is None:
                    restarts = fields.get("_restarts", 0)
                retry = min(1., _f32(_f32(.1) * restarts))
                scale = _f32(scale * _f32(_f32(_f32(1 - retry) * base) + _f32(target * retry)))
            mission = _f32(scale * _f32(.38))
        return dict(world=world, spacing=config.f32(0), route_spacing=config.f32(4),
                    fraction=config.f32(0xc), mission_fraction=mission, margin=config.f32(0x48),
                    map_type=map_type, region_flag=mode.u8(0x1c), region_id=variant.u32(0xc),
                    region_name=variant.text(0), **sources)
