// SDK fixture for mission settings. No process, game files or GPU required.
#include "water.h"
#include <cassert>
#include <iostream>
#include <sstream>
#include <vector>

namespace {
using namespace hd2_water;
constexpr Address base = 0x1000000, game = base + 0x100, level = base + 0xc0000;
constexpr Address registry = level + 0x5000, table = registry + 0x200;
constexpr Address first = table + 0x100 + 28, selected = first + 0x1410 + 24;
constexpr Address state = base + 0xd0000, world = base + 0xe0000;
constexpr Address manager = state + 0x1000, slots = manager + 0x200;
constexpr Address names = slots + 0x100, next = names + 0x100, list = next + 0x100, blob = list + 0x100;
constexpr Address block = base + 0x100000, task = block + 0x19b0 + 8, ctx = block + 0x19b008;
constexpr Address tickets = base + 0x300000, result = tickets + 0x100, pixels = base + 0x400000;
std::vector<uint8_t> memory(0x600000);
const char* build = "25480438";
Address failAddress{};
uint32_t phase = HF_STATE_MISSION;
uint32_t reads{}, largeReads{};
constexpr Address levels = state + 0x3000, stamp = levels + 0x100;
template<class T>
void set(Address address, const T& value) {
    assert(address >= base && address - base + sizeof(value) <= memory.size());
    std::memcpy(memory.data() + address - base, &value, sizeof(value));
}
int memory_read(Address address, void* value, size_t size) {
    ++reads;
    if (size >= 1024 * 1024) ++largeReads;
    if (address == base + 0x347ce48) {
        assert(size == sizeof(Address));
        std::memcpy(value, &state, sizeof(state));
        return 0;
    }
    if (address < base || address - base >= memory.size() ||
        size > memory.size() - (address - base) || address == failAddress) return -1;
    std::memcpy(value, memory.data() + address - base, size);
    return 0;
}
void log_stub(HfMod*, const char*, ...) {}
void* main_world() { return reinterpret_cast<void*>(world); }

void setup_runtime() {
    set(world + 0x230c78, manager);
    set(state + 8, manager);
    set(state + 0x10, 0xa0b9a4b0u);
    set(state + 0x30, 7u);
    set(state + 0x40, -3.f);
    set(manager + 0x90, 6u);
    set(manager + 0x98, slots);
    set(manager + 0xa8, 2u);
    set(manager + 0xac, 4u);
    set(manager + 0xd0, names);
    set(manager + 0xd8, next);
    set(manager + 0xe8, list);
    uint32_t collision[]{3, 1, 4, 7, 2, 0x7fffffff};
    set(slots + 3 * 12, collision);
    set(next + 8, 3u);
    set(names + 12, 0x54198c42u);
    set(list + 24, blob);
    uint32_t header[]{184, 5, 68, 116,
                      0x5df9f437, 0xbffd095a, 0x7967c8fd, 0x8e63db56, 0x3e55a6b4};
    set(blob, header);
    set(blob + 36, 1u);
    set(blob + 44, 1u);
    set(blob + 52, 2u);
    set(blob + 60, .5f);
    set(blob + 68, 2u);
    set(blob + 76, -3.f);
    set(blob + 84, 3u);
    set(blob + 92, (68u << 16) | 116u);
    set(blob + 100, 2u);
    set(blob + 108, -39.f);
    set(blob + 116, "core/stingray_renderer/shading_environment_components/water_surface");
}

void setup_surface() {
    set(level + 0x2c8, block);
    set(block + 0x19b000, 2u);
    set(block + 0x19b004, 2u);
    set(block, 1u);
    set(ctx + 8, level + 0x2d20);
    set(ctx + 0x18, level);
    set(ctx + 0x40, world);
    set(ctx + 0x58, block);
    set(task - 8, 11u);
    set(task - 8 + 0x1988, result + 0x100);
    set(result + 0x100, "generate_water_finalize");
    set(task, tickets);
    set(tickets + 4, 0u);
    set(task + 0x18, result);
    uint32_t info[]{1024, 1024, 22, 492};
    set(result + 8, info);
    set(result + 24, pixels);
    set(pixels, uint16_t{32571});
    set(pixels + 2097150, uint16_t{33504});
}

void setup_stamps() {
    set(world + 0x230588, 4u);
    set(world + 0x23058c, 8u);
    set(world + 0x230590, levels);
    for (unsigned i = 0; i < 4; ++i) {
        const auto item = stamp + i * 0x400;
        set(levels + 8 * i, item);
        set(item + 0x18, world);
        set(item + 0x358, uint64_t(0x1122334455667788ull + i));
        const float pose[]{1,0,0,0, 0,1,0,0, 0,0,1,0, 64.f * i, -7.f, 20.f, 1};
        set(item + 0x20, pose);
    }
}
}

