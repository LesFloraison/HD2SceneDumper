#pragma once
// Snapshot selected CPU shading components on the SDK game thread only.
// Multiple entities may contribute. None of the records identifies a final
// blended value, camera exposure, or renderer constant buffer.
#include <windows.h>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <locale>
#include <set>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>
#include "hellforge_mod.h"
#include "hellforge_functions.h"
#include "hellforge_globals.h"

namespace hd2_environment {
using Address = uintptr_t;
constexpr uint32_t kShading = 0xfe73c7dc, kTemplate = 0x8e63db56, kName = 0x31545b46;
constexpr uint32_t kIndexLimit = 1u << 22;

// The category and component names are upper halves of Stingray string IDs.
// Require both the selected template and the observed tags. A zero second
// tag means the template only requires the common shading_environment tag.
struct Definition {
    uint32_t hash, tag;
    const char *path, *name;
};
#define HD2_CORE_ENV "core/stingray_renderer/shading_environment_components/"
inline constexpr Definition definitions[] = {
    {0x338606a2, 0x00000000, "rendering/components/wind_shader_settings", "Wind Shader Settings"},
    {0x119f3392, 0x063924db, HD2_CORE_ENV "fog", "Fog"},
    {0xd620217b, 0x1ffeb4f1, HD2_CORE_ENV "snow_control", "Snow Control"},
    {0x60dd18dd, 0x8786c008, HD2_CORE_ENV "snow_resources", "Snow Resources"},
    {0x54198c42, 0xa0b9a4b0, HD2_CORE_ENV "water_surface", "Water Surface"},
    {0x0e6b016a, 0x00000000, "rendering/components/color_variation_1_base", "Color Variation 1 Base"},
    {0xbe31b300, 0x00000000, "rendering/components/color_variation_0_base", "Color Variation 0 Base"},
    {0xa96770a5, 0x00000000, "rendering/components/color_variation_2_base", "Color Variation 2 Base"},
    {0x5ecf3a22, 0x00000000, "rendering/components/color_variation_3_base", "Color Variation 3 Base"},
    {0x7ed378ef, 0x00000000, "rendering/components/map_generation_settings", "Map Generation Settings"},
    {0x41ed2f75, 0x931c9aa3, HD2_CORE_ENV "far_scatter_control", "Far Scatter Control"},
    {0x384ae12a, 0x2cb1573f, HD2_CORE_ENV "asset_color_grading", "Asset Color Grading"},
    {0x3c0e3e66, 0x7898863a, "rendering/components/weather_settings", "Weather Settings"},
    {0x15ee4cb8, 0xdea20f0d, HD2_CORE_ENV "parametric_color_grading", "Parametric Color Grading"},
    {0x98660047, 0xe425fcde, "rendering/components/time_of_day_utility", "Time Of Day Settings"},
    {0xacf62472, 0x64afb190, HD2_CORE_ENV "global_utility", "Global Utility"},
    {0xd885907c, 0x00000000, HD2_CORE_ENV "exposure", "Exposure"},
    {0x32fc52c0, 0xaa19c19d, HD2_CORE_ENV "weathering_resources", "Weathering Resources"},
    {0x56cfef0a, 0x00000000, HD2_CORE_ENV "heightmap_ao", "Heightmap Ambient Occlusion"},
    {0xe25c63dc, 0xf08a985f, HD2_CORE_ENV "auto_exposure", "Auto Exposure"},
    {0x4168b2df, 0x98c722c7, HD2_CORE_ENV "volumetric_clouds_dynamic", "Volumetric Clouds Dynamic"},
    {0xcae6c27c, 0x79a0de88, HD2_CORE_ENV "volumetric_clouds_shadows", "Volumetric Clouds: Shadows"},
    {0xbbdbc2d6, 0xd20838b9, HD2_CORE_ENV "volumetric_clouds_lighting", "Volumetric Clouds Lighting"},
    {0x220b1ae2, 0xb43cfa7d, HD2_CORE_ENV "volumetric_clouds", "Volumetric Clouds"},
    {0x20110e78, 0xa002d9c1, HD2_CORE_ENV "global_lighting", "Global Lighting"},
    {0xe6a081a9, 0xf152da80, HD2_CORE_ENV "atmosphere", "Atmosphere"},
    {0xb2472caa, 0x729a41f3, "rendering/components/skybox_effect", "Skybox Effect"},
};
#undef HD2_CORE_ENV

struct Reader {
    const HfApi* api;
    size_t remaining = 1024 * 1024;
    bool exhausted = false;

