// Standalone SDK fixture. No game or live process required.
#include "overlay_progress.h"
#include <cassert>
#include <iostream>
#include <limits>
#include <vector>

namespace {
constexpr uintptr_t base = 0x1000000, game = base + 0x100, level = base + 0xc0000;
constexpr uintptr_t program = base + 0xe0000, tail = program + 0x19b000;
constexpr uintptr_t pass = program + 0x19b0 * 5, label = base + 0x290000;
constexpr uintptr_t block = base + 0x300000;
constexpr uint32_t prepare = HF_STATE_PREPARE_MISSION;
std::vector<uint8_t> memory(0x1500000);
uintptr_t fail{}, change{};
bool skip_descriptor{}, replace_descriptor{};
uint32_t reads{}, bytes{};
const char* build = "25480438";

template<class T>
void put(uintptr_t at, const T& value) {
    assert(at >= base && at - base <= memory.size() - sizeof(value));
    std::memcpy(memory.data() + at - base, &value, sizeof(value));
}

int read_stub(uintptr_t at, void* dst, size_t n) {
    assert(n && n <= 0xe8);
    ++reads;
    bytes += static_cast<uint32_t>(n);
    if (at == fail || at < base || at - base > memory.size() - n ||
        (skip_descriptor && n == 0xe8)) return -1;
    std::memcpy(dst, memory.data() + at - base, n);
    if (replace_descriptor && n == 0xe8) std::memset(dst, 0xff, n);
    if (at == label && change) put(change, 6u);
    return 0;
}

void setup() {
    reads = bytes = 0;
    fail = change = 0;
    skip_descriptor = replace_descriptor = false;
    put(base, game);
    put(game + offsetof(HfGame, level), level);
    put(level + 8, 0x6261394au);
    put(level + 0xf0, 0x6261394au);
    put(level + 0xf9, uint8_t{7});
    put(level + 0x2a8, program);
    put(level + 0x2c8, block);
    put(level + 0x2d70, 0.375f);
    put(level + 0xf950, uint8_t{0});
    put(level + 0xf954, 0u);
    put(tail, 176u);
    put(tail + 4, 5u);
    put(tail + 0x10, level + 0x2d20);
    put(tail + 0x20, level);
    put(tail + 0x30, block);
    put(tail + 0x60, program);
    put(block + 0x11a71c0, 371u);
    put(block + 0x11a7108, 962u);
    put(pass, 7u);
    put(pass + 0x1988, label);
    put(label, "generate_routes\0unrelated adjacent strings");
}
} // namespace

