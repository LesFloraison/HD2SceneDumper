#pragma once

#include <hellforge_mod.h>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace hd2_panel {
struct Landing {
    bool valid{};
    float x{}, y{};
};

// Build 25480438. Poll on the game thread during briefing/loadout only.
// Mirror the active selection checks in 0x12D1EE0 and 0x12D1F90. The
// normal mission path at 0x146FB2B passes these values as (x,y,0).
// This is a selected point, not a hover cursor or the eventual impact.
inline Landing landing(const HfApi* api, HfMod* mod) noexcept {
    if (!api || !mod || HF_API(mod) != api || api->version < 20 ||
        api->size < offsetof(HfApi, global) + sizeof(api->global) ||
        !api->module_base || !api->build_id || !api->read) return {};
    const char* build = api->build_id();
    if (!build || std::strcmp(build, "25480438")) return {};

    size_t size{};
    const auto base = api->module_base("game.dll", &size);
    if (size != 0x4744000 || base < 0x10000 || base > UINTPTR_MAX - size) return {};
    const auto cell = base + 0x347cee8;
    uintptr_t manager{};
    if (api->read(cell, &manager, sizeof manager) ||
        manager < 0x10000 || manager > UINTPTR_MAX - 0x17a2bc) return {};

    struct Selection {
        int32_t current;
        uint32_t unused[2];
        int32_t first;
        uint32_t second, other;
        uint8_t selected, padding[3];
        float x, y;
    } s{}, check{};
    static_assert(offsetof(Selection, selected) == 0x18 && sizeof(Selection) == 0x24);
    const auto slot = manager + 0x17a298;
    if (api->read(slot, &s, sizeof s) || s.current < 0 || s.first < 0 || !s.selected ||
        !std::isfinite(s.x) || !std::isfinite(s.y) ||
        std::abs(s.x) > 1024.f || std::abs(s.y) > 1024.f) return {};

    // A selection may outlive its row. Read the bounded table in batches
    // and recheck the selected keys, point and owner before publishing.
    struct Row {
        uint32_t unused[11];
        int32_t first;
        uint32_t skip[3], second, tail[3];
    } rows[32];
    static_assert(offsetof(Row, first) == 0x2c && offsetof(Row, second) == 0x3c &&
                  sizeof(Row) == 0x4c && 0xf9a10 + 330 * sizeof(Row) == 0xffc08);
    uint32_t count{};
    if (api->read(manager + 0xffc08, &count, sizeof count) || !count || count > 330) return {};
    for (uint32_t at = 0; at < count; at += 32) {
        const auto take = count - at < 32 ? count - at : 32;
        if (api->read(manager + 0xf9a10 + at * sizeof(Row), rows, take * sizeof(Row))) return {};
        for (uint32_t i = 0; i < take; ++i) {
            if (rows[i].first != s.first || rows[i].second != s.second) continue;
            uintptr_t owner{};
            uint32_t current_count{};
            if (api->read(slot, &check, sizeof check) || !check.selected ||
                check.current != s.current || check.first != s.first || check.second != s.second ||
                check.x != s.x || check.y != s.y ||
                api->read(manager + 0xffc08, &current_count, sizeof current_count) ||
                current_count != count || api->read(cell, &owner, sizeof owner) || owner != manager) return {};
            return {true, s.x, s.y};
        }
    }
    return {};
}
} // namespace hd2_panel
