"""HellForge build 25480438 level-generation input, independent of scene geometry.

See docs/generation_seed.md. In particular, the engine logs *hex digits* for
each number. Reading those digits as little-endian struct bytes is incorrect.
"""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re

import mission_objectives as objectives


# game.dll + FC3E20 writes version F3FB, FC39F0 reads the payload.
# (name, bytes, capacity) in serialization order. Array counts are u8.
# Capacities follow the native 0xe8-byte descriptor, not the wire lengths.
_LAYOUT = (
    ("mission_seed", 4, None),
    ("planet_name_id", 4, None),
    ("race", 1, None),
    ("difficulty", 1, None),
    ("roll", 1, None),
    ("planet_settings", 4, None),
    ("mission_mode", 8, None),
    ("field_18", 1, None),
    ("mission_id", 4, None),
    ("mission_kind", 1, None),
    ("objective_ids", 4, 32),
    ("mission_tags", 1, 8),
    ("field_a9", 1, 3),
    ("field_ad", 1, 2),
    ("subfaction", 1, None),
    ("field_c4", 4, 4),
    ("flag_c5", 1, None),
    ("flag_c6", 1, None),
    ("effect_ids", 4, 8),
)
_VERSION = b"\xf3\xfb"
_MARKER = "[LevelGeneration] Setting up level generation with seed "
_BUILD = "25480438"

# Loaded generated_planet_data.dl_bin. The key indexes a row whose +8 is
# the localized name ID. The ID also supplies the subfaction fallback bits.
# Only the five settings used by examples are included here.
_PLANETS = {
    0x1878AF86: (0x7C348C6C, "Crucible"),
    0x36FB392E: (0x48F4E060, "Julheim"),
    0xD18D1627: (0x53E7BD8E, "New Stockholm"),
    0x221BB955: (0x15D0F65A, "Durgen"),
    0x7B7881FA: (0xF3ABDACD, "Matar Bay"),
}

# Names paired with 64-bit IDs at 0x21f0ef0. Keep hashes as numbers internally.
_MODES = {
    0x9E2136E418E22668: "simpe_mission_01",
    0x68C82F6B46E7F5DB: "mission_fac_bug",
    0x0B2BBB282AC9BFDA: "mission_fac_cyborg",
    0x003621037EC6FFEE: "mission_fac_illuminate",
    0x054C5FDE95A9EAEA: "mission_horde_mode",
    0x323FC612344FF13D: "mission_defense_mode",
    0x08665C3581027A80: "only_extraction",
}


def decode_seed(seed: str) -> dict:
    """Decode F3FB. All fields are integers except the lossless u64 hex string."""
    if not isinstance(seed, str) or not re.fullmatch(r"(?:[a-fA-F0-9]{2})+", seed):
        raise ValueError("Expected an even number of hexadecimal digits")
    data = bytes.fromhex(seed)
    if not data.startswith(_VERSION):
        raise ValueError("Only generation seed version f3fb is supported")
    result = {}
    at = len(_VERSION)
    for key, width, limit in _LAYOUT:
        count = 1
        if limit is not None:
            if at >= len(data) or data[at] > limit:
                raise ValueError(f"Missing or excessive count for {key}")
            count = data[at]
            at += 1
        end = at + count * width
        if end > len(data):
            raise ValueError(f"Truncated {key}")
        values = [int.from_bytes(data[i:i + width], "big") for i in range(at, end, width)]
        if width == 8:
            result[key] = f"0x{values[0]:016x}"
        else:
            result[key] = values[0] if limit is None else values
        at = end
    if at != len(data):
        raise ValueError("Trailing generation seed data")
    return result


def encode_seed(fields: dict) -> str:
    """Serialize structured fields, recomputing counts without sorting or deduplication."""
    if isinstance(fields, dict) and "planet_seed" in fields and "planet_name_id" not in fields:
        fields = dict(fields)
        fields["planet_name_id"] = fields.pop("planet_seed")
    if not isinstance(fields, dict) or set(fields) != {name for name, _, _ in _LAYOUT}:
        raise ValueError("Expected exactly the F3FB fields, see docs/generation_seed.md")
    data = bytearray(_VERSION)
    for key, width, limit in _LAYOUT:
        values = fields[key]
        if limit is None:
            values = [values]
        else:
            if not isinstance(values, list) or len(values) > limit:
                raise ValueError(f"{key} must be a list of at most {limit} values")
            data.append(len(values))
        for value in values:
            if width == 8 and isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{16}", value):
                value = int(value, 16)
            if type(value) is not int or not 0 <= value < 1 << (8 * width):
                raise ValueError(f"Invalid uint{width * 8} in {key}")
            data.extend(value.to_bytes(width, "big"))
    return data.hex()


