// Offline HellForge SDK 20 mod. Read live unit data only in the SDK's game-thread callback.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <hellforge_mod.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <limits>
#include <locale>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>
#include "world_arrays.h"

#if defined(HD2_TEST)
static bool capture_terrain(const wchar_t *, const HfApi *, HfMod *, bool &) { return false; }
#else
#include "terrain.h"
#include "water.h"
#include "environment.h"
#if !defined(HD2_GENERATE)
#include "reference.h"
#include "overlay_runtime.h"
#endif
#endif

namespace hd2snap {
namespace fs = std::filesystem;
using Matrix = std::array<float, 16>;
constexpr uint32_t max_slots = 1u << 22;
constexpr char game_build[] = "25480438";

struct Unit {
    uint32_t id, meshes, terrains, nodes, level, lights;
    uint64_t hash, name;
    Matrix pose;
};

struct Snapshot {
    Matrix camera{};
    uint32_t world_count = 0, registry_count = 0, invalid = 0, other_world = 0, no_pose = 0;
    bool camera_ok = false, terrain = false, nodes_saved = false;
    bool light_count_available = false;
    std::vector<Unit> units, unplaced;
};

struct Context {
    fs::path folder;
    uint64_t next_test_check = 0;
    bool pressed = false;
    bool landed = false;
};

static Context context;

static bool finite(const Matrix &pose) {
    return std::all_of(pose.begin(), pose.end(), [](float x) { return std::isfinite(x); });
}

static fs::path config_path(std::ifstream &input) {
    std::string line;
    if (!std::getline(input, line)) throw std::runtime_error("Missing path in configuration");
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.compare(0, 3, "\xef\xbb\xbf") == 0) line.erase(0, 3);
    if (line.empty() || line.size() > 32767 || line.find('"') != std::string::npos ||
        line.find('\0') != std::string::npos || line.find('\r') != std::string::npos)
        throw std::runtime_error("Invalid path in configuration");
    auto path = fs::u8path(line);
    if (!path.is_absolute()) throw std::runtime_error("Configuration paths must be absolute");
    return path;
}

static fs::path new_directory(const fs::path &folder) {
    std::ifstream input(folder / "outputs.txt", std::ios::binary);
    const auto root = config_path(input);
    fs::create_directories(root);
    SYSTEMTIME time{};
    GetLocalTime(&time);
    wchar_t name[32]{};
    swprintf_s(name, L"%04u%02u%02u_%02u%02u%02u_%03u", time.wYear, time.wMonth,
               time.wDay, time.wHour, time.wMinute, time.wSecond, time.wMilliseconds);
    const auto dir = root / name;
    if (!fs::create_directory(dir)) throw std::runtime_error("Capture directory already exists");
    return dir;
}

// The backend logs mission metadata separately. Keep only the file name from this session.
static std::string last_start(const fs::path &logs) {
    if (logs.empty()) return {};
    const std::string suffix = "-Operation_Mission_Start.json";
    fs::file_time_type latest = fs::file_time_type::min();
    std::string result;
    std::error_code ec;
    fs::directory_iterator it(logs / "backend" / "mission-bodies", ec);
    for (; !ec && it != fs::directory_iterator{}; it.increment(ec)) {
        auto name = it->path().filename().u8string();
        if (name.size() <= suffix.size() || name.compare(name.size() - suffix.size(), suffix.size(), suffix) ||
            name.find_first_not_of("0123456789") != name.size() - suffix.size()) continue;
        const auto stamp = it->last_write_time(ec);
        if (!ec && stamp > latest) {
            latest = stamp;
            result = name;
        }
    }
    return result;
}