    bool copy(Address base, Address offset, void* dst, size_t bytes) {
        if (bytes > remaining) { exhausted = true; return false; }
        if (base < 0x10000 || offset > UINTPTR_MAX - base ||
            bytes > UINTPTR_MAX - base - offset) return false;
        remaining -= bytes;
        return api->read(base + offset, dst, bytes) == 0;
    }
    template<class T>
    bool read(Address base, Address offset, T& dst) {
        return copy(base, offset, &dst, sizeof(dst));
    }
};

struct Token { uint32_t entity, hash; };
struct List { Address data; uint32_t count, reserved; };
static_assert(sizeof(Token) == 8 && sizeof(List) == 16);

inline bool category(Reader& r, Address manager, std::vector<Token>& tokens) {
    Address labels{}, lists{};
    uint32_t count{};
    if (!r.read(manager, 0xf8 + 0x18, count) || !count || count > 256 ||
        !r.read(manager, 0xf8 + 8, labels) || !r.read(manager, 0xf8 + 0x20, lists))
        return false;
    uint32_t names[256]{};
    if (!r.copy(labels, 0, names, 4 * count)) return false;
    List list{};
    for (uint32_t j = 0; j < count; ++j) {
        if (names[j] != kShading) continue;
        if (list.count || !r.read(lists, sizeof(List) * j, list) ||
            !list.count || list.count > 512) return false;
    }
    if (!list.count) return false;
    tokens.resize(list.count);
    return r.copy(list.data, 0, tokens.data(), tokens.size() * sizeof(Token));
}

// Cross-check each category token with the current entity's component chain
// and the component's own tags. Indices are local to this one capture.
struct Table {
    uint32_t slots{}, buckets{};
    Address entities{}, names{}, links{}, properties{}, tags{};

    bool init(Reader& r, Address manager) {
        uint32_t used{};
        return r.read(manager, 0x90, slots) && slots && slots <= kIndexLimit &&
               r.read(manager, 0x98, entities) && entities &&
               r.read(manager, 0xa8, used) && used && used <= slots &&
               r.read(manager, 0xac, buckets) && buckets && buckets <= slots &&
               r.read(manager, 0xd0, names) && names && r.read(manager, 0xd8, links) && links &&
               r.read(manager, 0xe8, properties) && properties &&
               r.read(manager, 0x148, tags) && tags;
    }

    uint32_t resolve(Reader& r, Token t, const Definition& def) const {
        struct Slot { uint32_t entity, index, next; };
        uint32_t slot = t.entity % buckets, index = 0;
        for (unsigned n = 0; n < 128 && slot < slots; ++n) {
            Slot item{};
            if (!r.read(entities, slot * sizeof(Slot), item) ||
                (item.next >= slots && item.next != 0x7fffffff)) return 0;
            if (item.entity == t.entity) { index = item.index; break; }
            slot = item.next;
        }
        for (unsigned n = 0; n < 128 && index && index < kIndexLimit; ++n) {
            uint32_t name{};
            if (!r.read(names, index * 4, name)) return 0;
            if (name == t.hash) {
                List list{};
                uint32_t values[16]{};
                if (!r.read(tags, index * sizeof(List), list) || !list.count || list.count > 16 ||
                    !r.copy(list.data, 0, values, 4 * list.count)) return 0;
                bool shading = false, secondary = !def.tag;
                for (uint32_t j = 0; j < list.count; ++j) {
                    if (values[j] == kShading) shading = true;
                    if (values[j] == def.tag) secondary = true;
                }
                return shading && secondary ? index : 0;
            }
            if (!r.read(links, index * 4, index)) return 0;
        }
        return 0;
    }
};

inline bool resource(std::string_view s) {
    if (s.empty() || s.back() == '/' || s.find("//") != s.npos || s.find("..") != s.npos ||
        (s.find("core/") != 0 && s.find("content/") != 0 && s.find("rendering/") != 0))
        return false;
    return s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                               "0123456789._/-") == s.npos;
}

