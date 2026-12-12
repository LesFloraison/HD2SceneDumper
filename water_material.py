"""Read the Water Surface entity bound to the mission's planet palette.

Only static optical settings are returned. The entity's default enable flag,
time and height do not describe a running mission.
"""

import json
import math
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
import zlib

from terrain_materials import _PROJECTORS, _resource, _run
from water_surface import _blocks


_PLANET = 0x08c2b982
_SEED = re.compile(r"Setting up level generation with seed (f3fb[0-9a-fA-F]{56,})\b")
_COMPONENT = "core/stingray_renderer/shading_environment_components/water_surface"

# Setting IDs and destinations from _COMPONENT.shading_environment_mapping.
# Two RGB vectors each have a separate scalar in slot W. The two scalar
# channels of water_murkyness also have their own IDs in the shader mapping.
_SLOTS = {
    "water_deep_tint": (("0xe2a48972", 0, 3), ("0x9391d0f9", 3, 1)),
    "water_shallow_tint": (("0x160f7bf3", 0, 3), ("0x673a2278", 3, 1)),
    "water_murkyness": (("0x45a8804a", 0, 1), ("0x67a5f7c5", 1, 1)),
    "water_opacity": (("0xc5317ddd", 0, 1),),
    "caustics_intensity": (("0x663e00dd", 0, 1),),
    "ripple_res": (("0x0f452338", 0, 1),),
    "ripple_speed": (("0xbffd095a", 0, 1),),
    "ripple_displacement": (("0x801b1cc6", 0, 1),),
}


def _planet_data(fd):
    """Read Filediver v0.7.74 PlanetData without executable-specific offsets."""
    binary = fd.read_bytes()
    for match in re.finditer(b"\x1f\x8b\x08", binary):
        pos = match.start()
        try:
            head = zlib.decompressobj(31).decompress(binary[pos:pos+1024], 16)
        except zlib.error:
            continue
        if head[4:] != struct.pack("<4sII", b"LDLD", 1, _PLANET):
            continue
        stream = zlib.decompressobj(31)
        blob = stream.decompress(binary[pos:pos+1_000_000], 4_000_000)
        if not stream.eof:
            raise ValueError("Truncated PlanetData")
        rows, identifiers = _blocks(blob, _PLANET)
        if len(identifiers) != 8 * len(rows) or any(len(row) < 0x270 for row in rows):
            raise ValueError("Unsupported PlanetData layout")
        return rows, identifiers
    raise ValueError("No PlanetData in Filediver")


def _generation_keys(scene, game):
    """Use actual mission starts only. A galaxy-map minimap can be for another planet."""
    session = scene.get("session")
    if not isinstance(session, str) or not re.fullmatch(r"[0-9a-fA-F-]+", session):
        return set()
    directory = game.parent / "logs" / "sessions" / session / "engine-logs"
    keys = set()
    for log in directory.glob("*.txt"):
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                found = _SEED.search(line)
                if found:
                    seed = found.group(1)
                    keys.add((int(seed[12:20], 16), int(seed[26:34], 16)))
    return keys


def _choose(rows, identifiers, projectors, keys):
    """All matching rows must agree on the water asset, including aliases."""
    generic = [name for name in projectors if name.endswith("_planet_generic_projector")]
    specific = [name for name in projectors if name.endswith("_planet_specific_projector")]
    if len(generic) != 1 or len(specific) != 1:
        return {}
    pair = tuple(int(_resource(_PROJECTORS + name), 16) for name in (generic[0], specific[0]))
    candidates = []
    for i, row in enumerate(rows):
        if struct.unpack_from("<QQ", row, 0x20) != pair:
            continue
        key = struct.unpack_from("<Q", identifiers, i*8)[0] >> 32
        loc = struct.unpack_from("<I", row, 8)[0]
        if keys and (loc, key) not in keys:
            continue
        entity, = struct.unpack_from("<Q", row, 0x250)
        label, = struct.unpack_from("<Q", row, 0)
        name = row[label:row.index(0, label)].decode().split("/")[-1] if label < len(row) else ""
        candidates.append((key, name, entity))
    assets = {item[2] for item in candidates}
    if len(assets) != 1 or not assets.isdisjoint({0, 0xffffffffffffffff}):
        return {}
    names = {name for _, name, _ in candidates if name}
    return dict(entity=f"0x{assets.pop():016x}", source="planet_water_surface_entity",
                selection="generation_seed_and_projectors" if keys else "unique_projector_binding",
                planet=names.pop() if len(names) == 1 else None,
                planet_key=f"0x{candidates[0][0]:08x}" if len(candidates) == 1 else None)


def _properties(data):
    components = [c for info in data["infos"] for c in info["components"]
                  if c.get("categories") == ["shading_environment", "water_surface"]]
    if len(components) != 1:
        return {}
    fields = components[0]["data"]
    if fields["0x8e63db56"]["data"].rstrip("\0") != _COMPONENT:
        return {}
    settings = {}
    for name, slots in _SLOTS.items():
        # Some forest/swamp entities have both tint vectors but no separate
        # opacity property. Do not substitute the value from another planet.
        if name == "water_opacity" and slots[0][0] not in fields:
            continue
        result = []
        for key, index, count in slots:
            field = fields[key]
            expected = "SettingType_Vector" if count == 3 else "SettingType_F32"
            if (field["shader_name"], field["shader_index"], field["type"]) != (name, index, expected):
                return {}
            values = field["data"] if count == 3 else [field["data"]]
            if len(values) != count or any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
                return {}
            result.extend(values)
        settings[name] = result if len(result) > 1 else result[0]
    return settings


def resolve_water_material(scene, source, cfg):
    """Return one independently identified planet entity's shader settings or an empty dict."""
    try:
        game, fd = Path(cfg["game"]), Path(cfg["filediver"])
        info = json.loads((Path(source) / "terrain.json").read_text(encoding="utf-8"))
        projectors = info.get("projectors", [])
        if not projectors:
            return {}
        selected = _choose(*_planet_data(fd), projectors, _generation_keys(scene, game))
        if not selected:
            return {}
        with TemporaryDirectory() as folder:
            out = Path(folder)
            _run(game, fd, out, "entity", selected["entity"])
            files = [item for item in out.rglob("*.entity.json")
                     if _resource(item.relative_to(out).as_posix().removesuffix(".entity.json")) == selected["entity"]]
            if len(files) != 1:
                return {}
            params = _properties(json.loads(files[0].read_text(encoding="utf-8")))
            return {**selected, **params} if params else {}
    except (OSError, ValueError, KeyError, AttributeError, TypeError, OverflowError, struct.error,
            zlib.error, subprocess.SubprocessError):
        return {}