// The shipped SDK header contains more function names than some SDK 20
// loaders resolve. Check the SDK's documented EngineApi Unit table first,
// then ask the loader by name if the slot has changed.
struct UnitTable {
    HfMod *mod;
    const HfApi *api;
    uintptr_t exe{}, table{};
    explicit UnitTable(HfMod *m) : mod(m), api(HF_API(m)) {
        size_t size = 0;
        exe = api->module_base("helldivers2.exe", &size);
        if (!exe || size < 0x27C8F10 + 0x758) return;
        const auto engine = hf_global_EngineApi(mod);
        if (engine && api->read(reinterpret_cast<uintptr_t>(&engine->unit), &table, sizeof(table)))
            table = 0;
        if (!table) table = exe + 0x27C8F10;
    }
    template<class Fn>
    Fn get(Fn (*by_name)(HfMod *), uintptr_t offset, uintptr_t expected) const {
        uintptr_t entry = 0;
        if (!table || api->read(table + offset, &entry, sizeof(entry)) || entry != exe + expected)
            return by_name(mod);
        return reinterpret_cast<Fn>(entry);
    }
};

static Snapshot read_world(HfMod *mod) {
    const HfApi *api = HF_API(mod);
    const auto main_world = hf_fn_MainWorld(mod);
    const auto resolve = hf_fn_UnitFromHandle(mod);
    const UnitTable table(mod);
    const auto alive = table.get(hf_fn_UnitAlive, 0x720, 0x1FEEB0);
    const auto resource = table.get(hf_fn_UnitResourceName, 0x750, 0x1FC120);
    const auto pose = table.get(hf_fn_UnitWorldPose, 0x90, 0x1FD220);
    const auto nodes = table.get(hf_fn_UnitNumSceneGraphItems, 0x4F8, 0x2047B0);
    const auto meshes = table.get(hf_fn_UnitNumMeshes, 0x1A8, 0x200CD0);
    const auto lights = table.get(hf_fn_UnitNumLights, 0x580, 0x204CF0);
    const auto terrains = table.get(hf_fn_UnitNumTerrains, 0x450, 0x203DD0);
    const auto unit_id = table.get(hf_fn_UnitId, 0x728, 0x1FEED0);
    const auto unit_level = table.get(hf_fn_UnitLevel, 0x710, 0x1FEE50);
    const auto registry = hf_global_UnitRegistry(mod);
    if (!main_world || !registry || !resolve || !resource || !pose || !nodes || !meshes || !terrains) {
        api->log(mod, "SDK availability: main=%d registry=%d resolve=%d hash=%d pose=%d nodes=%d meshes=%d terrains=%d table=%d",
                 !!main_world, !!registry, !!resolve, !!resource, !!pose, !!nodes, !!meshes, !!terrains, !!table.table);
        throw std::runtime_error("Missing SDK scene functions or UnitRegistry");
    }
    const auto world = reinterpret_cast<uintptr_t>(main_world());
    if (!world) throw std::runtime_error("No main world yet");

    Snapshot snap;
    snap.light_count_available = lights != nullptr;
    // Offsets below are documented in SDK 20 hellforge_functions.h under MainWorld,
    // WorldSpawnUnit and WorldDestroyUnit. Refuse a different build at mod init.
    if (api->read(world + 0x2305B8, &snap.world_count, sizeof(snap.world_count)) ||
        snap.world_count == 0 || snap.world_count > max_slots)
        throw std::runtime_error("Invalid or empty main world");
    snap.camera_ok = !api->read(world + 0x230920, snap.camera.data(), sizeof(Matrix)) && finite(snap.camera);
    const uint32_t count = registry->count;
    if (!count || count > max_slots || !registry->objects || !registry->generations)
        throw std::runtime_error("Invalid unit registry");
    snap.registry_count = count;
    std::vector<void *> objects(count);
    std::vector<uint8_t> generations(count);
    if (api->read(reinterpret_cast<uintptr_t>(registry->objects), objects.data(), objects.size() * sizeof(void *)) ||
        api->read(reinterpret_cast<uintptr_t>(registry->generations), generations.data(), generations.size()))
        throw std::runtime_error("Unit registry read failed");
    snap.units.reserve(std::min(count, snap.world_count));
    // unit.level is stamps.json world_index + 1. Preserve holes in world
    // order and reserve 0 for units whose level cannot be identified.
    std::unordered_map<uintptr_t, uint32_t> levels;
    std::vector<uintptr_t> world_levels;
    if (unit_level && hd2_world::read_levels(api, world, world_levels)) {
        levels.reserve(world_levels.size());
        for (uint32_t i = 0; i < world_levels.size(); ++i)
            if (world_levels[i]) levels.emplace(world_levels[i], i + 1);
    } else {
        api->log(mod, "World levels unavailable, unit.level will be 0");
    }
    for (uint32_t i = 0; i < count; ++i) {
        if (!objects[i]) continue;
        const auto address = reinterpret_cast<uintptr_t>(objects[i]);
        uint32_t handle = 0;
        uintptr_t owner = 0;
        if (api->read(address + 0x08, &handle, sizeof(handle)) ||
            (handle & (max_slots - 1)) != i || static_cast<uint8_t>(handle >> 22) != generations[i] ||
            resolve(handle) != objects[i] || (alive && !alive(handle)) ||
            api->read(address + 0x18, &owner, sizeof(owner))) {
            ++snap.invalid;
            continue;
        }
        if (owner != world) {
            ++snap.other_world;
            continue;
        }
        Unit unit{};
        unit.id = handle;
        unit.nodes = nodes(handle);
        unit.hash = resource(handle);
        unit.meshes = meshes(handle);
        // The SDK exposes the count but no per-light getter. Do not infer
        // enablement or a live intensity from this count.
        if (lights) unit.lights = lights(handle);
        unit.terrains = terrains(handle);
        if (!levels.empty()) {
            const auto it = levels.find(reinterpret_cast<uintptr_t>(unit_level(handle)));
            if (it != levels.end()) unit.level = it->second;
        }
        const auto root = unit.nodes ? pose(handle, 0) : nullptr;
        if (!root || api->read(reinterpret_cast<uintptr_t>(root), unit.pose.data(), sizeof(Matrix)) ||
            !finite(unit.pose)) {
            ++snap.no_pose;
            snap.unplaced.emplace_back(unit);
            continue;
        }
        unit.name = unit_id ? unit_id(handle) : 0;
        snap.units.emplace_back(unit);
    }
    api->log(mod, "world=%u registry=%u captured=%u invalid=%u other_world=%u no_pose=%u",
             snap.world_count, count, static_cast<unsigned>(snap.units.size()), snap.invalid,
             snap.other_world, snap.no_pose);
    if (snap.units.empty()) throw std::runtime_error("No valid main-world units");
    return snap;
}