def derive_fields(recipe: dict, *, config=None) -> dict:
    """Recompute a normal-map descriptor from operation and scenario inputs."""
    keys = {"operation_seed", "mission_index", "difficulty", "planet_settings",
            "flag_c5", "effect_ids"}
    if isinstance(recipe, dict) and "mission_id" in recipe:
        keys.add("mission_id")
    else:
        keys.add("operation_settings_id")
    if not isinstance(recipe, dict) or set(recipe) not in (
            keys, keys | {"planet_name_id"}, keys | {"planet_seed"}):
        raise ValueError(f"Expected operation fields {sorted(keys)} and optional planet_name_id")
    seed = objectives.mission_seed(recipe["operation_seed"], recipe["mission_index"])
    mission_id = recipe.get("mission_id")
    settings = recipe["planet_settings"]
    if type(settings) is not int or not 0 <= settings <= 0xffffffff:
        raise ValueError("Expected a uint32 planet settings hash")
    if type(recipe["flag_c5"]) is not int or recipe["flag_c5"] not in (0, 1):
        raise ValueError("Expected flag_c5 to be 0 or 1")
    difficulty = recipe["difficulty"]
    if type(difficulty) is not int or not 1 <= difficulty <= 11:
        raise ValueError("Invalid mission difficulty")
    rules = config.mission_rules if config is not None else None
    if "operation_settings_id" in recipe:
        args = (recipe["operation_settings_id"], difficulty, recipe["operation_seed"], recipe["mission_index"])
        if rules:
            flags = config.region_flags(settings, recipe["flag_c5"], recipe["effect_ids"])
            mission_id, seed = rules.operation(*args, flags)
        else:
            mission_id = objectives.operation_mission_id(*args)
    if rules:
        _, _, mode = config.selection(dict(recipe, mission_id=mission_id, mission_seed=seed))
        mission = rules.fields(mission_id, difficulty, seed, mode.u8(0x1c))
    else:
        mission = objectives.mission_fields(mission_id, difficulty, seed)
    expected = config.planet(settings).u32(8) if config else _PLANETS.get(settings, (None, None))[0]
    planet = recipe.get("planet_name_id", recipe.get("planet_seed", expected))
    if type(planet) is not int or not 0 <= planet <= 0xffffffff:
        raise ValueError("Supply a uint32 planet_name_id for an unknown planet")
    if expected is not None and planet != expected:
        raise ValueError("planet_name_id disagrees with planet_settings")
    subfaction = 1 + (planet & 7)
    tag = rules.tags[subfaction] if rules else (6, 7, 8, 9, 10, 11, 12, 6)[subfaction - 1]
    mission["mission_tags"].append(tag)
    fields = dict(mission, mission_seed=seed, planet_name_id=planet, difficulty=recipe["difficulty"],
                  roll=objectives.mission_roll(seed), planet_settings=recipe["planet_settings"],
                  field_18=1, field_a9=[], field_ad=[],
                  subfaction=subfaction, field_c4=[], flag_c5=recipe["flag_c5"], flag_c6=0,
                  effect_ids=recipe["effect_ids"])
    encode_seed(fields)
    return fields


def _json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_seed(value: Path | str, *, config=None) -> str:
    """Accept a direct seed, a JSON fields file, or the CLI's full report."""
    if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]+", value):
        return encode_seed(decode_seed(value))
    obj = _json(Path(value))
    if isinstance(obj, str):
        return encode_seed(decode_seed(obj))
    if not isinstance(obj, dict):
        raise ValueError("Expected a generation seed or JSON object")
    if "operation_seed" in obj:
        return encode_seed(derive_fields(obj, config=config))
    if "fields" not in obj and "seed" in obj:
        return encode_seed(decode_seed(obj["seed"]))
    seed = encode_seed(obj.get("fields", obj))
    if "seed" in obj and seed != obj["seed"]:
        raise ValueError("Seed does not match fields. For edited input, save just the fields object.")
    return seed