int main() {
    HfApi api{};
    api.size = sizeof(api);
    api.version = 20;
    api.read = read_stub;
    api.build_id = [] { return build; };
    api.global = [](HfMod*, const char* name) {
        assert(std::strcmp(name, "Game") == 0);
        return base;
    };
    const HfApi* sdk = &api;
    auto* mod = reinterpret_cast<HfMod*>(&sdk);
    const auto poll = [&](uint32_t state = prepare) {
        reads = bytes = 0;
        const auto s = hd2_progress::sample(&api, mod, state);
        assert(reads <= 24 && bytes <= 640);
        return s;
    };

    setup();
    constexpr auto mgr = game + hd2_progress::preview_manager;
    put(mgr + 0x10, 3u);
    put(mgr + 0x228, 142u);
    put(mgr + 0x240, 0.25f);
    std::memset(memory.data() + mgr - base + 0x28, 'a', 512);
    auto ready = hd2_progress::card(&api,mod);
    assert(ready.state==3 && ready.length==142 && ready.text[141]=='a' && ready.text[142]==0);
    assert(ready.radius_m==256);
    put(mgr + 0x10, 0u);
    assert(!hd2_progress::card(&api,mod).state);
    put(mgr + 0x10, 1u);
    put(mgr + 0x228, 513u);
    assert(!hd2_progress::card(&api,mod).state);
    for (auto state : {HF_STATE_NONE, HF_STATE_SPLASH, HF_STATE_TITLE, HF_STATE_MISSION,
                       HF_STATE_PREPARE_SHIP})
        assert(!poll(state).valid && reads == 0);
    assert(!hd2_progress::sample(nullptr, mod, prepare).valid);
    assert(!hd2_progress::sample(&api, nullptr, prepare).valid);
    api.version = 19;
    assert(!poll().valid && !reads);
    api.version = 20;
    build = "other";
    assert(!poll().valid && !reads);
    build = "25480438";

    const auto live = poll();
    assert(live.valid && !live.preview && live.cursor == 5 && live.count == 176);
    assert(live.difficulty == 7 && live.op == 7 && !std::strcmp(live.name, "generate_routes"));
    assert(!live.name[16] && live.radius_m == 384.f && live.route_cells == 371 && live.locations == 962);
    assert(live.seed == 0x6261394au && live.initial_seed == live.seed && !live.restarts);
    assert(live.has_descriptor && live.descriptor[0] == 0x4a);
    skip_descriptor = true;
    const auto no_descriptor = poll();
    assert(no_descriptor.valid && !no_descriptor.has_descriptor && !no_descriptor.descriptor[0]);
    skip_descriptor = false;
    replace_descriptor = true;
    const auto stale = poll();
    assert(stale.valid && !stale.has_descriptor && !stale.descriptor[0]);
    replace_descriptor = false;
    // A ship with the previous mission's level must not inherit its data.
    assert(!poll(HF_STATE_SHIP).valid);
    put(level + 0xf950, uint8_t{1});
    assert(!poll(HF_STATE_SHIP).valid);
    put(game + hd2_progress::preview_manager + 8,level);
    put(level + 0xf0, 0x12345678u);
    put(level + 0xf954, 1u);
    put(pass, 86u);
    put(label, "capture_minimap");
    const auto preview = poll(HF_STATE_SHIP);
    assert(preview.valid && preview.preview && preview.op == 86);
    assert(preview.initial_seed == live.seed && preview.seed == 0x12345678u && preview.restarts == 1);
    assert(preview.has_descriptor && preview.descriptor[0] == 0x4a);
    assert(!std::strcmp(preview.name, "capture_minimap") && !std::strcmp(live.name, "generate_routes"));
    assert(!poll().valid);
    put(level + 0xf950, uint8_t{2});
    assert(!poll(HF_STATE_SHIP).valid);

    setup();
    // End cursor must never index the pass array. Loading, invalidated
    // contexts, oversized tables and malformed names are not samples.
    put(tail, 256u);
    put(tail + 4, 256u);
    const auto complete = poll();
    assert(complete.valid && complete.cursor == complete.count && !complete.name[0] &&
           complete.op == UINT32_MAX);
    put(tail + 4, 257u);
    assert(!poll().valid);
    put(tail, 257u);
    assert(!poll().valid);
    put(tail, 0u);
    put(tail + 4, 0u);
    assert(!poll().valid);
    for (auto address : {base, game + offsetof(HfGame, level), level + 0x2a8, tail + 0x10,
                         tail + 0x20, tail + 0x60, pass + 0x1988}) {
        setup();
        put(address, uintptr_t{0});
        assert(!poll().valid);
    }
    setup();
    put(level + 0x2a8, uintptr_t{UINTPTR_MAX - 4});
    assert(!poll().valid);
    setup();
    put(pass, 188u);
    assert(!poll().valid);
    put(pass, 7u);
    put(label, "malformed\nname");
    assert(!poll().valid);
    std::memset(memory.data() + label - base, 'x', 128);
    assert(!poll().valid);

    setup();
    for (auto address : {base, game + offsetof(HfGame, level), level + 8, level + 0xf0,
                         level + 0xf950, level + 0xf954, tail, pass, label}) {
        fail = address;
        const auto s = poll();
        assert(!s.valid && !s.seed && !s.route_cells && !s.name[0]);
    }
    for (auto address : {tail + 4, level + 0xf0, level + 0xf954, game + offsetof(HfGame, level)}) {
        setup();
        change = address;
        assert(!poll().valid);
    }

    setup();
    put(level + 0x2d70, std::numeric_limits<float>::quiet_NaN());
    put(level + 0xf9, uint8_t{255});
    put(block + 0x11a71c0, 1025u);
    put(block + 0x11a7108, 65025u);
    const auto missing = poll();
    assert(missing.valid && !missing.radius_m && !missing.difficulty &&
           !missing.route_cells && !missing.locations);
    setup();
    put(tail + 0x30, block + 8);
    const auto detached = poll();
    assert(detached.valid && !detached.route_cells && !detached.locations);
    setup();
    fail = block + 0x11a71c0;
    const auto partial = poll();
    assert(partial.valid && !partial.route_cells && partial.locations == 962);
    std::cout << "Overlay progress tests passed\n";
}