inline void hash(std::ostream& s, uint32_t id) {
    s << "\"0x" << std::hex << std::setw(8) << std::setfill('0') << id << std::dec << '"';
}

struct Variant { uint32_t type, flags, value, extra; };
struct Header { uint32_t bytes, count, stringBytes, strings; };
static_assert(sizeof(Variant) == 16 && sizeof(Header) == 16);

// Only these type-5 values are known texture IDs. Both slots of each
// weather transition were checked against the local texture catalogue.
inline bool cloud_texture(uint32_t componentHash, uint32_t key) {
    if (componentHash != 0x4168b2df) return false;
    switch (key) {
    case 0xd0470baa: case 0x3d739be5: // volumetric_cloud_weather_map0/1
    case 0xbf400fb1: case 0xd7768c5a: // volumetric_high_altitude_clouds0/1
    case 0xf225333a: case 0x5a1d3bd4: // volumetric_high_altitude_weather_map0/1
        return true;
    default:
        return false;
    }
}

inline bool component(Reader& r, Address blob, Token token, const Definition& def,
                      std::string& encoded, uint32_t& skipped) {
    Header h{};
    if (!r.read(blob, 0, h) || h.bytes > 16384 || !h.count || h.count > 256 ||
        h.strings < 16 + 20 * h.count || h.strings > h.bytes ||
        h.stringBytes > h.bytes - h.strings) return false;
    std::vector<uint8_t> bytes(h.bytes);
    if (!r.copy(blob, 0, bytes.data(), bytes.size()) ||
        std::memcmp(bytes.data(), &h, sizeof(h))) return false;
    const auto* keys = bytes.data() + 16;
    const auto* values = keys + 4 * h.count;
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"entity\":" << token.entity << ",\"component_hash\":";
    hash(out, token.hash);
    out << ",\"template\":\"" << def.path << "\",\"properties\":[";
    bool matched = false;
    uint32_t written = 0;
    std::set<uint32_t> seen;
    for (uint32_t i = 0; i < h.count; ++i) {
        uint32_t key{};
        Variant v{};
        std::memcpy(&key, keys + 4 * i, 4);
        std::memcpy(&v, values + 16 * i, 16);
        if (!seen.insert(key).second || ((key == kTemplate || key == kName) && v.type != 3))
            return false;
        float f[4]{};
        std::string_view text;
        const auto offset = v.value & 0xffff, length = v.value >> 16;
        if (v.type == 3 || v.type == 4) {
            if (offset < h.strings || !length || offset + length > h.bytes) return false;
            if (v.type == 3) {
                if (length > 256) return false;
                const auto* p = reinterpret_cast<const char*>(bytes.data() + offset);
                const auto* end = static_cast<const char*>(std::memchr(p, 0, length));
                if (!end) return false;
                text = {p, size_t(end - p)};
                if (key == kTemplate) {
                    if (text != def.path) return false;
                    matched = true;
                } else if (key == kName) {
                    if (text != def.name) return false;
                } else if (!resource(text)) { ++skipped; continue; }
            } else {
                if (length != 8 && length != 12 && length != 16) return false;
                std::memcpy(f, bytes.data() + offset, length);
                for (float x : f) if (!std::isfinite(x)) return false;
            }
        } else if (v.type == 2) {
            std::memcpy(f, &v.value, 4);
            if (!std::isfinite(f[0])) return false;
        } else if (v.type == 1) {
            if (v.value > 1) return false;
        } else if (v.type != 5 || !cloud_texture(token.hash, key)) {
            // Opaque variants may contain handles. Do not serialize them.
            ++skipped;
            continue;
        }
        if (written++) out << ',';
        out << "{\"key\":";
        hash(out, key);
        out << ",\"type\":" << v.type << ",\"value\":";
        if (v.type == 1) out << (v.value ? "true" : "false");
        else if (v.type == 2) out << f[0];
        else if (v.type == 3) out << '"' << text << '"';
        else if (v.type == 5) {
            const auto id = (uint64_t(v.extra) << 32) | v.value;
            out << "\"0x" << std::hex << std::setfill('0') << std::setw(16) << id << std::dec << '"';
        } else {
            out << '[';
            for (uint32_t j = 0; j < length / 4; ++j) out << (j ? "," : "") << f[j];
            out << ']';
        }
        out << '}';
    }
    if (!matched) return false;
    out << "],\"skipped_properties\":" << skipped << '}';
    encoded = out.str();
    return true;
}