static void matrix(std::ostream &out, const Matrix &m) {
    out << '[';
    for (size_t i = 0; i < m.size(); ++i) {
        if (i) out << ',';
        out << m[i];
    }
    out << ']';
}
} // namespace hd2snap

#include "nodes.h"

namespace hd2snap {

static void publish(const Snapshot &s, const fs::path &dir, const fs::path &logs,
                    uint32_t state, bool landed, bool test) {
    const auto temp = dir / "scene.json.tmp";
    std::ofstream out;
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out.open(temp, std::ios::binary);
    out.imbue(std::locale::classic());
    out << std::setprecision(std::numeric_limits<float>::max_digits10) << std::boolalpha;
    out << "{\"version\":1,\"build\":\"" << game_build << "\",\"mod_version\":\"0.4.0\",\"test_only\":" << test
        << ",\"game_state\":" << state << ",\"landed_event\":" << landed
        << ",\"world_count\":" << s.world_count << ",\"registry_count\":" << s.registry_count
        << ",\"skipped\":{\"invalid\":" << s.invalid << ",\"other_world\":" << s.other_world
        << ",\"no_pose\":" << s.no_pose << "},\"terrain\":" << s.terrain;
    if (s.nodes_saved) out << ",\"nodes_file\":\"nodes.json\"";
    const auto session = logs.filename().u8string();
    if (!session.empty() && session.find_first_not_of("0123456789abcdefABCDEF-") == std::string::npos)
        out << ",\"session\":\"" << session << '"';
    if (!test) {
        const auto start = last_start(logs);
        if (!start.empty()) out << ",\"mission_start\":\"" << start << '"';
    }
    out << ",\"camera\":";
    if (s.camera_ok) matrix(out, s.camera);
    else out << "null";
    out << ",\"unplaced\":[";
    for (const auto &u : s.unplaced) {
        if (&u != &s.unplaced.front()) out << ',';
        out << "{\"id\":" << u.id << ",\"hash\":\"0x" << std::hex << std::setfill('0')
            << std::setw(16) << u.hash << std::dec << "\",\"meshes\":" << u.meshes
            << ",\"terrains\":" << u.terrains << ",\"nodes\":" << u.nodes
            << ",\"level\":" << u.level << ",\"reason\":\"" << (u.nodes ? "invalid_pose" : "no_nodes") << "\"}";
    }
    out << "],\"units\":[";
    bool comma = false;
    for (const auto &u : s.units) {
        if (comma) out << ',';
        comma = true;
        out << "\n{\"id\":" << u.id << std::hex << std::setfill('0')
            << ",\"hash\":\"0x" << std::setw(16) << u.hash
            << "\",\"unit_id\":\"0x" << std::setw(16) << u.name << std::dec
            << "\",\"meshes\":" << u.meshes << ",\"terrains\":" << u.terrains;
        if (s.light_count_available) out << ",\"lights\":" << u.lights;
        out << ",\"nodes\":" << u.nodes << ",\"level\":" << u.level << ",\"pose\":";
        matrix(out, u.pose);
        out << '}';
    }
    out << "]}\n";
    out.close();
    if (!MoveFileExW(temp.c_str(), (dir / "scene.json").c_str(), MOVEFILE_WRITE_THROUGH))
        throw std::system_error(static_cast<int>(GetLastError()), std::system_category(), "Publish scene.json");
}

static void capture(HfMod *mod, uint32_t state, bool test) {
    const auto api = HF_API(mod);
#if !defined(HD2_TEST) && !defined(HD2_GENERATE)
    LARGE_INTEGER trigger{};
    QueryPerformanceCounter(&trigger);
    const auto window = GetForegroundWindow();
    hd2_reference::Capture reference;
#endif
    api->set_status(mod, "Capturing scene...");
#if !defined(HD2_TEST)
    if (test) hd2_terrain::probe(api, mod);
#endif
    auto snap = read_world(mod);
    bool terrain_complete = false;
    const auto dir = new_directory(context.folder);
#if !defined(HD2_TEST) && !defined(HD2_GENERATE)
    if (!test) reference.start(dir, window, trigger);
#endif
#if !defined(HD2_TEST)
    // Sample shading before terrain/scatter reconstruction can take seconds.
    if (!test) {
        try {
            hd2_environment::capture(dir, api, mod);
        } catch (const std::exception &e) {
            api->log(mod, "Environment capture failed: %s", e.what());
        }
    }
#endif
    try {
        capture_nodes(mod, snap, dir);
        snap.nodes_saved = true;
    } catch (const std::exception &e) {
        api->log(mod, "Node capture failed: %s", e.what());
    }
    if (!test) {
        try {
            snap.terrain = capture_terrain(dir.c_str(), api, mod, terrain_complete);
        } catch (const std::exception &e) {
            api->log(mod, "Terrain capture failed: %s", e.what());
        }
#if !defined(HD2_TEST)
        try {
            hd2_water::capture(dir, api, mod);
        } catch (const std::exception &e) {
            api->log(mod, "Water capture failed: %s", e.what());
        }
#if !defined(HD2_GENERATE)
        try {
            reference.publish(dir);
            api->log(mod, "Window reference: %s (%ld)", reference.result.status, reference.result.error);
        } catch (const std::exception &e) {
            api->log(mod, "Reference report failed: %s", e.what());
        }
#endif
#endif
    }
    const char *logs = api->logs_folder(mod);
    publish(snap, dir, fs::u8path(logs ? logs : ""), state, context.landed, test);
    api->log(mod, "Published %s, diagnostic=%d terrain=%d", dir.u8string().c_str(), test, snap.terrain);
    // The external watcher schedules the UE conversion after this atomic publication.
    const bool missing_poses = std::any_of(snap.unplaced.begin(), snap.unplaced.end(),
                                          [](const Unit& u) { return u.meshes != 0; });
    api->set_status(mod, test ? "Diagnostic scene saved" :
                    !snap.terrain ? "Scene saved without terrain, check mod log" :
                    !terrain_complete ? "Scene saved with incomplete scatter or levels, check mod log" :
                    !snap.nodes_saved || missing_poses ? "Scene saved with incomplete poses, check mod log" :
                    "Mission scene saved");
}

#if defined(HD2_GENERATE)
#include "generation.h"
#else
static void tick(HfMod *mod, float, void *) {
    const auto api = HF_API(mod);
    try {
        const auto state = api->game_state(mod);
        if (state != HF_STATE_MISSION && state != HF_STATE_PREPARE_MISSION) context.landed = false;
#if !defined(HD2_TEST)
        hd2_water::observe(api, mod, state);
        hd2_panel::tick(api, mod, state, context.landed);
#endif
        const bool down = (GetAsyncKeyState(VK_F9) & 0x8000) != 0;
        bool trigger = down && !context.pressed;
        context.pressed = down;
        if (trigger) {
            DWORD pid = 0;
            GetWindowThreadProcessId(GetForegroundWindow(), &pid);
            trigger = pid == GetCurrentProcessId();
        }
        if (state == HF_STATE_MISSION) {
            if (trigger) capture(mod, state, false);
            return;
        }
        if (state != HF_STATE_SHIP && state != HF_STATE_TITLE) return;
        const auto now = GetTickCount64();
        const bool diagnostic = trigger && (GetAsyncKeyState(VK_CONTROL) & 0x8000);
        if (!diagnostic && now < context.next_test_check) return;
        context.next_test_check = now + 2000;
        const auto sentinel = context.folder / "test_once.txt";
        if (!diagnostic && GetFileAttributesW(sentinel.c_str()) == INVALID_FILE_ATTRIBUTES) return;
        capture(mod, state, true);
        if (!diagnostic && !DeleteFileW(sentinel.c_str())) {
            context.next_test_check = UINT64_MAX;
            api->log(mod, "Unable to consume test_once.txt (%lu)", GetLastError());
        }
    } catch (const std::exception &e) {
        api->log(mod, "Capture failed: %s", e.what());
        api->set_status(mod, "Scene capture failed, check mod log");
    }
}
#endif
} // namespace hd2snap

