"""Predict initial CPU mesh hides for independently generated build 25480438 units.

The renderer can separately suppress shared LOD meshes. A clear bit here
does not imply a draw. Keep the same conservative criterion as the dumper.
"""

from dataclasses import dataclass
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from generation_config import dl_hash, read_records
from generation_samples import _entity_table
from generation_sky import _DOMES
from generation_weather import _lerp
from mesh_visibility import _matches
from stingray_hash import id_string64
from terrain_materials import _run
from unit_bindings import _u32


_GELETA = "0x8105986402e7f076"
_DESTROYED = 0x42f29da2
_DEBRIS = 0xe76094db
_WHOLE = 0xebb58e75
_LIGHT = f"0x{id_string64('core/units/light_source'):016x}"
_GIZMO = id_string64("gizmo") >> 32


def _trigger_keys(path):
    """+4FE7C0 indexes eight TriggerAreaLogicComponent records via 16 slots."""
    if not path or not Path(path).is_file():
        return set()
    data = _entity_table(path, dl_hash("TriggerAreaLogicComponentData"))
    if len(data) != 0x100 + 8*0x40:
        raise ValueError("Unexpected trigger area component table")
    slots = [(key, index) for key, index in struct.iter_unpack("<QQ", data[:0x100]) if key]
    keys = {key for key, _ in slots}
    if len(keys) != 8 or sorted(index for _, index in slots) != list(range(8)):
        raise ValueError("Invalid trigger area indices")
    return keys


def _dome_visibility(config, weather):
    """+FE4AED and +FE4C33 pass blended weather fields to the two sky units."""
    rows = {r.u64(0): r for r in config.records("weather_settings")}
    steps = {s["index"]: s for s in weather["steps"]}
    result = {}
    for key, offset in zip(_DOMES, (0xec, 0x124), strict=True):
        if weather["time_resolved"]:
            # +FE60A4, +FE634F. Both coverage amounts use linear weights
            # for the timeline and the subsequent day/night pass.
            def amount(phase):
                a, b = (rows[int(steps[weather[field]][phase], 16)]
                        for field in ("step_index", "next_step_index"))
                return _lerp(a.f32(offset), b.f32(offset), weather["transition_amount"])

            result[key] = _lerp(amount("day"), amount("night"), weather.get("night_amount", 0.)) > 0
        else:
            # Without a clock, only decide when day and night agree across
            # every possible step of this ordinary weather cycle.
            states = {rows[int(step[phase], 16)].f32(offset) > 0
                      for step in steps.values() for phase in ("day", "night")}
            if len(states) == 1:
                result[key] = states.pop()
    return result


def annotate_visibility(config, weather, units, entities):
    """Carry the selected static component and weather states into scene.json."""
    triggers = _trigger_keys(entities)
    domes = _dome_visibility(config, weather)
    for unit in units:
        key = int(unit["hash"], 16)
        if key in triggers:
            unit["trigger_area"] = True
        if key in domes:
            unit["sky_dome_active"] = domes[key]


def destruction_settings(directory):
    """Resolve the zero-based destruction configuration IDs to resource keys."""
    rows = read_records(Path(directory) / "generated_destruction_settings.dl_bin")
    if (len(rows) < 2 or rows[-2].type_name != "DestructionTemplates"
            or rows[-1].type_name != "DestructionHashMap"
            or any(r.type_name != "DestructionSettings" or r.size < 0xa8 for r in rows[:-2])):
        raise ValueError("Unexpected destruction settings layout")
    result = {}
    for item in rows[-1].array(0, 16):
        key, index = item.u64(0), item.u32(8)
        if not key:
            continue
        if key in result or index >= len(rows)-2:
            raise ValueError("Invalid destruction resource or index")
        result[key] = rows[index]
    return result


