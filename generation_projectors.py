"""Resolve terrain projector units by the IDs in the two static LDLD tables."""
from stingray_hash import id_string64


# This dictionary decodes names for the UE importer. The choice of resources
# comes from LevelGenerationPlanetData and LevelGenerationSettings, including
# planets whose scatter presets and terrain materials have different names.
_STEMS = (
    "arctic", "arctic_coldrocky", "bug_hiveworld", "deciduous", "deciduous_autumn",
    "magma", "moor", "moor_arid", "moor_red", "moor_tundra", "oasis", "primordial",
    "primordial_dead", "sandy", "sandy_mineral", "sandy_moon", "savanna", "super_earth",
    "swamp", "swamp_haunted",
)
_NAMES = {f"{stem}_planet_{kind}" for stem in _STEMS for kind in ("generic", "specific")}
_NAMES.update(("default_se_faction", "bugs_enemy_faction", "bots_enemy_faction",
               "illuminate_enemy_faction", "super_earth_city_scenario",
               "factory_city_scenario", "hive_world_scenario"))
_UNITS = {id_string64("content/env_shared/assets/terrain_projectors/" + name + "_projector"):
          name + "_projector" for name in _NAMES}


def projectors(config, fields):
    planet = config.planet(fields["planet_settings"])
    settings, = config.records("generation_settings")
    enemies = [row for row in settings.array(0x1b0, 32) if row.u32(0) == fields["race"]]
    if len(enemies) != 1:
        raise ValueError("Expected one enemy projector for this faction")
    keys = [planet.u64(at) for at in (0x20, 0x28, 0x30)] + [enemies[0].u64(8)]
    # The scenario slot is separate from planet and faction layers.
    # Settings +0x1c0 stores (projector, map type, city variant). Both
    # factories and super cities use map type 2. A planet-only inventory
    # has no selected scenario yet.
    if "mission_id" in fields:
        _, region, mode = config.selection(fields)
        map_type = mode.u8(0x1d)
        scenarios = [s for s in settings.array(0x1c0, 16) if s.u8(8) == map_type]
        if scenarios:
            if len(scenarios) > 1:
                scenarios = [s for s in scenarios if s.u8(9) == region.u8(0x678)]
            if len(scenarios) != 1:
                raise ValueError("Ambiguous terrain scenario projector")
            keys.append(scenarios[0].u64(0))
    try:
        return sorted(_UNITS[k] for k in keys)
    except KeyError as exc:
        raise ValueError(f"Unresolved terrain projector 0x{exc.args[0]:016x}") from exc
