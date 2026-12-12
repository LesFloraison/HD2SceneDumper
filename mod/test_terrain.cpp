// Compile with mod/build.ps1 -Test. All inputs live inside this test process.
#include "terrain.h"
#include <cassert>
#include <iostream>
#include <sstream>

namespace {
using namespace hd2_terrain;
using hd2_world::ArrayHeader;
constexpr uint64_t speciesId = 0xa12b3456789abcdeULL;
uint16_t heights[6]{1, 20, 100, 560, 2100, 65535};
uint32_t materials[4]{0x08430203, 0x0100ff00, 0x40000000, 0x040800ff};
uint32_t zones[4]{127, 0, 20, 63};
uint32_t palette[1]{7};
Point points[1024]{};
Tile tile{32, 1.0f, 1.0f, 0, Address(points)};
Texture textures[3]{{3, 2, {}, Address(heights)}, {2, 2, {}, Address(materials)},
                    {2, 2, {}, Address(zones)}};
Context ctx{Address(palette), 1, 16.f*16.f,
            {Address(textures), Address(textures+1), Address(textures+2)}, 2};
Species sp{};
int total, world, manager, resource, dummyGame, dummyEngine, treeTable;
int forest, treeResource, level;
Address levels[]{Address(&level)};
Tree trees[2]{};
uint32_t handles[2]{UINT32_MAX, 1024};
ArrayHeader treeHeader{0, 2, Address(trees)}, handleHeader{0, 2, Address(handles)};
void* game = &dummyGame;
void* engine = &dummyEngine;
bool resident = true, mismatch, failCallback, oldLoader;
const char* build = "25480438";
uint32_t populate(int32_t x, int32_t y, int32_t cell, uint64_t, Instance* out, uint32_t cap, Species* data) {
    assert(cell == 16 && cap == 256 && data->id == speciesId);
    assert(data != &sp && data->context != sp.context && data->tile != sp.tile);
    const auto& snapshot = *reinterpret_cast<const Context*>(data->context);
    assert(snapshot.palette != ctx.palette && *reinterpret_cast<const uint32_t*>(snapshot.palette) == 7);
    auto& height = *reinterpret_cast<const Texture*>(snapshot.texture[0]);
    assert(height.data != textures[0].data);
    assert(std::memcmp(reinterpret_cast<void*>(height.data), heights, sizeof heights) == 0);
    ++total;
    if (failCallback) return cap + 1;
    if (x != 0 || y != 0) return 0;
    out[0] = {4, 5, 6, 0.8f, {0,0,1}, 0, {1,0,0}, 0};
    return 1;
}
Address module;
float get_cell(void* w, uint64_t id) {
    assert(w == &world && id == speciesId);
    return 16;
}
uint8_t available(uint64_t type, uint64_t id) {
    return resident && ((type == kSpeedTree && id == speciesId) || (type == 1 && id == 2));
}
int memory_read(Address address, void* out, size_t size) {
    if (address == module + kContext) {
        assert(size == sizeof(ctx));
        std::memcpy(out, &ctx, size);
    } else if (address == module + kCount) {
        *static_cast<uint32_t*>(out) = 1;
    } else if (address == module + kContext + sizeof(ctx)) {
        assert(size == sizeof(sp));
        std::memcpy(out, &sp, size);
    } else if (address == module + kPopulate) {
        constexpr uint8_t entry[]{0x40, 0x55, 0x53, 0x56, 0x57, 0x41, 0x54, 0x41, 0x56, 0x41, 0x57,
                                  0x48, 0x8d, 0xac, 0x24, 0xe0, 0xfe, 0xff, 0xff,
                                  0x48, 0x81, 0xec, 0x20, 0x02, 0x00, 0x00};
        assert(size == sizeof(entry));
        std::memcpy(out, entry, size);
        if (mismatch) *static_cast<uint8_t*>(out) = 0;
    } else if (address == Address(&dummyGame) + 0xac474) {
        *static_cast<uint32_t*>(out) = 2;
    } else if (address == Address(&world) + 0x2301e8) {
        *static_cast<void**>(out) = &manager;
    } else if (address == Address(&world) + 0x230588) {
        *static_cast<ArrayHeader*>(out) = {1, 1, Address(levels)};
    } else if (address == Address(&level) + 0x18) {
        *static_cast<Address*>(out) = Address(&world);
    } else if (address == Address(&level) + 0x358) {
        *static_cast<uint64_t*>(out) = 0x0123456789abcdefULL;
    } else if (address == Address(&level) + 0x20) {
        float pose[]{1,0,0,0,0,1,0,0,0,0,1,0,-25,32,0,1};
        std::memcpy(out, pose, sizeof(pose));
    } else if (address == Address(&world) + 0x2308b8) {
        *static_cast<Address*>(out) = Address(&forest);
    } else if (address == Address(&forest) + 0xf0) {
        *static_cast<ArrayHeader*>(out) = treeHeader;
    } else if (address == Address(&forest) + 0x108) {
        *static_cast<ArrayHeader*>(out) = handleHeader;
    } else if (address == Address(&treeResource) + 0xd0) {
        *static_cast<uint64_t*>(out) = speciesId;
    } else if (address == Address(&resource) + 0xe4) {
        *static_cast<float*>(out) = 16;
    } else if (address == Address(&dummyEngine) + 0x140) {
        *static_cast<Address*>(out) = Address(&treeTable);
    } else if (address == Address(&treeTable) + 0xb0) {
        *static_cast<Address*>(out) = Address(get_cell);
    } else std::memcpy(out, reinterpret_cast<void*>(address), size);
    return 0;
}
uint8_t can_get(void* m, const uint64_t* t, const uint64_t* id) {
    assert(m == &manager && *t == kSpeedTree && *id == speciesId);
    return resident;
}
void* get(void* m, const uint64_t* t, const uint64_t* id, uint64_t* resolved) {
    assert(can_get(m,t,id));
    *resolved = *id;
    return &resource;
}
void* main_world() { return &world; }
Address function(HfMod*, const char* name) {
    if (!std::strcmp(name, "MainWorld")) return Address(main_world);
    if (!std::strcmp(name, "CanGetResource")) return Address(available);
    if (oldLoader) return 0;
    if (!std::strcmp(name, "ResourceManagerCanGet")) return Address(can_get);
    if (!std::strcmp(name, "ResourceManagerGet")) return Address(get);
    return 0;
}
void ignore_log(HfMod*,const char*,...) {}
std::string load(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    assert(input);
    std::ostringstream buf;
    buf << input.rdbuf();
    return buf.str();
}
}

