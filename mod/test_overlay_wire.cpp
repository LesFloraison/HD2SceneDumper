// Reconstruct the native descriptor from explicit field values, then compare
// against the engine's separate serialized output. No game or logs required.
#include "overlay_sources.h"
#include "overlay_progress.h"
#include "overlay_data.h"
#include <cassert>
#include <iostream>

namespace {
constexpr uintptr_t module = 0x100000;
constexpr uint32_t mission = 0xb891bc91;
constexpr char recorded[] =
    "f3fb6261394ad85f60d70307b60f3d4f0a0b2bbb282ac9bfda01b891bc91010664714d87357eacdd"
    "6cac3f28c46443b2f1969b14a80219460302010600000800000001a087d5a7";

struct Record {
    uint8_t bytes[0xe8]{};
    void put(unsigned offset, uint32_t value) { std::memcpy(bytes + offset, &value, 4); }
    Record() {
        put(0, 0x6261394a);
        put(4, 0xd85f60d7);
        bytes[8] = 3; bytes[9] = 7; bytes[0xa] = 0xb6;
        put(0xc, 0x0f3d4f0a);
        put(0x10, 0x2ac9bfda); put(0x14, 0x0b2bbb28);
        bytes[0x18] = 1; bytes[0x1a] = 6; bytes[0x1c] = 1;
        bytes[0x1d] = 6;
        put(0x20, 0x64714d87); put(0x24, 0x357eacdd);
        put(0x28, 0x6cac3f28); put(0x2c, 0xc46443b2);
        put(0x30, 0xf1969b14); put(0x34, 0xa8021946);
        bytes[0xa0] = 3; bytes[0xa1] = 2; bytes[0xa2] = 1; bytes[0xa3] = 6;
        bytes[0xb0] = 8; bytes[0xc7] = 1; put(0xc8, 0xa087d5a7);
        for (auto padding : {0xb, 0x19, 0x1e, 0x1f, 0xb1, 0xb2, 0xb3}) bytes[padding] = 0xff;
    }
};
} // namespace

int main() {
    using hd2_panel::decode;
    using hd2_panel::from_level;
    HfApi api{};
    api.module_base = [](const char* name, size_t* size) {
        assert(!std::strcmp(name, "game.dll"));
        *size = 0x4744000;
        return module;
    };
    api.read = [](uintptr_t p, void* dest, size_t size) {
        if (p != module + 0x3773420 + 6 * 0x380 || size != 4) return -1;
        std::memcpy(dest, &mission, 4);
        return 0;
    };

    Record r;
    const auto native = from_level(&api, r.bytes);
    const auto engine = decode(recorded);
    assert(native.native && native.valid && engine.valid && !engine.native);
    assert(native.wire == recorded && native.mission == engine.mission);
    assert(native.objectives == engine.objectives && native.effects == engine.effects &&
           native.tags == engine.tags);
    Record full;
    full.bytes[0xa9] = 3; full.bytes[0xaa] = 7; full.bytes[0xab] = 8; full.bytes[0xac] = 9;
    full.bytes[0xad] = 2; full.bytes[0xae] = 1; full.bytes[0xaf] = 255;
    full.bytes[0xc4] = 1; full.put(0xb4, 0x05040302);
    full.bytes[0xc5] = 1; full.bytes[0xc6] = 1;
    const auto extended = from_level(&api, full.bytes);
    assert(extended.wire.find("030708090201ff080105040302010101a087d5a7") != std::string::npos);
    assert(decode(extended.wire).valid);
    full.bytes[0x1d] = 32; full.bytes[0xa0] = 8;
    full.bytes[0xc4] = 4; full.bytes[0xc7] = 8;
    full.put(0xe4, 0x12345678);
    const auto maximum = from_level(&api, full.bytes);
    assert(maximum.wire.size() == 458 && decode(maximum.wire).effects.back() == 0x12345678);

    for (auto field : {0x1d, 0xa0, 0xa9, 0xad, 0xc4, 0xc5, 0xc7}) {
        Record partial;
        partial.bytes[field] = 0xff;
        const auto s = from_level(&api, partial.bytes);
        assert(s.valid && s.native && s.wire.empty());
        assert(s.seed == engine.seed && s.planet == engine.planet && s.mission == mission);
        assert(s.objectives.size() == (field == 0x1d ? 0u : 6u));
        assert(s.tags.size() == (field == 0xa0 ? 0u : 3u));
        assert(s.effects.size() == (field == 0xc7 ? 0u : 1u));
    }
    r.put(0x10, 0); r.put(0x14, 0);
    assert(from_level(&api, r.bytes).wire.empty());
    r.bytes[0x1a] = 162;
    assert(!from_level(&api, r.bytes).valid && !from_level(nullptr, r.bytes).valid);
    std::cout << "Overlay wire tests passed\n";
}