HF_MOD_EXPORT int hellforge_mod_init(const HfApi *api, HfMod *mod) {
    if (!api || !mod || api->version < 20 || api->size < offsetof(HfApi, set_status) + sizeof(api->set_status) ||
        !api->log || !api->build_id || !api->game_state || !api->on_game_thread || !api->read ||
        !api->mod_folder || !api->logs_folder || !api->set_status || !api->function ||
        !api->module_base || !api->global) return 1;
    const char *build = api->build_id();
    const char *folder = api->mod_folder(mod);
    if (!build || strcmp(build, hd2snap::game_build) || !folder || !*folder) {
        api->log(mod, "Expected HellForge 25480438 and a mod folder");
        return 1;
    }
    try {
        hd2snap::context.folder = std::filesystem::u8path(folder);
    } catch (const std::exception &e) {
        api->log(mod, "Cannot resolve mod folder: %s", e.what());
        return 1;
    }
    if (hf_on_game_thread(mod, hd2snap::tick, nullptr) != 0) {
        api->log(mod, "Game thread registration failed");
        return 1;
    }
    if (!api->subscribe || hf_on_player_spawn(mod, [](HfMod *, const HfPlayerEvent *e, void *) {
        if (e->local) hd2snap::context.landed = true;
    }, nullptr, 0) != 0) api->log(mod, "Local landing event unavailable");
#if defined(HD2_GENERATE)
    api->set_status(mod, "Waiting for an offline generation request");
#elif defined(HD2_TEST)
    api->set_status(mod, "F9 during an offline mission to save the scene");
#else
    if (hd2_panel::init(api, mod, hd2snap::context.folder)) {
        api->set_status(mod, "F7 overlay | F6 pages | F5 history | F9 save mission");
    } else {
        api->log(mod, "Scene overlay unavailable. Check the SDK and F7 binding.");
        api->set_status(mod, "F9 during an offline mission to save the scene");
    }
#endif
    return 0;
}