int main() {
    module = Address(populate) - kPopulate;
    const std::filesystem::path dir = L"test-terrain-capture";
    std::filesystem::create_directories(dir);
    HfApi api{};
    api.size = sizeof(api);
    api.read = memory_read;
    api.module_base = [](const char* name, size_t* size) {
        if (!std::strcmp(name, "game.dll")) { *size = 0x4744000; return module; }
        *size = 0x39e8000;
        return Address(get_cell) - 0x313dc0;
    };
    api.build_id = [] { return build; };
    api.log = ignore_log;
    api.function = function;
    api.global = [](HfMod*, const char* name) {
        return !std::strcmp(name, "Game") ? Address(&game) : Address(&engine);
    };
    api.resource_hash = [](const char* path) -> uint64_t {
        if (!std::strcmp(path, "unit")) return 1;
        return std::strstr(path, "/deciduous_planet_specific_projector") ? 2 : 0;
    };
    const HfApi* sdk = &api;
    auto* mod = reinterpret_cast<HfMod*>(&sdk);
    sp.id = speciesId;
    sp.count = 1;
    sp.context = module + kContext;
    sp.tile = Address(&tile);
    sp.zones[0].key = 7;
    sp.zones[0].rules[0] = {0, 65535, 0.8f, 1.2f, 3, 2};
    bool complete{};
    const auto run = [&]() { return capture_terrain(dir.c_str(), &api, mod, complete); };
    assert(checked_callback(&api, module) == &populate);
    assert(run() && complete);
    assert(total == 25);
    auto bytes = load(dir / L"scatter.bin");
    assert(bytes.size() == 56);
    Record rec{};
    std::memcpy(&rec, bytes.data(), sizeof(rec));
    assert(rec.id == speciesId && rec.instance.y == 5 && rec.instance.right[0] == 1);
    assert(load(dir / L"height.u16") == std::string(reinterpret_cast<char*>(heights), sizeof(heights)));
    assert(load(dir / L"material.u32") == std::string(reinterpret_cast<char*>(materials), sizeof(materials)));
    assert(load(dir / L"zone.u32") == std::string(reinterpret_cast<char*>(zones), sizeof(zones)));
    auto meta = [&]() { return load(dir / L"terrain.json"); };
    assert(meta().find("\"scatter_complete\":true") != std::string::npos);
    mismatch = true;
    assert(run() && !complete && total == 25 && meta().find("callback_mismatch") != std::string::npos);
    assert(load(dir / L"scatter.bin").empty());
    mismatch = false;
    resident = false;
    assert(run() && !complete && total == 25 && meta().find("resource_unavailable") != std::string::npos);
    resident = true;
    failCallback = true;
    assert(run() && total == 26 && meta().find("callback_error") != std::string::npos);
    failCallback = false;
    ctx.filter = 0;
    assert(run() && total == 26 && meta().find("inactive") != std::string::npos);
    ctx.filter = 2;
    textures[0].width = UINT32_MAX;
    assert(!run());
    textures[0].width = 3;
    build = "unknown";
    assert(!run());
    build = "25480438";
    assert(run() && total == 51);
    oldLoader = true;
    assert(run() && total == 76 && meta().find("\"cell_source\":\"engine_api\"") != std::string::npos);
    assert(meta().find("\"projectors\":[\"deciduous_planet_specific_projector\"]") != std::string::npos);
    assert(load(dir / L"stamps.json").find("0x0123456789abcdef") != std::string::npos);
    const float half = std::sqrt(0.5f);
    trees[1] = {Address(&treeResource), 61, 45, -9, 1.25f, 0, 0, half, half, 1};
    treeHeader.count = handleHeader.count = 2;
    assert(run() && meta().find("\"static_tree_count\":1") != std::string::npos);
    bytes = load(dir / L"scatter.bin");
    assert(bytes.size() == 112);
    std::memcpy(&rec, bytes.data() + 56, sizeof(rec));
    assert(rec.id == speciesId && rec.instance.x == 61 && rec.instance.scale == 1.25f);
    assert(std::abs(rec.instance.right[0]) < 0.0001f && std::abs(rec.instance.right[1] - 1) < 0.0001f);
    assert(rec.instance.up[2] == 1);
    trees[1].slot = 0;
    assert(run() && !complete && meta().find("\"static_rejected\":1") != std::string::npos);
    assert(meta().find("\"scatter_complete\":false") != std::string::npos);
    trees[1].slot = 1;
    assert(run() && complete && meta().find("\"scatter_complete\":true") != std::string::npos);
    std::cout << "Terrain and scatter fixture passed.\n";
}