int main() {
    HfApi api{};
    api.size = sizeof(api);
    api.read = memory_read;
    api.game_state = [](HfMod*) { return phase; };
    api.log = log_stub;
    api.function = [](HfMod*, const char* name) {
        assert(!std::strcmp(name, "MainWorld"));
        return Address(main_world);
    };
    api.build_id = [] { return build; };
    api.module_base = [](const char* name, size_t* bytes) {
        assert(!std::strcmp(name, "game.dll"));
        *bytes = 0x4744000;
        return base;
    };
    api.global = [](HfMod*, const char* name) {
        assert(!std::strcmp(name, "Game"));
        return base;
    };
    const HfApi* sdk = &api;
    auto* mod = reinterpret_cast<HfMod*>(&sdk);
    const std::filesystem::path dir = L"test-water-capture";
    std::filesystem::create_directories(dir);
    const auto run = [&] { return hd2_water::capture(dir, &api, mod); };
    const auto json = [&] {
        std::ifstream input(dir / L"water.json", std::ios::binary);
        assert(input);
        std::ostringstream text;
        text << input.rdbuf();
        return text.str();
    };
    const auto reject = [&](const char* status) {
        assert(!run());
        const auto text = json();
        assert(text.find(status) != std::string::npos);
        assert(text.find("\"water_level_m\"") == std::string::npos);
    };

    set(base, game);
    set(game + 0xae288, level);
    set(level + 0x2d0, registry);
    set(registry + 0x58, table);
    set(table + 8, first);
    set(table + 16, selected);
    set(first - 28, uint32_t{2});
    const Header hdr{0x444c444c, 1, 0x05d2d521, 0x1410, 1, 0};
    set(first - 24, hdr);
    set(selected - 24, hdr);
    set(first + 0x44, -81.f);
    set(selected + 8, uint32_t{17});
    set(selected + 0x34, -500.f);
    set(selected + 0x44, -1.875f);
    set(selected + 0x48, FLT_MAX);
    set(level + 0x2dd0, selected);
    const Address entry = selected + 0x93c + 7 * 0x11c;
    set(level + 0x2de0, entry);
    assert(run());
    const auto text = json();
    for (const char* token : {"\"region_index\":2", "\"entry_index\":7",
            "\"environmental_effect_type\":17", "\"water_level_m\":-1.875",
            "\"vista_water_level_m\":null", "\"runtime_water_z_m\":null",
            "\"water_enabled\":null", "\"surface_height_file\":null"})
        assert(text.find(token) != std::string::npos);
    set(selected + 0x48, 2.125f);
    assert(run() && json().find("\"vista_water_level_m\":2.125") != std::string::npos);
    set(level + 0x2de0, entry + 1);
    reject("entry_mismatch");
    set(level + 0x2de0, entry + 0x11c);
    reject("entry_mismatch");
    set(level + 0x2de0, entry);
    set(selected - 24 + 8, uint32_t{1});
    reject("region_layout_mismatch");
    set(selected - 24, hdr);
    set(table + 16, first);
    reject("region_not_registered");
    set(table + 16, selected);
    set(first - 28, UINT32_MAX);
    reject("registry_unavailable");
    set(first - 28, uint32_t{2});
    set(selected + 0x48, NAN);
    reject("invalid_settings");
    set(selected + 0x48, FLT_MAX);
    failAddress = selected + 0x44;
    reject("invalid_settings");
    failAddress = 0;
    set(game + 0xae288, Address{});
    reject("level_unavailable");
    build = "unknown";
    reject("unsupported_build");
    build = "25480438";
    set(game + 0xae288, level);
    set(level + 0x2dd0, first);
    set(level + 0x2de0, first + 0x93c);
    assert(run() && json().find("\"water_level_m\":-81") != std::string::npos);
    setup_runtime();
    assert(run());
    for (const char* token : {"\"runtime_status\":\"ok\"", "\"water_enabled\":true",
            "\"runtime_water_z_m\":-3", "\"cached_water_z_m\":-3",
            "\"runtime_vista_water_z_m\":-39", "\"ripple_speed\":0.5"})
        assert(json().find(token) != std::string::npos);
    set(blob + 44, 0u);
    set(blob + 76, -10000.f);
    assert(run() && json().find("\"water_enabled\":false") != std::string::npos &&
           json().find("\"runtime_water_z_m\":-10000") != std::string::npos);
    set(blob + 68, 1u);
    assert(run() && json().find("property_mismatch") != std::string::npos &&
           json().find("\"water_enabled\":null") != std::string::npos);
    setup_runtime();
    set(blob + 116, '!');
    assert(run() && json().find("property_mismatch") != std::string::npos);
    setup_runtime();
    set(next + 8, 2u);
    assert(run() && json().find("water_component_unavailable") != std::string::npos);
    setup_runtime();
    set(world + 0x230c78, Address{});
    assert(run() && json().find("world_mismatch") != std::string::npos);
    setup_runtime();
    setup_surface();
    assert(run() && json().find("\"surface_status\":\"ok\"") != std::string::npos);
    {
        std::ifstream input(dir / L"water_height.u16", std::ios::binary);
        std::ostringstream data;
        data << input.rdbuf();
        assert(data.str().size() == 2097152);
        assert(!std::memcmp(data.str().data(), memory.data() + (pixels - base), 2097152));
    }
    const auto no_height = [&](const char* reason) {
        assert(run() && json().find(reason) != std::string::npos &&
               json().find("\"surface_height_file\":null") != std::string::npos);
        setup_surface();
    };
    set(ctx + 0x40, world + 8);
    no_height("pass_world_mismatch");
    set(ctx + 8, level);
    no_height("pass_settings_mismatch");
    set(ctx + 0x18, level + 8);
    no_height("pass_level_mismatch");
    set(ctx + 0x58, block + 8);
    no_height("pass_block_mismatch");
    set(block + 0x19b000, 257u);
    no_height("task_count_invalid");
    set(block + 0x19b004, 3u);
    no_height("task_cursor_invalid");
    set(block + 0x19b004, 1u);
    no_height("finalizer_not_reached");
    set(block, 11u);
    set(block + 0x1988, result + 0x100);
    no_height("multiple_finalizers");
    set(result + 0x100, '!');
    no_height("finalizer_unavailable");
    set(result + 16, 1u);
    no_height("height_format_mismatch");
    set(result + 8, 4096u);
    no_height("height_size_mismatch");
    set(tickets + 4, 1u);
    no_height("finalizer_pending");
    failAddress = pixels + 1024*1024;
    assert(run() && json().find("height_read_failed") != std::string::npos &&
           json().find("\"surface_height_file\":null") != std::string::npos);
    failAddress = 0;
    setup_stamps();
    const auto tick = [&](uint32_t newPhase, uint64_t now) {
        phase = newPhase;
        observe(&api, mod, phase, now);
    };
    const auto prepare = [&] {
        tick(HF_STATE_SHIP, 0);
        setup_surface();
        setup_stamps();
        tick(HF_STATE_PREPARE_MISSION, 1);
        assert(observer.pixels.size() == kSamples);
        tick(HF_STATE_MISSION, 2);
        set(level + 0x2c8, Address{});
    };
    reads = largeReads = 0;
    tick(HF_STATE_SHIP, 0);
    assert(!reads);
    set(block + 0x19b004, 1u);
    tick(HF_STATE_PREPARE_MISSION, 10);
    assert(observer.scans == 1 && !largeReads && observer.hint == 1);
    const auto initialReads = reads;
    for (unsigned i = 11; i < 110; ++i) tick(HF_STATE_PREPARE_MISSION, i);
    assert(reads == initialReads);
    tick(HF_STATE_PREPARE_MISSION, 110);
    assert(observer.scans == 1 && reads - initialReads < 16);
    set(block + 0x19b004, 2u);
    tick(HF_STATE_PREPARE_MISSION, 210);
    assert(largeReads == 2 && observer.pixels.size() == kSamples);
    const auto savedReads = reads;
    tick(HF_STATE_MISSION, 310);
    for (unsigned i = 1; i < 500; ++i) tick(HF_STATE_MISSION, 310 + 100*i);
    assert(reads == savedReads);
    set(pixels, uint16_t{1234});
    set(level + 0x2c8, Address{});
    assert(run() && json().find("same_mission_completed_pass") != std::string::npos &&
           json().find("generation_block_empty") != std::string::npos);
    const auto first_sample = [&] {
        uint16_t value{};
        std::ifstream input(dir / L"water_height.u16", std::ios::binary);
        input.read(reinterpret_cast<char*>(&value), sizeof(value));
        assert(input);
        return value;
    };
    assert(first_sample() == 32571);
    set(level + 0x2c8, block);
    assert(run() && first_sample() == 1234 && json().find("current_pass") != std::string::npos);
    // The previously prefetched 32571 must not reappear after a newer F9.
    set(level + 0x2c8, Address{});
    assert(run() && first_sample() == 1234 && json().find("same_mission_completed_pass") != std::string::npos &&
           json().find("saved_at_capture") != std::string::npos);
    // A validated current pass still exports when stamps are missing, but
    // neither the new texture nor the previous one is eligible for reuse.
    set(level + 0x2c8, block);
    set(stamp + 0x18, Address{});
    set(pixels, uint16_t{4321});
    assert(run() && first_sample() == 4321 && json().find("current_pass") != std::string::npos &&
           json().find("scene_identity_unavailable") != std::string::npos && observer.pixels.empty());
    setup_stamps();
    set(level + 0x2c8, Address{});
    no_height("generation_block_empty");
    assert(run() && observer.pixels.size() == kSamples);
    set(ctx + 0x40, world + 8);
    no_height("pass_world_mismatch");
    set(tickets + 4, 1u);
    no_height("finalizer_pending");
    prepare();
    set(stamp + 0x358, uint64_t{7});
    no_height("cached_scene_mismatch");
    prepare();
    set(stamp + 0x20 + 48, 5.f);
    no_height("cached_scene_mismatch");
    prepare();
    set(level + 0x2de0, first + 0x93c + 0x11c);
    no_height("cached_scene_mismatch");
    set(level + 0x2de0, first + 0x93c);
    prepare();
    tick(HF_STATE_PREPARE_SHIP, 10);
    tick(HF_STATE_MISSION, 20);
    assert(observer.pixels.empty());
    no_height("generation_block_empty");
    tick(HF_STATE_SHIP, 30);
    set(stamp + 0x18, Address{});
    largeReads = 0;
    for (unsigned i = 0; i < 100; ++i) tick(HF_STATE_MISSION, 100*i);
    assert(!largeReads && observer.scans == 4 && observer.pixels.empty());
    setup_stamps();
    tick(HF_STATE_PREPARE_MISSION, 11000);
    tick(HF_STATE_MISSION, 12000);
    set(block + 0x19b000, uint64_t{});
    assert(run() && json().find("task_table_empty") != std::string::npos &&
           json().find("same_mission_completed_pass") != std::string::npos);
    tick(HF_STATE_SHIP, 13000);
    setup_surface();
    assert(run());
    std::cout << "Water settings fixture passed.\n";
}
