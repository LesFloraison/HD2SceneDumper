#pragma once
// Read only on the SDK game thread. Mission generation settings survive the
// generation pass arena, so this does not retain any pointers between frames.
#include <windows.h>
#include <cfloat>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <locale>
#include <vector>
#include "hellforge_mod.h"
#include "hellforge_functions.h"
#include "hellforge_globals.h"

namespace hd2_water {
using Address = uintptr_t;

// SDK GenerateRouteCellVoronoi names pass+8 = level+0x2d20. In build
// 25480438 InitializeScatter and FinalizeScatter read the selected region
// and map-type entry at +0xb0/+0xc0 within that structure. The DataLibrary
// schema for 0x05d2d521 has eight inline 0xc4158b6a entries at +0x93c.
constexpr Address kSettings = 0x2d20, kEntryOffset = 0x93c, kEntrySize = 0x11c;
constexpr uint32_t kRegionSize = 0x1410;
struct Header {
    uint32_t magic, version, type, size, ptr64, reserved;
};
static_assert(sizeof(Header) == 24);

struct Settings {
    uint32_t regionIndex{}, entryIndex{}, environmentalEffectType{};
    float water{}, vista{}, cutoff{};
};

template<class T>
inline bool read(const HfApi* api, Address base, Address offset, T& value) {
    return base >= 0x10000 && base <= UINTPTR_MAX - offset - sizeof(T) &&
           api->read(base + offset, &value, sizeof(value)) == 0;
}

inline bool valid_region(const HfApi* api, Address p) {
    Header h{};
    return p >= sizeof(h) && read(api, p - sizeof(h), 0, h) &&
           h.magic == 0x444c444c && h.version == 1 && h.type == 0x05d2d521 &&
           h.ptr64 == 1 && h.size >= kRegionSize && h.size <= 0x1000000;
}

// A mission's table index from the seed is not a region index. Require the
// actual selected pointer, its registered record and the inline entry to agree.
inline const char* inspect(const HfApi* api, Address level, Settings& out) {
    out = {};
    Address region{}, entry{}, registry{}, table{};
    if (!read(api, level, kSettings + 0xb0, region) || !region ||
        !read(api, level, kSettings + 0xc0, entry) || !entry)
        return "selection_unavailable";
    if (!valid_region(api, region)) return "region_layout_mismatch";
    if (entry < region || entry - region < kEntryOffset ||
        entry - region >= kEntryOffset + 8*kEntrySize ||
        (entry - region - kEntryOffset) % kEntrySize) return "entry_mismatch";

    // lg+0x2d0 owns the loaded tables. Region roots at +0x58 are one-based.
    // The packed resource starts with a count, then an LDLD header per root.
    Address first[2]{};
    uint32_t count{};
    if (!read(api, level, 0x2d0, registry) || !read(api, registry, 0x58, table) ||
        !read(api, table, 0, first) || first[0] || !valid_region(api, first[1]) ||
        !read(api, first[1] - sizeof(Header) - sizeof(count), 0, count) ||
        !count || count > 1024) return "registry_unavailable";
    uint32_t match = 0;
    for (uint32_t i = 1; i <= count; ++i) {
        Address item{};
        if (!read(api, table, i * sizeof(item), item)) return "registry_unavailable";
        if (item == region) {
            if (match) return "registry_ambiguous";
            match = i;
        }
    }
    if (!match) return "region_not_registered";

    Settings value{};
    value.regionIndex = match;
    value.entryIndex = static_cast<uint32_t>((entry - region - kEntryOffset) / kEntrySize);
    if (!read(api, region, 0x08, value.environmentalEffectType) ||
        !read(api, region, 0x34, value.cutoff) || !read(api, region, 0x44, value.water) ||
        !read(api, region, 0x48, value.vista) || !std::isfinite(value.cutoff) ||
        !std::isfinite(value.water) || !std::isfinite(value.vista) ||
        std::abs(value.water) == FLT_MAX) return "invalid_settings";
    out = value;
    return nullptr;
}

struct Runtime {
    float water{}, vista{}, ripple{}, cached{};
    bool enabled{};
};

// Resolve the current water_surface shading component by its entity, name,
// template path and typed property keys. These are CPU values, prior to any
// view-dependent blending. Reference: run37 water_replay/property_bridge.
inline bool properties(const HfApi* api, Address blob, Runtime& out) {
    struct Info { uint32_t bytes, count, stringBytes, strings; } h{};
    struct Variant { uint32_t type, flags, value, reserved; };
    if (!read(api, blob, 0, h) || h.bytes > 65536 || h.count < 5 || h.count > 256 ||
        h.strings < 16 + 20*h.count || h.strings > h.bytes || h.stringBytes > h.bytes - h.strings)
        return false;
    // Variant records immediately follow the key array. The third header
    // word counts string storage, including padding, not the value offset.
    const auto records = 16 + 4*h.count;
    // Property keys mix MurmurHash64A(name, 0) >> 32 using 0x5bd1e995.
    constexpr uint32_t keys[]{0x7967c8fd, 0x5df9f437, 0x3e55a6b4, 0xbffd095a, 0x8e63db56};
    Variant values[5]{};
    for (uint32_t i = 0; i < h.count; ++i) {
        uint32_t key{};
        if (!read(api, blob, 16 + 4*i, key)) return false;
        for (unsigned n = 0; n < 5; ++n) {
            if (keys[n] != key) continue;
            if (values[n].type || !read(api, blob, records + 16*i, values[n]) ||
                values[n].type != (n == 4 ? 3u : n == 1 ? 1u : 2u)) return false;
        }
    }
    for (const auto& v : values) if (!v.type) return false;
    constexpr char path[] = "core/stingray_renderer/shading_environment_components/water_surface";
    char name[sizeof(path)]{};
    const auto offset = values[4].value & 0xffffu, capacity = values[4].value >> 16;
    if (capacity < sizeof(path) || offset < h.strings || offset + capacity > h.bytes ||
        !read(api, blob, offset, name) || std::memcmp(name, path, sizeof(name))) return false;
    if (values[1].value > 1) return false;
    out.enabled = values[1].value != 0;
    std::memcpy(&out.water, &values[0].value, 4);
    std::memcpy(&out.vista, &values[2].value, 4);
    std::memcpy(&out.ripple, &values[3].value, 4);
    return std::isfinite(out.water) && std::isfinite(out.vista) && std::isfinite(out.ripple) &&
           std::abs(out.water) != FLT_MAX;
}

inline const char* component(const HfApi* api, Address module, Address world, Runtime& out) {
    // Current CollectMinimapScatter helper passes this water state as the
    // first argument at game+0xf5a10d. Reject any other world's component.
    Address state{}, manager{}, owner{}, table{}, names{}, links{}, propertiesByIndex{};
    uint32_t tag{}, entity{}, slots{}, buckets{}, used{};
    if (!read(api, module, 0x347ce48, state) || !read(api, state, 0x10, tag) ||
        tag != 0xa0b9a4b0 || !read(api, state, 8, manager) || !manager ||
        !read(api, state, 0x30, entity) || !read(api, state, 0x40, out.cached) ||
        !std::isfinite(out.cached)) return "water_state_unavailable";
    if (!read(api, world, 0x230c78, owner) || owner != manager) return "world_mismatch";
    if (!read(api, manager, 0x90, slots) || !slots || slots > (1u<<22) ||
        !read(api, manager, 0x98, table) || !read(api, manager, 0xa8, used) || !used || used > slots ||
        !read(api, manager, 0xac, buckets) || !buckets || buckets > slots ||
        !read(api, manager, 0xd0, names) || !read(api, manager, 0xd8, links) ||
        !read(api, manager, 0xe8, propertiesByIndex)) return "entity_table_unavailable";
    struct Slot { uint32_t entity, index, next; };
    uint32_t slot = entity % buckets, index = 0;
    for (unsigned n = 0; n < 128 && slot < slots; ++n) {
        Slot item{};
        if (!read(api, table, slot * sizeof(Slot), item) ||
            (item.next >= slots && item.next != 0x7fffffff)) break;
        if (item.entity == entity) { index = item.index; break; }
        slot = item.next;
    }
    for (unsigned n = 0; n < 128 && index && index < (1u<<22); ++n) {
        uint32_t key{};
        if (!read(api, names, index * 4, key)) break;
        if (key == 0x54198c42) { // "Water Surface"
            Address blob{};
            if (!read(api, propertiesByIndex, index * 8, blob) || !properties(api, blob, out))
                return "property_mismatch";
            return nullptr;
        }
        if (!read(api, links, index * 4, index)) break;
    }
    return "water_component_unavailable";
}

// The pass table can disappear before landing. Keep one owned texture and
// scene identifiers only. All engine addresses are reacquired each callback.
constexpr Address kStride = 0x19b0, kEnd = 256 * kStride, kCtx = kEnd + 8;
constexpr size_t kSamples = 1024 * 1024;
struct Probe {
    uint32_t count{}, cursor{}, index = UINT32_MAX;
    bool released = false;
};
struct Texture { uint32_t width, height, format, unused; Address data; };
static_assert(sizeof(Texture) == 24);

inline const char* context(const HfApi* api, Address level, Address world, Probe& probe,
                           Address& block) {
    if (!world) return "main_world_unavailable";
    if (!read(api, level, 0x2c8, block)) return "generation_block_read_failed";
    if (!block) { probe.released = true; return "generation_block_empty"; }
    uint32_t progress[2]{};
    if (!read(api, block, kEnd, progress)) return "task_count_read_failed";
    probe.count = progress[0];
    probe.cursor = progress[1];
    if (!probe.count && !probe.cursor) { probe.released = true; return "task_table_empty"; }
    if (!probe.count || probe.count > 256) return "task_count_invalid";
    if (probe.cursor > probe.count) return "task_cursor_invalid";
    Address settings{}, owner{}, taskWorld{}, self{};
    if (!read(api, block, kCtx + 8, settings)) return "pass_settings_read_failed";
    if (settings != level + kSettings) return "pass_settings_mismatch";
    if (!read(api, block, kCtx + 0x18, owner)) return "pass_level_read_failed";
    if (owner != level) return "pass_level_mismatch";
    if (!read(api, block, kCtx + 0x40, taskWorld)) return "pass_world_read_failed";
    if (taskWorld != world) return "pass_world_mismatch";
    if (!read(api, block, kCtx + 0x58, self)) return "pass_block_read_failed";
    if (self != block) return "pass_block_mismatch";
    return nullptr;
}

// Inspect the full table once to find the finalizer, then wait on cursor
// only. Repeat the name and uniqueness check before trusting its output.
inline const char* locate(const HfApi* api, Address block, Probe& probe) {
    constexpr char finalizer[] = "generate_water_finalize";
    for (uint32_t i = 0; i < probe.count; ++i) {
        uint32_t op{};
        Address label{};
        char name[sizeof(finalizer)]{};
        if (!read(api, block, kStride * i, op)) return "task_table_unavailable";
        // Older archived mission tables use op 10. Never trust an opcode
        // alone: the actual task label must exactly identify the producer.
        if (op != 10 && op != 11) continue;
        if (!read(api, block, kStride * i + 0x1988, label) || !read(api, label, 0, name))
            return "task_label_unavailable";
        if (std::memcmp(name, finalizer, sizeof(name))) continue;
        if (probe.index != UINT32_MAX) return "multiple_finalizers";
        probe.index = i;
    }
    if (probe.index == UINT32_MAX) return "finalizer_unavailable";
    return probe.cursor <= probe.index ? "finalizer_not_reached" : nullptr;
}

inline const char* describe(const HfApi* api, Address task, Texture& t) {
    Address tickets{}, result{};
    uint32_t pending{};
    if (!read(api, task, 0, tickets) || !read(api, tickets, 4, pending))
        return "finalizer_ticket_unavailable";
    if (pending) return "finalizer_pending";
    if (!read(api, task, 0x18, result) || !read(api, result, 8, t))
        return "height_descriptor_unavailable";
    if (t.width != 1024 || t.height != 1024) return "height_size_mismatch";
    if (t.format != 22) return "height_format_mismatch";
    if (t.data < 0x10000 || t.data > UINTPTR_MAX - 2 * kSamples)
        return "height_data_invalid";
    return nullptr;
}

inline const char* copy_surface(const HfApi* api, Address task, std::vector<uint16_t>& pixels) {
    Texture t{}, after{};
    if (auto problem = describe(api, task, t)) return problem;
    std::vector<uint16_t> copy(kSamples);
    for (size_t i = 0; i < copy.size(); i += 512 * 1024)
        if (api->read(t.data + 2 * i, copy.data() + i, 1024 * 1024)) return "height_read_failed";
    if (describe(api, task, after) || t.data != after.data) return "height_source_changed";
    pixels.swap(copy);
    return nullptr;
}

inline const char* world_state(const HfApi* api, HfMod* mod, Address& module,
                               Address& level, Address& world) {
    size_t bytes{};
    const auto build = api->build_id();
    module = api->module_base("game.dll", &bytes);
    if (!build || std::strcmp(build, "25480438") || !module || bytes != 0x4744000)
        return "unsupported_build";
    if (!read(api, Address(hf_global_Game(mod)), offsetof(HfGame, level), level) || !level)
        return "level_unavailable";
    if (api->function) {
        const auto mainWorld = hf_fn_MainWorld(mod);
        if (mainWorld) world = Address(mainWorld());
    }
    return nullptr;
}

// No persistent engine pointers or inferred mission seed. Verify the same
// region and map settings plus the first four world-owned level resources
// and their exact transforms. Require distinct placements and nontrivial
// IDs, so an empty preview world cannot supply this signature.
struct Signature {
    Settings settings{};
    struct Stamp { uint64_t id; float pose[16]; } stamps[4]{};
    static_assert(sizeof(Stamp) == 72);