def _report(seed, *, config=None):
    fields = decode_seed(seed)
    seed_value = fields["mission_seed"]
    checks = {"roll_from_mission_seed": objectives.mission_roll(seed_value) == fields["roll"]}
    planet, name = _PLANETS.get(fields["planet_settings"], (None, None))
    rules = config.mission_rules if config else None
    if config and fields["planet_settings"] in config.planets:
        planet = config.planet(fields["planet_settings"]).u32(8)
    if planet is not None:
        checks["planet_name_id"] = fields["planet_name_id"] == planet
    try:
        if rules:
            flag = config.mode_settings(fields).u8(0x1c)
            selected = rules.fields(fields["mission_id"], fields["difficulty"], seed_value, flag)
        else:
            selected = objectives.mission_fields(fields["mission_id"], fields["difficulty"], seed_value)
    except (KeyError, ValueError):
        pass  # Unknown rows still round trip losslessly.
    else:
        checks["normal_map_objective_ids"] = selected["objective_ids"] == fields["objective_ids"]
    return {
        "seed": encode_seed(fields),
        "fields": fields,
        "labels": {
            "planet": name,
            "mode": _MODES.get(int(fields["mission_mode"], 16)),
            "objectives": [rules.objectives.get(i, {}).get("name") if rules
                           else objectives.OBJECTIVE_NAMES.get(i) for i in fields["objective_ids"]],
        },
        "cross_checks": checks,
    }


def _capture_link(capture):
    # scene.cpp writes the session and mission_start before any world arrays.
    # Read the metadata prefix only. No unit, camera, terrain or stamp inputs.
    with (Path(capture) / "scene.json").open("rb") as stream:
        header = stream.read(2048).decode("utf-8", errors="ignore")
    prefix = re.split(r'"(?:camera|units|unplaced)"\s*:', header, maxsplit=1)[0]
    attrs = dict(re.findall(r'"(build|session|mission_start)"\s*:\s*"([^"]*)"', prefix))
    if attrs.get("build") != _BUILD:
        raise ValueError(f"Expected a build {_BUILD} capture")
    if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", attrs.get("session", "")):
        raise ValueError("Missing or invalid HellForge session")
    if not re.fullmatch(r"[0-9]+-Operation_Mission_Start\.json", attrs.get("mission_start", "")):
        raise ValueError("Missing or invalid mission_start")
    return attrs