def damage_visibility(settings, state):
    """Replay the visibility operations in one authored damage level (+13D95C0)."""
    if state not in (1, 2, 3):
        raise ValueError("Invalid damage level")
    operations = []
    for event in settings.array(0x30*(state-1), 0x60):
        kind = event.u32(0x50) - dl_hash("DestructionEffect")
        if kind == 6:  # StaticAnimation
            operations.extend([(event.u32(0x2c) or _DESTROYED, True), (_WHOLE, False)])
        elif kind == 7:  # HideAllMeshes
            operations.append((0, False))
        elif kind == 8:  # SwapVisibilityGroups
            show, hide = event.u32(0), event.u32(4)
            if not show and not hide:
                show, hide = _DESTROYED, _WHOLE
            operations.append((hide, False))
            if show:
                operations.append((show, True))
        elif kind == 16:  # SetGroupVisibility
            operations.append((event.u32(0), bool(event.u32(4))))
    return operations


@dataclass
class Visibility:
    """Generated unit IDs in the game's two initialization queues."""
    destructibles: set
    markers: set


def parse_geleta(data, stamps, units):
    """Resolve static level and prefab unit flags using build 25480438's geleta v7."""
    if _u32(data, 0) != 7:
        raise ValueError("Unsupported geleta version")
    # +F6EC10. Four counted sections, followed by unrelated game tables.
    pos = 4

    def section(stride):
        nonlocal pos
        first = pos + 4
        pos = first + stride * _u32(data, pos)
        if pos > len(data):
            raise ValueError("Invalid geleta section extent")
        return memoryview(data)[first:pos]

    rows = section(68)

    def index(table, layout):
        result = {}
        for key, first, n in struct.iter_unpack(layout, table):
            if not key:
                continue
            if key in result or (first+n)*68 > len(rows):
                raise ValueError("Invalid geleta unit range")
            result[key] = first, n
        return result

    levels = index(section(64), "<32xQII16x")
    prefabs = index(section(56), "<32xQII8x")
    lookup = {key for key, in struct.iter_unpack("<Q8x", section(16)) if key}
    worlds = {s["world_index"]+1: int(s["hash"], 16) for s in stamps}
    rules = Visibility(set(), set())
    cache = {}
    for u in units:
        if not u["meshes"]:
            continue
        # +FFE352 and +FFF561 switch the four ships. +FF7D7E and +FF8113
        # independently enable dome meshes for positive weather parameters.
        if "sky_slot" in u or "sky_dome_active" in u:
            if not u.get("sky_dome_active", u.get("sky_active")):
                rules.markers.add(u["id"])
            continue
        source = None
        if u.get("level"):
            source = levels.get(worlds[u["level"]])
        elif u.get("prefab_namespace"):
            source = prefabs.get(int(u["prefab_namespace"], 16))
        elif u.get("prefab_hash") and not u.get("prefab_offset"):
            source = prefabs.get(int(u["prefab_hash"], 16))
        if source is None:
            # +FC45C0. Resource lookup for units without a linked source row.
            if int(u["hash"], 16) in lookup:
                rules.destructibles.add(u["id"])
            continue
        if source not in cache:
            first, count = source
            block = rows[first*68:(first+count)*68]
            flags = dict(struct.iter_unpack("<HH64x", block))
            if len(flags) != count:
                raise ValueError("Duplicate geleta unit index")
            cache[source] = flags
        authored = u.get("prefab_authored_index", u["source_index"])
        flags = cache[source].get(authored, 0)
        # +FDF4E3 and +FDF0C8. Bit 0 routes registration through the
        # entity path (+8832C1) and its additional resource lookup.
        if flags & 2 and (not flags & 1 or int(u["hash"], 16) in lookup):
            rules.destructibles.add(u["id"])
        # +9EFFD3 hides the complete mesh at trigger area registration.
        if flags & 4 or (flags & 1 and u.get("trigger_area")):
            rules.markers.add(u["id"])
    return rules


def load_visibility(cfg, stamps, units):
    with TemporaryDirectory() as folder:
        _run(cfg["game"], cfg["filediver"], folder, "geleta", _GELETA, "--raw-format", "main")
        files = list(Path(folder).rglob("*.geleta.main"))
        if len(files) != 1:
            raise ValueError("Missing or ambiguous geleta resource")
        return parse_geleta(files[0].read_bytes(), stamps, units)