    bool matches(const Signature& other) const {
        const auto& a = settings;
        const auto& b = other.settings;
        return a.regionIndex == b.regionIndex && a.entryIndex == b.entryIndex &&
               a.environmentalEffectType == b.environmentalEffectType &&
               a.water == b.water && a.vista == b.vista && a.cutoff == b.cutoff &&
               !std::memcmp(stamps, other.stamps, sizeof(stamps));
    }

    bool collect(const HfApi* api, Address world, const Settings& selected) {
        struct Levels { uint32_t count, capacity; Address data; } levels{};
        Address entries[4]{};
        if (!read(api, world, 0x230588, levels) || levels.count < 4 ||
            levels.count > levels.capacity || levels.count > 131072 ||
            !read(api, levels.data, 0, entries)) return false;
        settings = selected;
        bool different = false;
        for (unsigned i = 0; i < 4; ++i) {
            auto& stamp = stamps[i];
            Address owner{};
            if (!read(api, entries[i], 0x18, owner) || owner != world ||
                !read(api, entries[i], 0x358, stamp.id) || !stamp.id ||
                !read(api, entries[i], 0x20, stamp.pose) ||
                stamp.pose[3] || stamp.pose[7] || stamp.pose[11] || stamp.pose[15] != 1) return false;
            for (float v : stamp.pose) if (!std::isfinite(v)) return false;
            if (stamp.pose[12] != stamps[0].pose[12] || stamp.pose[13] != stamps[0].pose[13])
                different = true;
        }
        return different;
    }
};

struct Observer {
    uint32_t phase{}, polls{}, scans{}, hint = UINT32_MAX;
    uint64_t next{};
    const char* status = "idle";
    Signature signature{};
    std::vector<uint16_t> pixels;
};
inline Observer observer;

// MenuSoundUpdate dispatches SDK callbacks before game update. A pass need
// not overlap any callback. Bound polling to 10 Hz, 120 s of preparation
// and 20 s of mission time, with no repeated full scans while waiting.
inline void observe(const HfApi* api, HfMod* mod, uint32_t state, uint64_t now = GetTickCount64()) {
    auto& o = observer;
    if (state != HF_STATE_PREPARE_MISSION && state != HF_STATE_MISSION) {
        if (o.phase) o = {};
        return;
    }
    if (o.phase != state) {
        if (state != HF_STATE_MISSION || o.phase != HF_STATE_PREPARE_MISSION) o = {};
        o.phase = state;
        o.next = 0;
        o.polls = o.scans = 0;
        o.hint = UINT32_MAX;
    }
    if (now < o.next || !o.pixels.empty() || o.scans >= 4 ||
        o.polls >= (state == HF_STATE_PREPARE_MISSION ? 1200u : 200u)) return;
    o.next = now + 100;
    ++o.polls;
    Address module{}, level{}, world{}, block{};
    Probe p{};
    o.status = world_state(api, mod, module, level, world);
    if (o.status) return;
    o.status = context(api, level, world, p, block);
    if (o.status) return;
    if (!p.cursor || (o.hint < p.count && p.cursor <= o.hint)) {
        o.status = "finalizer_not_reached";
        return;
    }
    ++o.scans;
    o.status = locate(api, block, p);
    if (o.status) {
        if (p.index < p.count) o.hint = p.index;
        return;
    }
    Settings settings{};
    o.status = inspect(api, level, settings);
    if (o.status) return;
    if (!o.signature.collect(api, world, settings)) { o.status = "scene_identity_unavailable"; return; }
    o.status = copy_surface(api, block + kStride * p.index + 8, o.pixels);
    if (!o.status) o.status = state == HF_STATE_PREPARE_MISSION ? "saved_in_prepare" : "saved_in_mission";
}

inline const char* save_surface(const std::filesystem::path& dir, const std::vector<uint16_t>& pixels) {
    if (pixels.size() != kSamples) return "height_size_mismatch";
    std::ofstream file(dir / L"water_height.u16", std::ios::binary | std::ios::trunc);
    file.write(reinterpret_cast<const char*>(pixels.data()), pixels.size() * 2);
    file.close();
    return file.good() ? nullptr : "height_write_failed";
}

// Region water_level is the clear value for generation. It does not include
// area-specific changes, removal planes, shader waves or runtime overrides.
inline bool capture(const std::filesystem::path& dir, const HfApi* api, HfMod* mod) {
    Settings settings{};
    Runtime runtime{};
    Address module{}, level{}, world{}, block{};
    const char* unavailable = world_state(api, mod, module, level, world);
    const char* error = unavailable ? unavailable : inspect(api, level, settings);
    const char* runtimeError = unavailable ? unavailable : component(api, module, world, runtime);
    Probe p{};
    std::vector<uint16_t> current;
    const char* live = unavailable ? unavailable : context(api, level, world, p, block);
    if (!live) live = locate(api, block, p);
    if (!live) live = copy_surface(api, block + kStride * p.index + 8, current);
    const char* heightError = live;
    const char* source = "unavailable";
    if (!live) {
        heightError = save_surface(dir, current);
        if (!heightError) source = "current_pass";
        // A later F9 may find that the generator has released its table.
        // Never let it fall back to a texture older than this observation.
        observer.pixels.clear();
        if (observer.phase == HF_STATE_MISSION) {
            Signature signature{};
            if (!heightError && !error && api->game_state && api->game_state(mod) == HF_STATE_MISSION &&
                signature.collect(api, world, settings)) {
                observer.signature = signature;
                observer.pixels.swap(current);
                observer.status = "saved_at_capture";
            } else {
                observer.status = heightError ? heightError : "scene_identity_unavailable";
            }
        }
    } else if (p.released && !observer.pixels.empty()) {
        Signature signature{};
        if (observer.phase != HF_STATE_MISSION || !api->game_state ||
            api->game_state(mod) != HF_STATE_MISSION || error ||
            !signature.collect(api, world, settings) || !observer.signature.matches(signature)) {
            heightError = "cached_scene_mismatch";
            observer.pixels.clear();
            observer.status = heightError;
        } else {
            heightError = save_surface(dir, observer.pixels);
            if (!heightError) source = "same_mission_completed_pass";
        }
    }
    std::ofstream file(dir / L"water.json", std::ios::binary | std::ios::trunc);
    file.imbue(std::locale::classic());
    file << std::setprecision(9) << "{\"version\":1,\"status\":\""
         << (error ? error : "ok") << "\"";
    if (!error) {
        file << ",\"source\":\"selected_region_settings\",\"region_index\":" << settings.regionIndex
             << ",\"entry_index\":" << settings.entryIndex
             << ",\"environmental_effect_type\":" << settings.environmentalEffectType
             << ",\"water_level_m\":" << settings.water
             << ",\"water_cutoff_ridge_level_m\":" << settings.cutoff
             << ",\"vista_water_level_m\":";
        if (settings.vista == FLT_MAX) file << "null";
        else file << settings.vista;
    }
    file << ",\"runtime_status\":\"" << (runtimeError ? runtimeError : "ok") << "\"";
    if (runtimeError) file << ",\"runtime_water_z_m\":null,\"water_enabled\":null";
    else {
        file << ",\"runtime_source\":\"water_surface_cpu_component\""
             << ",\"runtime_water_z_m\":" << runtime.water
             << ",\"water_enabled\":" << (runtime.enabled ? "true" : "false")
             << ",\"cached_water_z_m\":" << runtime.cached
             << ",\"ripple_speed\":" << runtime.ripple
             << ",\"runtime_vista_water_z_m\":";
        if (runtime.vista == FLT_MAX) file << "null";
        else file << runtime.vista;
    }
    file << ",\"surface_status\":\"" << (heightError ? heightError : "ok") << "\""
         << ",\"surface_source\":\"" << source << "\""
         << ",\"surface_live_status\":\"" << (live ? live : "ok") << "\""
         << ",\"surface_observer_status\":\"" << (observer.status ? observer.status : "unavailable") << "\""
         << ",\"surface_task_count\":" << p.count << ",\"surface_task_cursor\":" << p.cursor
         << ",\"surface_finalizer_index\":";
    if (p.index == UINT32_MAX) file << "null";
    else file << p.index;
    if (heightError) file << ",\"surface_height_file\":null";
    else file << ",\"surface_height_file\":\"water_height.u16\",\"surface_width\":1024,"
                 "\"surface_height\":1024,\"surface_extent_m\":2048,\"surface_row_zero\":\"+Y\","
                 "\"surface_scale_m\":1000,\"surface_offset_m\":-500";
    file << "}\n";
    file.close();
    if (!file) api->log(mod, "Water settings write failed");
    else if (error) api->log(mod, "Water settings unavailable: %s", error);
    else api->log(mod, "Region %u, map entry %u, configured water level %.6g m",
                  settings.regionIndex, settings.entryIndex, settings.water);
    api->log(mod, "Water CPU component=%s, height texture=%s",
             runtimeError ? runtimeError : "ok", heightError ? heightError : "ok");
    return file.good() && (!error || !runtimeError || !heightError);
}
} // namespace hd2_water
