#pragma once

#include <hellforge_mod.h>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

// Read-only, build 25480438. Call on the game thread. Only owned values
// leave this function: never retain a level, program or label address.
namespace hd2_progress {
// Build 25480438 has two independent generators. The war table uses the
// manager embedded immediately after Game::level, not the mission level.
constexpr uintptr_t preview_manager = offsetof(HfGame, level) + sizeof(uintptr_t);
static_assert(preview_manager == 0xae290);

struct Preview {
    uint32_t state{}, length{};
    char text[512]{};
    float radius_m{};
};

struct Snapshot {
    bool valid{}, preview{};
    uint32_t initial_seed{}, seed{}, restarts{}, difficulty{};
    // cursor counts completed steps. It indexes the current (possibly
    // waiting) pass until cursor == count. It is not a time estimate.
    uint32_t cursor{}, count{}, op = UINT32_MAX;
    char name[128]{};
    // Optional live counters. Zero also means not yet available. Locations
    // include placed terrain stamps, not just objectives or POIs.
    float radius_m{};
    uint32_t route_cells{}, locations{};
    uint8_t descriptor[0xe8]{};
    bool has_descriptor{};
};

namespace detail {
template<class T>
inline bool read(const HfApi* api, uintptr_t base, uintptr_t offset, T& result) noexcept {
    return base >= 0x10000 && base <= UINTPTR_MAX - offset - sizeof(T) &&
           !api->read(base + offset, &result, sizeof(T));
}

constexpr uintptr_t stride = 0x19b0;
constexpr uintptr_t end = 256 * stride;

// Same program and ownership checks as generation.h and water.h. Fetch
// the cursor and context in a single small read, never scan all passes.
struct Program {
    uint32_t count, cursor;
    uintptr_t scratch, settings, hash, owner, collision, arena;
    uintptr_t reserved[5], self;
};
static_assert(offsetof(Program, owner) == 0x20 && offsetof(Program, arena) == 0x30 &&
              offsetof(Program, self) == 0x60);

inline bool pass_name(const HfApi* api, uintptr_t label, char (&name)[128]) noexcept {
    if (!read(api, label, 0, name)) return false;
    for (size_t i = 0; i < sizeof(name); ++i) {
        const char c = name[i];
        if (!c) {
            std::memset(name + i, 0, sizeof(name) - i);
            return i != 0;
        }
        if (!(c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z'))) return false;
    }
    return false;
}
} // namespace detail

inline Preview card(const HfApi* api, HfMod* mod) noexcept {
    using namespace detail;
    const auto game = reinterpret_cast<uintptr_t>(hf_global_Game(mod));
    Preview v;
    // State zero leaves the last bytes in the buffer. The length excludes
    // any terminator and the writer does not promise to write one.
    if (!read(api, game, preview_manager+0x10, v.state) || v.state < 1 || v.state > 3 ||
        !read(api, game, preview_manager+0x228, v.length) || v.length < 80 ||
        v.length >= sizeof(v.text) ||
        api->read(game+preview_manager+0x28, v.text, v.length)) return {};
    float r{};
    if (v.state == 3 && read(api, game, preview_manager+0x240, r) &&
        std::isfinite(r) && r>0 && r<=1) v.radius_m = r*1024;
    uint32_t check{};
    if (!read(api, game, preview_manager+0x10, check) || check!=v.state ||
        !read(api, game, preview_manager+0x228, check) || check!=v.length) return {};
    if (v.text[v.length-1]==0) --v.length;
    if (v.length % 2) return {};
    return v;
}

inline Snapshot sample(const HfApi* api, HfMod* mod, uint32_t state) noexcept {
    using namespace detail;
    if (state != HF_STATE_PREPARE_MISSION && state != HF_STATE_SHIP) return {};
    if (!mod || !api || HF_API(mod) != api || api->version < 20 ||
        api->size < offsetof(HfApi, global) + sizeof(api->global) ||
        !api->global || !api->read || !api->build_id) return {};
    const char* build = api->build_id();
    if (!build || std::strcmp(build, "25480438")) return {};

    const auto game = reinterpret_cast<uintptr_t>(hf_global_Game(mod));
    uintptr_t level{}, list{};
    uint8_t preview{};
    // The ship may expose no active preview at all. Never treat a retained
    // mission generator as the next preview or a preview as a mission.
    const uintptr_t location = state == HF_STATE_SHIP ? preview_manager+8 : offsetof(HfGame, level);
    if (!read(api, game, location, level) ||
        !read(api, level, 0xf950, preview) || preview != (state == HF_STATE_SHIP) ||
        !read(api, level, 0x2a8, list)) return {};
    Program p{};
    if (!read(api, list, end, p) || !p.count || p.count > 256 || p.cursor > p.count ||
        p.self != list || p.owner != level || p.settings != level + 0x2d20) return {};

    Snapshot s{};
    s.preview = preview != 0;
    s.cursor = p.cursor;
    s.count = p.count;
    if (!read(api, level, 8, s.initial_seed) || !read(api, level, 0xf0, s.seed) ||
        !read(api, level, 0xf954, s.restarts)) return {};
    // The first descriptor survives a retry. It is an in-memory structure,
    // not the wire-format F3FB string. Reading it is optional.
    s.has_descriptor = read(api, level, 8, s.descriptor) &&
                       !std::memcmp(s.descriptor, &s.initial_seed, sizeof(s.initial_seed));
    if (!s.has_descriptor) std::memset(s.descriptor, 0, sizeof(s.descriptor));
    if (s.cursor < s.count) {
        const auto step = list + stride * s.cursor;
        uintptr_t label{};
        if (!read(api, step, 0, s.op) || s.op >= 188 ||
            !read(api, step, 0x1988, label) || !pass_name(api, label, s.name)) return {};
    }

    // HfGame::level fields and HellForge difficulty_diag.c counters.
    // The separately allocated arena need not exist at the first sample.
    uint8_t difficulty{};
    float radius{};
    if (read(api, level, 0xf9, difficulty) && difficulty <= 11) s.difficulty = difficulty;
    if (read(api, level, 0x2d70, radius) && std::isfinite(radius) && radius > 0 && radius <= 1)
        s.radius_m = radius * 1024.f;
    uintptr_t block{};
    if (p.cursor && read(api, level, 0x2c8, block) && block && block == p.arena) {
        uint32_t n{};
        if (read(api, block, 0x11a71c0, n) && n <= 1024) s.route_cells = n;
        if (read(api, block, 0x11a7108, n) && n <= 65024) s.locations = n;
    }

    // A background job can advance the cursor or restart the generator
    // between reads. Drop the sample rather than combine two passes.
    uintptr_t current{};
    uint32_t progress[2]{}, seed{}, restarts{};
    if (!read(api, list, end, progress) || progress[0] != p.count || progress[1] != p.cursor ||
        !read(api, level, 0xf0, seed) || seed != s.seed ||
        !read(api, level, 0xf954, restarts) || restarts != s.restarts ||
        !read(api, level, 0x2a8, current) || current != list ||
        !read(api, game, location, current) || current != level) return {};
    s.valid = true;
    return s;
}
} // namespace hd2_progress