def _visibility_groups(data, count):
    base = _u32(data, 0x50)
    if not base:
        return {}
    n = _u32(data, base)
    if base < 0x80 or base + 4 + 12*n > len(data):
        raise ValueError("Invalid unit visibility group table")
    groups = {}
    for i in range(n):
        key = _u32(data, base + 4 + 4*i)
        offset, length = struct.unpack_from("<II", data, base + 4 + 4*n + 8*i)
        if not length:
            continue
        if (offset < 4 + 12*n or length > count or base + offset + 4*length > len(data)):
            raise ValueError("Invalid visibility group extent")
        indices = struct.unpack_from(f"<{length}I", data, base + offset)
        if key in groups or max(indices) >= count:
            raise ValueError("Invalid visibility group or mesh index")
        groups[key] = indices
    return groups


def initial_hidden(resource):
    """Return mesh ordinals whose initial visibility byte is zero."""
    data, count = resource.main, len(resource.meshes)
    if _u32(data, 0x28) != 2:
        # Shared meshes use a separate LOD command, not a per-unit CPU mask.
        return set()
    hidden = set()
    base = _u32(data, 0x60)
    if base:
        # Engine +2C0AF5. Each bit clears all eight categories for this mesh.
        if (base < 0x80 or _u32(data, base) != count
                or base + 4 + 4*((count+31)//32) > len(data)):
            raise ValueError("Invalid initial unit visibility bitset")
        hidden = {i for i in range(count) if data[base + 4 + i//8] & (1 << (i % 8))}
    return hidden


def hidden_rows(resource, entries, rules):
    """Return disk mesh ordinal to zero-mask instance rows for one unit resource."""
    hidden = initial_hidden(resource)
    groups = {}
    if _u32(resource.main, 0x28) == 2:
        groups = _visibility_groups(resource.main, len(resource.meshes))
    # +4EEA0E and +AB2EDE select light_source and disable its gizmo group.
    if resource.key == _LIGHT:
        hidden.update(groups.get(_GIZMO, ()))
    registered = hidden.union(groups.get(_DESTROYED, ()), groups.get(_DEBRIS, ()))
    all_meshes = range(len(resource.meshes))
    rows = {}
    for i, unit in enumerate(entries):
        if unit["id"] in rules.markers:
            disabled = all_meshes
        elif unit["id"] in rules.destructibles:
            disabled = registered
            if unit.get("damage_visibility"):
                disabled = registered.copy()
                for group, visible in unit["damage_visibility"]:
                    indices = all_meshes if group == 0 else groups.get(group, ())
                    if visible:
                        disabled.difference_update(indices)
                    else:
                        disabled.update(indices)
        else:
            disabled = hidden
        for j in disabled:
            rows.setdefault(j, []).append(i)
    return rows


def partition(model, resource, entries, key, rules):
    """Group primitives by predicted mask, retaining all source root transforms."""
    names = [name for name, _, _ in model.parts("unit")]
    poses = [u["pose"] for u in entries]
    if not resource or any(u["hash"] != resource.key for u in entries):
        return [(key, None, poses)], {}, None
    rows = hidden_rows(resource, entries, rules)
    masks = {}
    if rows:
        # Require the same unique resource, joint, mesh and material slot
        # correspondence that the captured mesh path requires.
        matches = _matches(model, resource)
        for j, indices in rows.items():
            mesh = resource.meshes[j]
            if mesh.key in matches:
                name, _ = matches[mesh.key]
                masks[name] = indices
    if not masks:
        return [(key, None, poses)], {}, None
    groups = {}
    for name in sorted(set(names)):
        groups.setdefault(tuple(masks.get(name, ())), set()).add(name)
    batches = [(key if i == 0 else f"{key}_part{i:03}", members, poses)
               for i, members in enumerate(groups.values())]
    info = dict(unit_ids=[u["id"] for u in entries], parts=names,
                assets=[b[0] for b in batches], predicted_zero=masks)
    return batches, masks, info
