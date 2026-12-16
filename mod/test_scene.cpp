// Native SDK fixture. No game process, game files or launched converter required.
#define HD2_TEST
#include "scene.cpp"
#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <iostream>
#include <iterator>

using namespace hd2snap;
namespace {
struct MockUnit {
    uint64_t reserved;
    uint32_t handle;
    uint32_t padding[3];
    void *owner;
    uint8_t graph_and_components[0x100]{};
};
static_assert(offsetof(MockUnit, owner) == 0x18);
static_assert(sizeof(MockUnit) == 0x120);
std::vector<uint8_t> world(0x230A00);
Matrix origin{1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -1.25f, 80.5f, 500.f, 1};
Matrix world_poses[]{origin, {0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 2, 0, .75f, 83.5f, 504.f, 1}, origin};
std::array<float, 15> local_pose{0, 1, 0, -1, 0, 0, 0, 0, 1, 2, 3, 4, 1, 1, 2};
std::array<float, 15> leaf_local{1, 0, 0, 0, 1, 0, 0, 0, 1, 1, 2, 3, 1, 1, 1};
uint32_t parent_raw[]{0, 1, (5u << 16) | 1u};
bool leaf_present = false;
uint8_t mock_meshes[4][0xe0]{}, mock_camera[0x54]{};
HfEngineCore core{};
auto *core_ptr = &core;
int renderer;
uint32_t mock_width = 3440, mock_height = 1440;
uintptr_t camera_slots[]{uintptr_t(mock_camera), 0};
bool extra_getters = true;
uintptr_t blocked_read = 0;
MockUnit valid{0, max_slots * 2 + 1, {}, world.data()};
MockUnit foreign{0, 2, {}, nullptr};
MockUnit stale{0, 3, {}, world.data()};
MockUnit no_nodes{0, 4, {}, world.data()};
void *entries[] = {nullptr, &valid, &foreign, &stale, &no_nodes};
uint8_t generations[] = {0, 2, 0, 1, 0};
int first_level, assigned_level, unknown_level;
uintptr_t world_levels[]{uintptr_t(&first_level), 0, uintptr_t(&assigned_level)};
HfUnitRegistry registry{};
auto *registry_ptr = &registry;
std::string folder, logs;
HfTickCallback registered;
uint32_t state = HF_STATE_SHIP;
void log_msg(HfMod *, const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    vprintf(fmt, args);
    va_end(args);
    puts("");
}
uintptr_t lookup(HfMod *, const char *name) {
    if (!strcmp(name, "MainWorld"))
        return reinterpret_cast<uintptr_t>(+[]() -> void * { return world.data(); });
    if (!strcmp(name, "UnitFromHandle"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t id) { return entries[id & (max_slots - 1)]; });
    if (!strcmp(name, "UnitAlive"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t) -> uint8_t { return 1; });
    if (!strcmp(name, "UnitResourceName"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t) { return 0xfee1000000000001ULL; });
    if (!strcmp(name, "UnitWorldPose"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t, int32_t i) -> const float * { return world_poses[i].data(); });
    if (!strcmp(name, "UnitNumSceneGraphItems"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t id) { return id == 4 ? 0u : 3u; });
    if (!strcmp(name, "UnitNumMeshes"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t) { return 42u; });
    if (!strcmp(name, "UnitNumTerrains"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t) { return 0u; });
    if (!strcmp(name, "UnitLevel"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t id) -> void * {
            return id == 4 ? &unknown_level : &assigned_level;
        });
    if (!extra_getters) return 0;
    if (!strcmp(name, "UnitNumLights"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t id) { return id == 4 ? 0u : 2u; });
    if (!strcmp(name, "RendererWindowSize"))
        return reinterpret_cast<uintptr_t>(+[](void *ptr, uint32_t id, uint32_t *width, uint32_t *height) {
            assert(ptr == &renderer && id == 0xffffffu);
            *width = mock_width;
            *height = mock_height;
        });
    if (!strcmp(name, "UnitLocalPose"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t, int32_t i) -> const float * {
            return i == 1 ? local_pose.data() : i == 2 && leaf_present ? leaf_local.data() : nullptr;
        });
    if (!strcmp(name, "UnitSceneGraphParent"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t, int32_t i) {
            return parent_raw[i];
        });
    if (!strcmp(name, "UnitNumCameras"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t) { return 1u; });
    if (!strcmp(name, "UnitMesh"))
        return reinterpret_cast<uintptr_t>(+[](uint32_t, int32_t i) -> void * {
            return i < 4 ? mock_meshes[i] : nullptr;
        });
    return 0;
}

template<typename T>
void fixture_field(void *ptr, size_t offset, const T &value) {
    memcpy(static_cast<uint8_t *>(ptr) + offset, &value, sizeof(value));
}

template<typename T>
std::vector<T> records(const fs::path &path, size_t count) {
    assert(fs::file_size(path) == count * sizeof(T));
    std::vector<T> result(count);
    std::ifstream stream(path, std::ios::binary);
    stream.read(reinterpret_cast<char *>(result.data()), result.size() * sizeof(T));
    assert(stream);
    return result;
}

std::string contents(const fs::path &path) {
    std::ifstream stream(path, std::ios::binary);
    assert(stream);
    return {std::istreambuf_iterator<char>(stream), {}};
}
}

