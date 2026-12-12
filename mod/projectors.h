#pragma once
#include <cstdio>
#include <ostream>
#include "hellforge_mod.h"
#include "hellforge_functions.h"

// Non-minimap terrain_projectors/*.unit in 25480438. A projector can be
// loaded without a live unit after the generation pass has finished.
inline void write_projectors(std::ostream& out, const HfApi* api, HfMod* mod) {
    static constexpr const char* names[] = {
        "arctic_coldrocky_planet_generic", "arctic_coldrocky_planet_specific",
        "arctic_planet_generic", "arctic_planet_specific", "bots_enemy_faction",
        "bug_hiveworld_planet_generic", "bug_hiveworld_planet_specific",
        "bugs_enemy_faction", "deciduous_autumn_planet_specific",
        "deciduous_planet_generic", "deciduous_planet_specific", "default_se_faction",
        "factory_city_scenario", "hive_world_scenario", "illuminate_enemy_faction",
        "magma_planet_generic", "magma_planet_specific", "moor_arid_planet_generic",
        "moor_arid_planet_specific", "moor_planet_generic", "moor_planet_specific",
        "moor_red_planet_specific", "moor_tundra_planet_specific", "oasis_planet_specific",
        "primordial_dead_planet_specific", "primordial_planet_generic",
        "primordial_planet_specific", "sandy_mineral_planet_generic",
        "sandy_mineral_planet_specific", "sandy_moon_planet_specific",
        "sandy_planet_generic", "sandy_planet_specific", "savanna_planet_generic",
        "savanna_planet_specific", "super_earth_city_scenario", "super_earth_planet_specific",
        "swamp_haunted_planet_generic", "swamp_haunted_planet_specific",
        "swamp_planet_generic", "swamp_planet_specific"
    };
    out << '[';
    if (api && api->resource_hash && mod) {
        if (const auto loaded = hf_fn_CanGetResource(mod)) {
            const auto unit = api->resource_hash("unit");
            bool comma = false;
            for (const char* name : names) {
                char path[160];
                std::snprintf(path, sizeof(path),
                    "content/env_shared/assets/terrain_projectors/%s_projector", name);
                if (!loaded(unit, api->resource_hash(path))) continue;
                out << (comma ? ",\"" : "\"") << name << "_projector\"";
                comma = true;
            }
        }
    }
    out << ']';
}