struct Result {
    std::string components;
    uint32_t captured{}, rejected{}, excluded{}, skipped{};
};

inline const char* inspect(const HfApi* api, HfMod* mod, Result& out) {
    if (!mod || !api || api->size < offsetof(HfApi, global) + sizeof(void*) ||
        !api->read || !api->build_id || !api->module_base || !api->global || !api->function)
        return "sdk_unavailable";
    size_t bytes{};
    const auto* build = api->build_id();
    if (!build || std::strcmp(build, "25480438") ||
        !api->module_base("game.dll", &bytes) || bytes != 0x4744000)
        return "unsupported_build";
    Reader r{api};
    Address level{}, manager{};
    if (!r.read(Address(hf_global_Game(mod)), offsetof(HfGame, level), level) || !level)
        return "level_unavailable";
    const auto mainWorld = hf_fn_MainWorld(mod);
    if (!mainWorld || !r.read(Address(mainWorld()), 0x230c78, manager) || !manager)
        return "manager_unavailable";
    Table table{};
    std::vector<Token> tokens;
    if (!category(r, manager, tokens)) return "category_unavailable";
    if (!table.init(r, manager)) return "entity_table_unavailable";
    std::set<uint64_t> visited;
    std::set<uint32_t> indices;
    for (Token token : tokens) {
        const Definition* def = nullptr;
        for (const auto& d : definitions) if (token.hash == d.hash) { def = &d; break; }
        if (!def) { ++out.excluded; continue; }
        const auto id = (uint64_t(token.hash) << 32) | token.entity;
        const auto index = visited.insert(id).second ? table.resolve(r, token, *def) : 0;
        Address blob{};
        std::string entry;
        uint32_t skipped{};
        if (!index || !indices.insert(index).second ||
            !r.read(table.properties, 8 * index, blob) ||
            !component(r, blob, token, *def, entry, skipped)) {
            ++out.rejected;
            if (r.exhausted) return "read_budget_exceeded";
            continue;
        }
        if (out.components.size() + entry.size() > 1024 * 1024 - 1024)
            return "output_budget_exceeded";
        if (out.captured++) out.components += ',';
        out.components += entry;
        out.skipped += skipped;
    }
    if (!out.captured) return "components_unavailable";
    return out.rejected ? "partial" : "ok";
}

inline bool capture(const std::filesystem::path& dir, const HfApi* api, HfMod* mod) {
    Result out{};
    const auto* status = inspect(api, mod, out);
    std::ofstream file(dir / L"environment.json", std::ios::binary | std::ios::trunc);
    file.imbue(std::locale::classic());
    file << "{\"version\":1,\"status\":\"" << status
         << "\",\"source\":\"main_world_shading_environment\""
            ",\"blend_weights_verified\":false,\"final_render_verified\":false"
            ",\"component_count\":" << out.captured
         << ",\"rejected_components\":" << out.rejected
         << ",\"excluded_components\":" << out.excluded
         << ",\"skipped_properties\":" << out.skipped
         << ",\"components\":[" << out.components << "]}\n";
    file.close();
    if (api && mod && api->log)
        api->log(mod, "CPU shading environment=%s, components=%u, rejected=%u, skipped values=%u",
                 file.good() ? status : "write_failed", out.captured, out.rejected, out.skipped);
    return file.good() && out.captured != 0;
}
} // namespace hd2_environment