def _timed_events(log, capture, start_name):
    """Match archived local UTC+08:00 console times to the backend's UTC filename."""
    if not re.fullmatch(r"\d{8}_\d{6}_\d{3}", capture.name):
        return
    capture_time = datetime.strptime(capture.name, "%Y%m%d_%H%M%S_%f")
    start_clock = datetime.strptime(start_name.split("-", 1)[0], "%H%M%S%f").time()
    start_time = datetime.combine(capture_time.date(), start_clock) + timedelta(hours=8)
    if start_time > capture_time:
        start_time -= timedelta(days=1)
    date = re.search(r"console_(\d{4}-\d{2}-\d{2})-", log.name)
    if not date:
        return
    day = datetime.strptime(date[1], "%Y-%m-%d").date()
    if day not in (capture_time.date(), start_time.date()):
        return
    last = datetime.combine(day, datetime.min.time())
    event = None
    entered = False
    for lineno, line in enumerate(log.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not re.match(r"^\d{2}:\d{2}:\d{2}\.\d{3}", line):
            continue
        at = datetime.combine(last.date(), datetime.strptime(line[:12], "%H:%M:%S.%f").time())
        if at < last - timedelta(hours=12):
            at += timedelta(days=1)
        last = at
        if at > capture_time:
            break
        if _MARKER in line:
            event = None
            entered = False
            if timedelta() <= at - start_time < timedelta(minutes=1):
                event = (log.name, lineno, line.split(_MARKER, 1)[1].strip())
        elif "Exit: PrepareMission, Enter: Mission" in line:
            entered = True
        elif "Exit: Mission," in line:
            event = None
    if last >= capture_time and event and entered:
        yield event


def _locate_event(capture, root, source):
    session_id = source["session"]
    session = root / "logs" / "sessions" / session_id
    source["origin"] = "session"
    archive = Path(__file__).parent / "build" / "session-archive" / session_id
    if not session.is_dir() and archive.is_dir():
        session = archive
        source["origin"] = "session_archive"
    bodies = session / "backend" / "mission-bodies"
    start = bodies / source["mission_start"]
    logs = list((session / "engine-logs").glob("*.txt"))
    events = []
    # Session-local linkage is sufficient for a single launch. For multiple
    # launches or pruned sessions require an unambiguous time interval too.
    if len(list(bodies.glob("*-Operation_Mission_Start.json"))) == 1 and start.is_file():
        for log in logs:
            with log.open(encoding="utf-8", errors="replace") as stream:
                for lineno, line in enumerate(stream, 1):
                    if _MARKER in line:
                        events.append((log.name, lineno, line.split(_MARKER, 1)[1].strip()))
    if len(events) != 1:
        if not logs:
            logs = (root / "userdata" / "logs").glob("console_*.txt")
            source["origin"] = "userdata_timed"
        events = [event for log in logs for event in _timed_events(log, capture, start.name)]
    if len(events) != 1:
        raise ValueError(f"Cannot uniquely match mission in {session}. Supply the actual level seed via --seed.")
    name, source["line"], seed = events[0]
    source["log"] = re.sub(r"(-[0-9a-fA-F]{8})-.*\.txt$", r"\1-*.txt", name)
    return seed, start


def extract_seed(capture: Path, hellforge_root: Path | None = None, *, config=None) -> dict:
    """Link one archived mission to its actual level log, never a minimap preview."""
    source = _capture_link(capture)
    if hellforge_root is None:
        game = _json(Path(__file__).with_name("settings.json"))["game"]
        hellforge_root = Path(game).parent
    seed, start_file = _locate_event(Path(capture), Path(hellforge_root), source)
    result = _report(seed, config=config)
    result["source"] = source
    if not start_file.is_file():
        return result
    bodies = start_file.parent
    start = _json(start_file)
    # Do not export participant IDs or any other profile data.
    result["mission"] = {k: start[k] for k in (
        "planetIndex", "warId", "regionIndex", "operationId", "missionIndex", "territoryIndex",
    ) if k in start}
    ops = [(path, op) for path in bodies.glob("*-Operation_Create.json")
           for op in _json(path)["operations"]
           if op["id"] == start["operationId"] and op["planetIndex"] == start["planetIndex"]
           and op["warId"] == start["warId"]]
    if len(ops) == 1:
        path, op = ops[0]
        source["operation_create"] = path.name
        result["operation"] = {k: op[k] for k in (
            "operationSettingsId", "jointOperationId", "type", "id", "seed", "race", "warId",
            "placementNodeIndex", "campaignId", "planetIndex", "difficulty",
        ) if k in op}
        fields = result["fields"]
        checks = result["cross_checks"]
        for key in ("race", "difficulty"):
            checks[key] = fields[key] == op[key]
        if start["missionIndex"] in (0, 1, 2):
            predicted = objectives.mission_seed(op["seed"], start["missionIndex"])
            checks["mission_seed_from_operation"] = predicted == fields["mission_seed"]
            recipe = dict(operation_seed=op["seed"], mission_index=start["missionIndex"],
                          difficulty=op["difficulty"], **{k: fields[k] for k in (
                              "mission_id", "planet_settings", "flag_c5", "effect_ids")})
            if "operationSettingsId" in op:
                try:
                    inputs = op["operationSettingsId"], op["difficulty"], op["seed"], start["missionIndex"]
                    if config and config.mission_rules:
                        flags = config.region_flags(fields["planet_settings"], fields["flag_c5"], fields["effect_ids"])
                        mission_id, predicted = config.mission_rules.operation(*inputs, flags)
                        checks["mission_seed_from_operation"] = predicted == fields["mission_seed"]
                    else:
                        mission_id = objectives.operation_mission_id(*inputs)
                except ValueError as exc:
                    result["unsupported_operation"] = str(exc)
                else:
                    checks["mission_id_from_operation"] = mission_id == fields["mission_id"]
                    del recipe["mission_id"]
                    recipe["operation_settings_id"] = op["operationSettingsId"]
            if not config and fields["planet_settings"] not in _PLANETS:
                recipe["planet_name_id"] = fields["planet_name_id"]
            try:
                derived = derive_fields(recipe, config=config)
            except ValueError as exc:
                result["unsupported_recipe"] = str(exc)
            else:
                result["recipe"] = recipe
                checks["objective_ids_from_recipe"] = derived["objective_ids"] == fields["objective_ids"]
                checks["full_seed_from_recipe"] = encode_seed(derived) == result["seed"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--capture", type=Path, help="Capture directory for the session link")
    inputs.add_argument("--seed", help="Hex seed or path to JSON containing F3FB fields")
    parser.add_argument("--hellforge", type=Path, help="Override the HellForge root from settings.json")
    parser.add_argument("--config", type=Path, help="Read planet IDs and prepared mission rules")
    parser.add_argument("--output", type=Path, help="JSON report path (default stdout)")
    args = parser.parse_args()
    try:
        config = None
        if args.config:
            from generation_config import GenerationConfig
            config = GenerationConfig(args.config/"data")
        result = (extract_seed(args.capture, args.hellforge, config=config) if args.capture
                  else _report(load_seed(args.seed, config=config), config=config))
        text = json.dumps(result, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8")
        else:
            print(text)
    except (KeyError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