int wmain(int argc, wchar_t **argv) {
    auto root = fs::current_path() / ("test-scene-" + std::to_string(GetCurrentProcessId()));
    if (!fs::create_directory(root)) return 1;
    const auto mod_dir = root / L"测试 Mod";
    const auto output = root / L"导出 Test";
    const auto logs_dir = root / "deadbeef";
    const auto bodies = logs_dir / "backend" / "mission-bodies";
    fs::create_directories(mod_dir);
    fs::create_directories(bodies);
    folder = mod_dir.u8string();
    logs = logs_dir.u8string();
    std::ofstream(mod_dir / "outputs.txt") << output.u8string() << "\n";
    std::ofstream(mod_dir / "test_once.txt") << "diagnostic";
    std::ofstream(bodies / "124412345-Operation_Mission_Start.json") << "{}";
    assert(last_start(logs_dir) == "124412345-Operation_Mission_Start.json");
    const uint32_t main_count = 2;
    const hd2_world::ArrayHeader level_header{3, 3, uintptr_t(world_levels)};
    memcpy(world.data() + 0x230588, &level_header, sizeof(level_header));
    memcpy(world.data() + 0x2305B8, &main_count, sizeof(main_count));
    memcpy(world.data() + 0x230920, origin.data(), sizeof(origin));
    world_poses[2][8] = std::numeric_limits<float>::quiet_NaN();
    fixture_field(&valid, 0x88, uintptr_t(world_poses));
    fixture_field(&valid, 0x110, hd2_world::ArrayHeader{1, 1, uintptr_t(camera_slots)});
    const auto graph = uintptr_t(&valid) + 0x60;
    fixture_field(mock_camera, 0x18, graph);
    fixture_field(mock_camera, 0x28, 0.125f);
    fixture_field(mock_camera, 0x2c, 2000.f);
    fixture_field(mock_camera, 0x30, 1u);
    fixture_field(mock_camera, 0x34, 1.25f);
    fixture_field(mock_camera, 0x50, 0u);
    fixture_field(&core, 0x338, &renderer);
    for (auto &m : mock_meshes) {
        fixture_field(m, 0x90, graph);
        fixture_field(m, 0x98, 1);
        fixture_field(m, 0xd0, 0x89abcdefu);
        fixture_field(m, 0xdc, uint8_t(0xfe));
    }
    fixture_field(mock_meshes[1], 0x90, uintptr_t(&foreign) + 0x60); // Wrong owner
    fixture_field(mock_meshes[2], 0x98, 4); // Out of range
    blocked_read = uintptr_t(mock_meshes[3]) + 0xdc;
    registry.objects = entries;
    registry.count = 5;
    registry.generations = generations;
    HfApi api{};
    api.size = sizeof(api);
    api.version = HF_MOD_SDK_VERSION;
    api.log = log_msg;
    api.build_id = [] { return game_build; };
    api.mod_folder = [](HfMod *) { return folder.c_str(); };
    api.logs_folder = [](HfMod *) { return logs.c_str(); };
    api.game_state = [](HfMod *) { return state; };
    api.global = [](HfMod *, const char *name) -> uintptr_t {
        if (!strcmp(name, "EngineCore")) return reinterpret_cast<uintptr_t>(&core_ptr);
        return !strcmp(name, "UnitRegistry") ? reinterpret_cast<uintptr_t>(&registry_ptr) : 0;
    };
    api.function = lookup;
    api.module_base = [](const char *, size_t *) -> uintptr_t { return 0; };
    api.on_game_thread = [](HfMod *, HfTickCallback tick_handler, void *) {
        registered = tick_handler;
        return 1;
    };
    api.read = [](uintptr_t from, void *to, size_t bytes) {
        if (from == blocked_read) return 1;
        memcpy(to, reinterpret_cast<const void *>(from), bytes);
        return 0;
    };
    api.set_status = [](HfMod *, const char *) {};
    const HfApi *view = &api;
    auto *mod = reinterpret_cast<HfMod *>(&view);
    assert(hellforge_mod_init(&api, mod) == 0 && registered);
    state = HF_STATE_MISSION;
    registered(mod, 0, nullptr);
    assert(!fs::exists(output)); // No file trigger in live mission mode.
    state = HF_STATE_SHIP;
    registered(mod, 0, nullptr);
    assert(!fs::exists(mod_dir / "test_once.txt"));
    const auto dir = fs::directory_iterator(output)->path();
    assert(!fs::exists(dir / "scene.json.tmp"));
    const auto data = contents(dir / "scene.json");
    for (auto expected : {"\"test_only\":true", "\"session\":\"deadbeef\"", "\"id\":8388609",
                         "\"hash\":\"0xfee1000000000001\"", "\"meshes\":42", "\"lights\":2", "-1.25,80.5,500,1",
                         "\"invalid\":1,\"other_world\":1,\"no_pose\":1",
                         "\"unplaced\":[{\"id\":4", "\"level\":0,\"reason\":\"no_nodes\"",
                         "\"level\":3,\"pose\":[", "\"nodes_file\":\"nodes.json\""}) {
        assert(data.find(expected) != std::string::npos);
    }
    const auto metadata = contents(dir / "nodes.json");
    for (auto expected : {"\"validated_camera_count\":1", "\"matches_last_render\":true",
                          "\"vertical_fov\":1.25", "\"active_camera_verified\":false",
                          "\"frustum_mode\":0", "\"back_buffer_size\":[3440,1440]",
                          "\"viewport_size_verified\":false",
                          "\"world_valid\":2,\"local_valid\":1,\"parent_valid\":2",
                          "\"count\":42,\"node_valid\":2,\"mask_read\":1",
                          "\"visibility_semantics_verified\":false"}) {
        assert(metadata.find(expected) != std::string::npos);
    }
    for (const auto file : {"nodes.bin.tmp", "meshes.bin.tmp", "nodes.json.tmp"})
        assert(!fs::exists(dir / file));
    const auto nodes = records<detail::NodeRecord>(dir / "nodes.bin", 3);
    assert(nodes[0].flags == 5 && nodes[0].parent == -1 && nodes[0].world == origin);
    assert(nodes[1].unit == valid.handle && nodes[1].index == 1 && nodes[1].parent == 0);
    assert(nodes[1].flags == 7 && nodes[1].local == local_pose && nodes[1].world == world_poses[1]);
    assert(nodes[2].flags == 0 && nodes[2].parent == -1 && nodes[2].world == Matrix{});
    const auto meshes = records<detail::MeshRecord>(dir / "meshes.bin", 42);
    assert(meshes[0].flags == 7 && meshes[0].node == 1 && meshes[0].index == 0);
    assert(meshes[0].visibility_raw == 0xfe && meshes[0].name_key == 0x89abcdefu);
    assert(meshes[1].flags == 0 && meshes[1].node == -1);
    assert(meshes[2].flags == 0 && meshes[2].node == -1);
    assert(meshes[3].flags == 3 && meshes[3].visibility_raw == 0);
    assert(meshes[41].flags == 0 && meshes[41].node == -1);
    // Optionally keep the native records for cross-language reader tests.
    if (argc == 3 && std::wstring(argv[1]) == L"--export-fixture") {
        const fs::path fixture(argv[2]);
        if (!fs::create_directory(fixture)) throw std::runtime_error("Fixture path already exists");
        for (const auto name : {"scene.json", "nodes.json", "nodes.bin", "meshes.bin"})
            fs::copy_file(dir / name, fixture / name);
    }

    const auto uncertain = root / "uncertain";
    fs::create_directory(uncertain);
    blocked_read = uintptr_t(mock_camera) + 0x50;
    mock_height = 0;
    capture_nodes(mod, read_world(mod), uncertain);
    const auto no_mode = contents(uncertain / "nodes.json");
    assert(no_mode.find("\"frustum_mode\":null") != std::string::npos);
    assert(no_mode.find("\"back_buffer_size\":null") != std::string::npos);
    assert(no_mode.find("\"validated_camera_count\":1") != std::string::npos);
    blocked_read = 0;
    mock_height = 1440;
    const auto custom = root / "custom";
    fs::create_directory(custom);
    fixture_field(mock_camera, 0x50, 2u);
    core_ptr = nullptr;
    capture_nodes(mod, read_world(mod), custom);
    assert(contents(custom / "nodes.json").find("\"frustum_mode\":2") != std::string::npos);
    assert(contents(custom / "nodes.json").find("\"back_buffer_size\":null") != std::string::npos);
    core_ptr = &core;

    // Reject even a plausible in-range node when the graph's matrix address differs.
    const auto mismatch = root / "mismatch";
    fs::create_directory(mismatch);
    fixture_field(&valid, 0x88, uintptr_t(world_poses + 1));
    capture_nodes(mod, read_world(mod), mismatch);
    assert(contents(mismatch / "nodes.json").find("\"validated_camera_count\":0") != std::string::npos);
    assert(records<detail::MeshRecord>(mismatch / "meshes.bin", 42)[0].flags == 0);
    const auto static_unit = root / "static_unit";
    fs::create_directory(static_unit);
    fixture_field(&valid, 0x70, uintptr_t(world_poses));
    fixture_field(mock_meshes[0], 0x90, uintptr_t(&valid) + 0x48);
    capture_nodes(mod, read_world(mod), static_unit);
    assert(records<detail::MeshRecord>(static_unit / "meshes.bin", 42)[0].flags == 7);

    // Static mesh: null graph is legitimate only when the embedded graph,
    // SDK pose addresses, AABB node, and unique name all corroborate it.
    uint32_t names[]{0x01234567, 0x89abcdef, 0x23456789};
    uint32_t edges[]{0, 1, 0x10001};
    fixture_field(&valid, 0x58, 3u);
    fixture_field(&valid, 0x80, uintptr_t(edges));
    fixture_field(&valid, 0x88, uintptr_t(names));
    fixture_field(mock_meshes[0], 0x90, uintptr_t{});
    fixture_field(mock_meshes[0], 0xc8, 1);
    fixture_field(mock_meshes[1], 0xc8, 1); // A non-null foreign graph must stay rejected.
    parent_raw[0] = UINT32_MAX;
    parent_raw[1] = 0;
    parent_raw[2] = 1;
    leaf_present = true;
    world_poses[2] = world_poses[1];
    world_poses[2][12] -= 2;
    world_poses[2][13] += 1;
    world_poses[2][14] += 6;
    const auto embedded = root / "static_embedded";
    fs::create_directory(embedded);
    capture_nodes(mod, read_world(mod), embedded);
    const auto statics = records<detail::MeshRecord>(embedded / "meshes.bin", 42);
    assert(statics[0].flags == 7 && statics[0].node == 1 && statics[0].name_key == names[1]);
    assert(statics[1].flags == 0 && statics[1].node == -1);
    const auto chain = records<detail::NodeRecord>(embedded / "nodes.bin", 3);
    assert(chain[0].parent == -1 && chain[0].flags == 5);
    assert(chain[1].parent == 0 && chain[1].flags == 7);
    assert(chain[2].parent == 1 && chain[2].flags == 7);
    const auto evidence = contents(embedded / "nodes.json");
    assert(evidence.find("\"parent_index_verified\":2") != std::string::npos);
    assert(evidence.find("\"static_graph_bindings\":1") != std::string::npos);

    detail::UnitGraph info;
    std::vector<const float *> poses{world_poses[0].data(), world_poses[1].data(), world_poses[2].data()};
    const auto check_static = [&] {
        info.load(&api, uintptr_t(&valid), poses, true, true);
        uint32_t name{};
        return info.static_binding(&api, uintptr_t(mock_meshes[0]), 1, poses, name);
    };
    assert(check_static());
    auto leaf = chain[2];
    leaf.parent = -1;
    assert(detail::resolve_parent(leaf, chain, info, 0x10001, 0) && leaf.parent == 1);
    assert(!detail::resolve_parent(leaf, chain, info, 0, UINT32_MAX)); // Graph mismatch.
    leaf.world[12] += .025f;
    assert(!detail::resolve_parent(leaf, chain, info, 1, UINT32_MAX)); // Transform mismatch.
    edges[2] = 0x20001;
    assert(check_static());
    leaf = chain[2];
    assert(!detail::resolve_parent(leaf, chain, info, 2, UINT32_MAX)); // Cycle.
    edges[2] = 0x10001;
    blocked_read = uintptr_t(edges);
    assert(check_static() && info.parents.empty());
    assert(detail::resolve_parent(leaf, chain, info, 1, UINT32_MAX) && leaf.parent == 1);
    assert(detail::resolve_parent(leaf, chain, info, 0x10001, 0) && leaf.parent == 1);
    blocked_read = uintptr_t(names);
    assert(!check_static());
    blocked_read = 0;
    names[2] = names[1];
    assert(!check_static());
    names[2] = 0x23456789;
    fixture_field(mock_meshes[0], 0xc8, 0);
    assert(!check_static());
    fixture_field(mock_meshes[0], 0xc8, 1);
    fixture_field(mock_meshes[0], 0xd0, names[2]);
    assert(!check_static());
    fixture_field(mock_meshes[0], 0xd0, names[1]);
    poses[1] = poses[2];
    assert(!check_static());
    poses[1] = world_poses[1].data();
    assert(check_static());
    fixture_field(&valid, 0x58, 4u);
    assert(!check_static());
    extra_getters = false;
    const auto fallback = root / "fallback";
    fs::create_directory(fallback);
    auto fallback_scene = read_world(mod);
    assert(!fallback_scene.light_count_available);
    capture_nodes(mod, fallback_scene, fallback);
    assert(records<detail::NodeRecord>(fallback / "nodes.bin", 3)[1].flags == 1);
    assert(contents(fallback / "nodes.json").find("\"camera_getter_available\":false") != std::string::npos);
    assert(contents(fallback / "nodes.json").find("\"back_buffer_size\":null") != std::string::npos);
    const hd2_world::ArrayHeader malformed{3, 2, uintptr_t(world_levels)};
    memcpy(world.data() + 0x230588, &malformed, sizeof(malformed));
    assert(read_world(mod).units.at(0).level == 0);
    bool refused = false;
    std::ofstream(mod_dir / "outputs.txt") << "relative/path\n";
    try { new_directory(mod_dir); } catch (const std::runtime_error &) { refused = true; }
    assert(refused);
    api.version = 19;
    assert(hellforge_mod_init(&api, mod) == 1);
    fs::remove_all(root);
    std::cout << "Native scene tests passed\n";
}
