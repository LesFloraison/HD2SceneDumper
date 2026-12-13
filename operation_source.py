"""Derive unmodified offline mission inputs directly from the two requests and static war data."""
import argparse
import json
from pathlib import Path
import re

from generation_config import GenerationConfig
from generation_seed import derive_fields, encode_seed


def frozen_war(path):
    """Read the local backend's embedded public JSON without executing it."""
    raw = path.read_bytes()
    if path.suffix.lower() == ".json":
        doc = json.loads(raw)
        return doc.get("snapshot", doc)
    matches = re.finditer(rb'\{"scope":"Public galactic war data \(war ', raw)
    result = None
    for match in matches:
        chunk = raw[match.start():match.start()+2**20].decode("utf-8", errors="replace")
        doc, _ = json.JSONDecoder().raw_decode(chunk)
        if result is not None and doc != result:
            raise ValueError("Conflicting frozen wars. Supply the matching JSON snapshot")
        result = doc
    if result is None:
        raise ValueError("Frozen war JSON not found in the local backend")
    return result


def _one(rows, **criteria):
    found = [row for row in rows if all(row[k] == v for k, v in criteria.items())]
    if len(found) != 1:
        raise ValueError(f"Expected one record matching {criteria}")
    return found[0]


def _no_effects(war, index):
    """Only resolve an empty modifier set when no supplied source contributes."""
    info, status = war["warInfo"], war["status"]
    if (info["planetPermanentEffects"] or status["activeElectionPolicyEffects"]
            or any(r["index"] == index for r in status["planetActiveEffects"])
            or any(r["planetIndex"] == index for r in status["planetEvents"])
            or any(r["planetIndex"] == index and r["activeEffectIds"] for r in status["spaceStations"])
            or any(r["effectIds"] and (not r["planetIndices"] or index in r["planetIndices"])
                   for r in status["globalEvents"])):
        raise ValueError("Active modifiers require explicit ordered effect IDs")
    return []


def derive_inputs(config, create, start, war, *, effects=None, mission_ms=None, view_ms=None, slots=None):
    """No descriptor, map, player identifier or captured world enters these calculations."""
    info, status = war["warInfo"], war["status"]
    if any(d["warId"] != start["warId"] for d in (info, status, war)):
        raise ValueError("Operation and war IDs do not agree")
    planet = start["planetIndex"]
    op = _one(create["operations"], id=start["operationId"], planetIndex=planet, warId=start["warId"])
    index = start["missionIndex"]
    mission = _one(op["missions"], index=index)
    if op["type"] != 0 or op["jointOperationId"] != -1 or start["regionIndex"] != -1 or mission["type"] != 1:
        raise ValueError("Expected an ordinary mission outside a special region")
    settings = _one(info["planetInfos"], index=planet)["settingsHash"]
    territory = start["territoryIndex"]
    cell = config.territory(settings, territory)
    recipe = dict(operation_seed=op["seed"], mission_index=index, difficulty=op["difficulty"],
                  operation_settings_id=op["operationSettingsId"], planet_settings=settings,
                  flag_c5=int(cell.u32(0x78) != 0),
                  effect_ids=_no_effects(war, planet) if effects is None else effects)
    fields = derive_fields(recipe, config=config)
    if fields["race"] != op["race"] or fields["planet_name_id"] != config.planet(settings).u32(8):
        raise ValueError("Operation faction or planet name disagrees with the static data")
    result = dict(recipe=recipe, seed=encode_seed(fields), fields=fields,
                  effects_source="explicit" if effects is not None else "unmodified_war",
                  planet_index=planet, territory_index=territory)
    if mission_ms is not None or view_ms is not None or slots is not None:
        if (any(type(n) is not int or not 0 <= n <= 0xffffffff for n in (status["time"], mission_ms, view_ms))
                or mission_ms > view_ms):
            raise ValueError("Expected a session war clock and ordered mission and view milliseconds")
        ctx = dict(territory_index=territory, war_time_at_start=status["time"],
                   mission_start_elapsed_ms=mission_ms, view_elapsed_ms=view_ms)
        if slots is not None:
            if (not isinstance(slots, list) or any(type(i) is not int or not 0 <= i < 4 for i in slots)
                    or len(slots) != len(set(slots))):
                raise ValueError("Invalid active background slots")
            ctx["active_sky_slots"] = slots
        result["context"] = ctx
    return result


def request_options(parser):
    parser.add_argument("--war", type=Path, help="Local backend executable or matching war JSON")
    parser.add_argument("--effects", nargs="*", type=lambda s: int(s, 0), help="Explicit ordered game effect IDs")
    parser.add_argument("--mission-ms", type=int, help="Elapsed session time at mission start")
    parser.add_argument("--view-ms", type=int, help="Elapsed session time for the requested view")
    parser.add_argument("--active-slots", type=int, nargs="*", help="Occupied background slots at view time")


def read_requests(create, start, options):
    backend = options.war
    if not backend:
        settings = json.loads(Path(__file__).with_name("settings.json").read_bytes())
        backend = Path(settings["game"]).parent/"app/backend/HellForge.LocalBackend.exe"
    war = frozen_war(backend)
    inputs = derive_inputs(GenerationConfig(options.config/"data"), json.loads(create.read_bytes()),
                           json.loads(start.read_bytes()), war, effects=options.effects,
                           mission_ms=options.mission_ms, view_ms=options.view_ms, slots=options.active_slots)
    return inputs, war["status"]["time"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create", required=True, type=Path, help="Operation_Create request")
    parser.add_argument("--start", required=True, type=Path, help="Operation_Mission_Start request")
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    request_options(parser)
    parser.add_argument("--output", required=True, type=Path, help="New directory for source, recipe and optional context")
    args = parser.parse_args()
    try:
        inputs, _ = read_requests(args.create, args.start, args)
        args.output.mkdir(parents=True)
        for key in ("recipe", "context", "source"):
            if key == "source" or key in inputs:
                data = inputs if key == "source" else inputs[key]
                (args.output/(key+".json")).write_text(json.dumps(data, indent=2)+"\n", encoding="utf-8")
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(inputs["seed"])


if __name__ == "__main__":
    main()
