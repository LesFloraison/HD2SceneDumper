#pragma once
// In-process, on the HellForge game thread. No background references into the level.
// Layout for 25480438, verified against HF_analysis/probe/foliage_hooks.h,
// dis_g_InitializeGlobalScatterIndirection, dis_g_InitializeScatter,
// dis_exe_313dc0_get_cell_size and dis_exe_212f10_scatter_update_full.
#include <windows.h>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <locale>
#include <unordered_map>
#include <vector>
#include "hellforge_mod.h"
#include "hellforge_functions.h"
#include "hellforge_globals.h"
#include "projectors.h"
#include "world_arrays.h"

namespace hd2_terrain {
using Address = uintptr_t;
constexpr Address kContext = 0x3328f60, kCount = 0x346bf90, kPopulate = 0x137a2a0;
constexpr uint64_t kSpeedTree = 0xe985c5f61c169997ULL;
constexpr uint32_t kCellCap = 256;

struct Texture {
    uint32_t width, height, reserved[2];
    Address data;
};
struct Context {
    Address palette;
    uint32_t paletteCount;
    float radiusSquared;
    Address texture[3];  // Height (R16), material blend and zones (packed R32).
    uint32_t filter, reserved;
};
struct Rule {
    uint16_t low, high;
    float minScale, maxScale;
    uint32_t rotation, filter;
};
struct Zone {
    uint32_t key;
    Rule rules[32];
};
struct Point {
    uint64_t seed;
    float x, y;
};
struct Tile {
    uint32_t width;
    float spacing, separation;
    uint32_t reserved;
    Address points;
};
struct Species {
    uint64_t id;
    uint32_t reserved;
    Zone zones[16];
    uint32_t count;
    Address tile, context;
};
struct Instance {
    float x, y, z, scale;
    float up[3], upPad;
    float right[3], rightPad;
};
struct Record {
    uint64_t id;
    Instance instance;
};
static_assert(sizeof(Texture) == 24 && sizeof(Context) == 48);
static_assert(sizeof(Tile) == 24 && sizeof(Point) == 16);
static_assert(sizeof(Zone) == 0x284 && sizeof(Species) == 0x2860);
static_assert(offsetof(Species, tile) == 0x2850 && sizeof(Record) == 56);

template <typename T>
inline bool read_at(const HfApi* api, Address src, T& dst) {
    return src && api->read(src, &dst, sizeof(dst)) == 0;
}

// Some SDK readers validate a single region per read. Small, aligned reads
// also keep a corrupt descriptor from causing a large speculative copy.
inline bool read_pixels(const HfApi* api, Texture& descriptor, unsigned bytes,
                        std::vector<uint8_t>& pixels) {
    if (descriptor.width < 2 || descriptor.width > 8192 ||
        descriptor.height < 2 || descriptor.height > 8192 || !descriptor.data) return false;
    pixels.resize(size_t(descriptor.width) * descriptor.height * bytes);
    for (size_t at = 0; at < pixels.size();) {
        const size_t remaining = pixels.size() - at;
        const size_t n = remaining < 0x100000 ? remaining : 0x100000;
        if (api->read(descriptor.data + at, pixels.data() + at, n)) return false;
        at += n;
    }
    descriptor.data = reinterpret_cast<Address>(pixels.data());
    return true;
}

inline bool write_bytes(const std::filesystem::path& path, const void* data, size_t size) {
    std::ofstream file(path, std::ios::binary | std::ios::trunc);
    if (!file) return false;
    file.write(static_cast<const char*>(data), static_cast<std::streamsize>(size));
    file.close();
    return file.good();
}

// Only the stateless population callback is called. Its seven-argument ABI is
// the one in foliage_hooks.h, not the six-argument summary in the report.
using Populate = uint32_t (*)(int32_t, int32_t, int32_t, uint64_t, Instance*, uint32_t, Species*);

inline Populate checked_callback(const HfApi* api, Address module) {
    // Reject foreign redirections too. The loader's code_matches intentionally
    // sees through hooks, which would send this private replay into other mods.
    static constexpr uint8_t entry[] = {
        0x40, 0x55, 0x53, 0x56, 0x57, 0x41, 0x54, 0x41, 0x56, 0x41, 0x57,
        0x48, 0x8d, 0xac, 0x24, 0xe0, 0xfe, 0xff, 0xff,
        0x48, 0x81, 0xec, 0x20, 0x02, 0x00, 0x00
    };
    uint8_t bytes[sizeof(entry)]{};
    if (!read_at(api, module + kPopulate, bytes) || std::memcmp(bytes, entry, sizeof(entry))) return nullptr;
    return reinterpret_cast<Populate>(module + kPopulate);
}

struct Resources {
    HfFn_ResourceManagerCanGet canGet{};
    HfFn_ResourceManagerGet get{};
    void* manager{};
    using CellSize = float (*)(void*, uint64_t);
    HfFn_CanGetResource available{};
    CellSize cellSize{};
    void* world{};
    bool bind(const HfApi* api, HfMod* mod) {
        const auto mainWorld = hf_fn_MainWorld(mod);
        canGet = hf_fn_ResourceManagerCanGet(mod);
        get = hf_fn_ResourceManagerGet(mod);
        if (!mainWorld) return false;
        __try {
            world = mainWorld();
            if (!world) return false;
            // Use the exact manager the game's SpeedTree getter uses.
            if (canGet && get && read_at(api, Address(world) + 0x2301e8, manager) && manager)
                return true;
            // Some SDK 20 loaders expose only the older subset of named functions.
            // The same pair of C API methods is used in InitializeScatter itself.
            size_t size{};
            const Address exe = api->module_base("helldivers2.exe", &size);
            const Address engine = Address(hf_global_EngineApi(mod));
            Address speedTreeTable{}, entry{};
            available = hf_fn_CanGetResource(mod);
            if (!exe || size != 0x39e8000 || !engine || !available ||
                !read_at(api, engine + 0x140, speedTreeTable) || !speedTreeTable ||
                !read_at(api, speedTreeTable + 0xb0, entry) || entry != exe + 0x313dc0) return false;
            cellSize = reinterpret_cast<CellSize>(entry);
            return true;
        } __except (EXCEPTION_EXECUTE_HANDLER) { return false; }
    }
    bool resolve(const HfApi* api, uint64_t id, uint64_t& resolved, int& cell) const {
        __try {
            float meters{};
            if (cellSize) {
                if (!available(kSpeedTree, id)) return false;
                meters = cellSize(world, id);
                resolved = id;
            } else {
                if (!canGet(manager, &kSpeedTree, &id)) return false;
                const Address resource = reinterpret_cast<Address>(get(manager, &kSpeedTree, &id, &resolved));
                if (!resource || !read_at(api, resource + 0xe4, meters)) return false;
            }
            if (!(meters >= 1.0f && meters <= 256.0f)) return false;
            cell = int(meters); // cvttss2si in the streamer's population loop.
            if (!resolved) resolved = id;
            return true;
        } __except (EXCEPTION_EXECUTE_HANDLER) { return false; }
    }
};

inline void probe(const HfApi* api, HfMod* mod) {
    size_t size{};
    const Address module = api->module_base("game.dll", &size);
    if (!module || size != 0x4744000) {
        api->log(mod, "Terrain preflight: unsupported module size");
        return;
    }
    Resources resources{};
    const bool bound = resources.bind(api, mod);
    api->log(mod, "Terrain preflight: callback=%d resources=%d engine_getter=%d",
             !!checked_callback(api, module), bound, !!resources.cellSize);
}

inline bool active(const Species& sp, uint32_t filter) {
    for (uint32_t i = 0; i < sp.count; ++i) {
        for (const auto& rule : sp.zones[i].rules)
            if (rule.high > rule.low && (!rule.filter || rule.filter == filter)) return true;
    }
    return false;
}

inline bool valid(const Instance& p) {
    if (!(std::abs(p.x) <= 1024 && std::abs(p.y) <= 1024 && std::abs(p.z) <= 501 &&
          std::isfinite(p.scale) && p.scale > 0)) return false;
    for (int i = 0; i < 3; ++i)
        if (!std::isfinite(p.up[i]) || !std::isfinite(p.right[i])) return false;
    return true;
}

// World contains an array of live sublevels (including POIs and stamp levels).
// Their transforms are authoritative, unlike the procedural stamp angle. The
// generation block can be gone by the time the player presses the hotkey.
inline bool read_stamps(const HfApi* api, const std::filesystem::path& dir, Address world) {
    std::vector<Address> levels;
    if (!hd2_world::read_levels(api, world, levels)) return false;
    std::ofstream out(dir / L"stamps.json", std::ios::binary | std::ios::trunc);
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"level_count\":" << levels.size() << ",\"levels\":[";
    size_t captured = 0;
    for (size_t i = 0; i < levels.size(); ++i) {
        const Address level = levels[i];
        Address owner{};
        uint64_t id{};
        float pose[16];
        if (!level || !read_at(api, level + 0x18, owner) || owner != world ||
            !read_at(api, level + 0x358, id) || !id ||
            !read_at(api, level + 0x20, pose)) continue;
        bool affine = pose[3] == 0 && pose[7] == 0 && pose[11] == 0 && pose[15] == 1;
        for (const float v : pose) affine &= std::isfinite(v);
        if (!affine) continue;
        out << (captured ? ",\n" : "\n") << "{\"world_index\":" << i
            << ",\"hash\":\"0x" << std::hex << std::setw(16) << std::setfill('0') << id
            << std::dec << "\",\"pose\":[";
        for (size_t j = 0; j < 16; ++j) out << (j ? "," : "") << pose[j];
        out << "]}";
        ++captured;
    }
    out << "],\"captured\":" << captured << ",\"skipped\":" << levels.size()-captured << "}\n";
    out.close();
    return out.good() && captured == levels.size();
}

// Static SpeedTrees are already in the world, independent of near-camera
// grass streaming. Runtime 0x38-byte records have the resource at +0x00,
// position/scale at +0x08, orientation at +0x18 and slot at +0x28.
struct Tree {
    Address resource;
    float x, y, z, scale, qx, qy, qz, qw;
    uint32_t slot, cell;
    Address internal;
};
static_assert(sizeof(Tree) == 0x38);

inline bool tree_instance(const Tree& t, Instance& inst) {
    const float x = t.qx, y = t.qy, z = t.qz, w = t.qw;
    const float norm = x*x + y*y + z*z + w*w;
    if (!(norm > 0.99f && norm < 1.01f)) return false;
    const float s = 2.f / norm;
    // R(q)*Z and R(q)*X. The converter derives +Y as Z cross X.
    inst = {t.x, t.y, t.z, t.scale,
            {s*(x*z+w*y), s*(y*z-w*x), 1-s*(x*x+y*y)}, 0,
            {1-s*(y*y+z*z), s*(x*y+w*z), s*(x*z-w*y)}, 0};
    return valid(inst);
}

struct TreeStats {
    uint32_t count{}, invalid{}, vacant{}, slots{};
};
inline bool append_static_trees(const HfApi* api, HfMod* mod, Address world,
                                std::ostream& out, TreeStats& stats) {
    Address forest{};
    std::vector<Tree> trees;
    std::vector<uint32_t> handles;
    if (!world || !read_at(api, world + 0x2308b8, forest) || !forest ||
        !hd2_world::read_array(api, forest + 0xf0, 1048576, trees) ||
        !hd2_world::read_array(api, forest + 0x108, 1048576, handles) || handles.size() != trees.size())
        return false;
    stats.slots = static_cast<uint32_t>(trees.size());
    const auto available = hf_fn_CanGetResource(mod);
    std::unordered_map<Address, uint64_t> resolved;
    for (uint32_t index = 0; index < stats.slots; ++index) {
        const auto& tree = trees[index];
        if (!tree.resource || handles[index] == UINT32_MAX) { ++stats.vacant; continue; }
        Record record{};
        if (tree.slot != index || !tree_instance(tree, record.instance)) { ++stats.invalid; continue; }
        auto item = resolved.emplace(tree.resource, uint64_t{});
        auto& id = item.first->second;
        if (item.second && (!read_at(api, tree.resource + 0xd0, id) ||
                            (id && available && !available(kSpeedTree, id)))) id = 0;
        if (!id) { ++stats.invalid; continue; }
        record.id = id;
        out.write(reinterpret_cast<const char*>(&record), sizeof(record));
        if (!out) return false;
        ++stats.count;
    }
    return stats.invalid == 0;
}

struct Stats {
    uint64_t id{}, count{}, saturatedCells{}, invalid{};
    int cell{};
    const char* status = "inactive";
};

inline uint32_t call_cell(Populate callback, int x, int y, int cell,
                          Instance* instances, Species* sp) {
    __try {
        return callback(x, y, cell, 0, instances, kCellCap, sp);
    } __except (EXCEPTION_EXECUTE_HANDLER) { return kCellCap + 1; }
}

inline bool replay(Populate callback, Species& sp, float radiusSquared,
                   Stats& stats, std::ostream& file) {
    // The callback rejects centered cell AABBs completely outside the live
    // radius, then applies its own position mask. Include boundary cells.
    const int limit = int(std::ceil(std::sqrt(radiusSquared) / stats.cell + 0.5f));
    alignas(16) Instance buffer[kCellCap]{};
    Record records[kCellCap];
    for (int y = -limit; y <= limit; ++y) {
        for (int x = -limit; x <= limit; ++x) {
            const auto n = call_cell(callback, x, y, stats.cell, buffer, &sp);
            if (n > kCellCap) {
                stats.status = "callback_error";
                return false;
            }
            if (n == kCellCap) ++stats.saturatedCells;
            uint32_t count = 0;
            for (uint32_t i = 0; i < n; ++i) {
                if (!valid(buffer[i])) { ++stats.invalid; continue; }
                records[count++] = {stats.id, buffer[i]};
            }
            if (count) {
                file.write(reinterpret_cast<const char*>(records), count * sizeof(Record));
                if (!file) return false;
                stats.count += count;
            }
        }
    }
    stats.status = stats.invalid ? "invalid_instances" : "ok";
    return stats.invalid == 0;
}

inline bool capture(const std::filesystem::path& dir, const HfApi* api, HfMod* mod, bool& complete) {
    complete = false;
    size_t size{};
    const Address module = api->module_base("game.dll", &size);
    const char* build = api->build_id();
    if (!build || std::strcmp(build, "25480438") || !module || size != 0x4744000) {
        api->log(mod, "Terrain disabled: unsupported game build or module size");
        return false;
    }

    Context ctx{};
    uint32_t numSpecies{}, palette[32]{};
    const auto source = module + kContext;
    if (!read_at(api, source, ctx) || !read_at(api, module + kCount, numSpecies) ||
        numSpecies > 128 || ctx.paletteCount > 32 ||
        !(ctx.radiusSquared >= 0 && ctx.radiusSquared <= 2048.f * 2048.f) ||
        (ctx.paletteCount && (!ctx.palette ||
         api->read(ctx.palette, palette, ctx.paletteCount * sizeof(uint32_t))))) {
        api->log(mod, "Terrain disabled: invalid or unavailable mission scatter context");
        return false;
    }
    ctx.palette = reinterpret_cast<Address>(palette);
    Texture textures[3]{};
    std::vector<uint8_t> pixels[3];
    constexpr const wchar_t* names[] = {L"height.u16", L"material.u32", L"zone.u32"};
    for (int i = 0; i < 3; ++i) {
        if (!read_at(api, ctx.texture[i], textures[i]) ||
            !read_pixels(api, textures[i], i == 0 ? 2 : 4, pixels[i])) {
            api->log(mod, "Terrain disabled: texture %d unavailable or invalid (%u x %u)",
                     i, textures[i].width, textures[i].height);
            return false;
        }
        ctx.texture[i] = reinterpret_cast<Address>(&textures[i]);
    }
    for (int i = 0; i < 3; ++i) {
        if (!write_bytes(dir / names[i], pixels[i].data(), pixels[i].size())) {
            api->log(mod, "Terrain texture %d write failed", i);
            return false;
        }
    }
    uint32_t density = UINT32_MAX;
    auto* game = hf_global_Game(mod);
    if (game) read_at(api, reinterpret_cast<Address>(game) + 0xac474, density);
    const auto callback = checked_callback(api, module);
    Resources resources{};
    const bool bound = resources.bind(api, mod);
    std::ofstream scatter(dir / L"scatter.bin", std::ios::binary | std::ios::trunc);
    if (!scatter) return false;
    std::vector<Stats> stats(numSpecies);
    uint32_t entered = 0, exported = 0;
    uint64_t total = 0, invalid = 0;
    bool fault = false;
    for (uint32_t i = 0; i < numSpecies; ++i) {
        Species sp{};
        auto& item = stats[i];
        if (!read_at(api, source + sizeof(Context) + i * sizeof(Species), sp) ||
            !sp.id || sp.count > 16 || sp.context != source) {
            ++entered;
            item.status = "bad_species";
            continue;
        }
        item.id = sp.id;
        if (!active(sp, ctx.filter)) continue;
        ++entered;
        if (!callback || !bound || density > 3 || fault) {
            item.status = !callback ? "callback_mismatch" : !bound ? "manager_unavailable" :
                          density > 3 ? "density_unavailable" : "aborted";
            continue;
        }
        Tile tile{};
        Point points[32 * 32];
        if (!read_at(api, sp.tile, tile) || tile.width != 32 || tile.spacing != 1.0f ||
            !read_at(api, tile.points, points)) {
            item.status = "bad_pattern";
            continue;
        }
        if (!resources.resolve(api, sp.id, item.id, item.cell)) {
            item.status = "resource_unavailable";
            continue;
        }
        tile.points = reinterpret_cast<Address>(points);
        sp.tile = reinterpret_cast<Address>(&tile);
        sp.context = reinterpret_cast<Address>(&ctx);
        if (replay(callback, sp, ctx.radiusSquared, item, scatter)) ++exported;
        else if (!scatter) return false;
        else if (!std::strcmp(item.status, "callback_error")) fault = true;
        total += item.count;
        invalid += item.invalid;
    }
    const Address world = reinterpret_cast<Address>(resources.world);
    TreeStats trees{};
    const bool treesComplete = append_static_trees(api, mod, world, scatter, trees);
    scatter.close();
    if (!scatter) return false;
    const bool levelsComplete = read_stamps(api, dir, world);
    api->log(mod, "Static trees %u, vacant %u, rejected %u, tree array OK=%d, levels OK=%d",
             trees.count, trees.vacant, trees.invalid, treesComplete, levelsComplete);

    // Commit metadata last so a partially written file is never accepted.
    std::ofstream out(dir / L"terrain.json", std::ios::binary | std::ios::trunc);
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\n"
        << "  \"width\":" << textures[0].width << ", \"height\":" << textures[0].height
        << ", \"material_width\":" << textures[1].width << ", \"material_height\":" << textures[1].height
        << ", \"zone_width\":" << textures[2].width << ", \"zone_height\":" << textures[2].height
        << ",\n  \"extent_m\":2048, \"height_scale_m\":1000, \"height_offset_m\":-500,"
        << " \"row_zero\":\"+Y\", \"radius_squared\":" << ctx.radiusSquared
        << ", \"filter\":" << ctx.filter << ", \"density_tier\":" << density
        << ",\n  \"zone_palette\":[";
    for (uint32_t i = 0; i < ctx.paletteCount; ++i) out << (i ? "," : "") << palette[i];
    out << "],\n  \"projectors\":";
    write_projectors(out, api, mod);
    out << ",\n  \"scatter_count\":" << total + trees.count
        << ", \"scatter_complete\":" << (entered == exported && treesComplete ? "true" : "false")
        << ", \"procedural_count\":" << total << ", \"static_tree_count\":" << trees.count
        << ", \"static_trees_complete\":" << (treesComplete ? "true" : "false")
        << ", \"static_slots\":" << trees.slots << ", \"static_rejected\":" << trees.invalid
        << ", \"levels_complete\":" << (levelsComplete ? "true" : "false")
        << ", \"species_count\":" << numSpecies << ", \"active_species\":" << entered
        << ", \"species_exported\":" << exported << ", \"missing_species\":" << entered - exported
        << ", \"invalid_instances\":" << invalid + trees.invalid
        << ",\n  \"scatter_source\":\"mission_per_cell_callback_and_static_trees\", \"cell_cap\":" << kCellCap
        << ", \"cell_source\":\"" << (!bound ? "unavailable" : resources.cellSize ? "engine_api" : "resource") << "\""
        << ", \"static_cell_occupancy_included\":false,\n  \"species\":[";
    for (uint32_t i = 0; i < numSpecies; ++i) {
        const auto& item = stats[i];
        out << (i ? ",\n" : "\n") << "    {\"id\":\"0x" << std::hex << std::setw(16)
            << std::setfill('0') << item.id << std::dec << "\",\"cell_m\":" << item.cell
            << ",\"count\":" << item.count << ",\"saturated_cells\":" << item.saturatedCells
            << ",\"status\":\"" << item.status << "\"}";
    }
    out << "\n  ]\n}\n";
    out.close();
    api->log(mod, "Terrain %u x %u, scatter %llu instances, %u/%u active species exported",
             textures[0].width, textures[0].height, total, exported, entered);
    complete = out.good() && levelsComplete && treesComplete && entered == exported && !invalid;
    return out.good();
}
} // namespace hd2_terrain

inline bool capture_terrain(const wchar_t* directory, const HfApi* api, HfMod* mod, bool& complete) {
    complete = false;
    try {
        return hd2_terrain::capture(directory, api, mod, complete);
    } catch (const std::exception& e) {
        api->log(mod, "Terrain export failed: %s", e.what());
        return false;
    }
}
