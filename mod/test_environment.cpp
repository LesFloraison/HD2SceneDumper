// Read-only SDK fixture. Recreate two different fog components and the
// shading category's redundant indices without game or graphics dependencies.
#include "environment.h"
#include <cassert>
#include <iostream>

namespace {
using namespace hd2_environment;
constexpr Address base = 0x1000000, game = base + 0x100, level = base + 0xc0000;
constexpr Address world = base + 0x100000, manager = base + 0xd0000;
constexpr Address labels = manager + 0x200, lists = labels + 0x100, tokens = lists + 0x100;
constexpr Address slots = tokens + 0x200, names = slots + 0x100, next = names + 0x100;
constexpr Address properties = next + 0x100, tags = properties + 0x100, tagData = tags + 0x100;
constexpr Address first = manager + 0x1000, second = manager + 0x2000;
constexpr uint32_t fog = 0x119f3392;
std::vector<uint8_t> memory(0x400000);
const char* build = "25480438";
Address failAddress{};
bool changeHeader = false;
size_t reads{};

template<class T>
void put(Address address, const T& value) {
    assert(address >= base && address - base + sizeof(value) <= memory.size());
    std::memcpy(memory.data() + address - base, &value, sizeof(value));
}
int memory_read(Address address, void* value, size_t size) {
    ++reads;
    if (address < base || address - base >= memory.size() ||
        size > memory.size() - (address - base) || address == failAddress)
        return -1;
    std::memcpy(value, memory.data() + address - base, size);
    if (address == first && changeHeader && size > 16)
        static_cast<uint8_t*>(value)[0] ^= 1;
    return 0;
}
void* main_world() { return reinterpret_cast<void*>(world); }

void setup_blob(Address blob, float value) {
    // Values at 16 + 4*8 = 48, strings/vectors from 208 onwards.
    put(blob, Header{368, 8, 148, 208});
    const uint32_t keys[]{kTemplate, kName, 0x81836beb, 0x88ba5089, 0x706f4bce,
                          0x01020304, 0x11223344, 0xabcdefff};
    put(blob + 16, keys);
    const Variant v[]{
        {3, 0, (64u << 16) | 208, 0}, {3, 0, (4u << 16) | 272, 0},
        {1, 0, 1, 0}, {2, 0, 0, 0}, {4, 0, (12u << 16) | 276, 0},
        {3, 0, (40u << 16) | 288, 0}, {3, 0, (40u << 16) | 328, 0},
        {5, 0, 0xdeadbeef, 0xfedcba98}
    };
    put(blob + 48, v);
    put(blob + 104, value);
    put(blob + 208, "core/stingray_renderer/shading_environment_components/fog");
    put(blob + 272, "Fog");
    const float rgb[]{0.25f, 0.5f, 1.25f};
    put(blob + 276, rgb);
    put(blob + 288, "content/levels/lighting/day-night_01");
    put(blob + 328, "content/../../private");
}
void setup() {
    reads = failAddress = 0;
    changeHeader = false;
    put(base, game);
    put(game + offsetof(HfGame, level), level);
    put(world + 0x230c78, manager);
    put(manager + 0x90, 6u);
    put(manager + 0x98, slots);
    put(manager + 0xa8, 2u);
    put(manager + 0xac, 4u);
    put(manager + 0xd0, names);
    put(manager + 0xd8, next);
    put(manager + 0xe8, properties);
    put(manager + 0xf8 + 8, labels);
    put(manager + 0xf8 + 0x18, 2u);
    put(manager + 0xf8 + 0x20, lists);
    put(manager + 0x148, tags);
    put(labels, 123u);
    put(labels + 4, kShading);
    put(lists, List{tokens, 1, 0});
    put(lists + 16, List{tokens, 1, 0});
    put(tokens, Token{7, fog});
    put(tokens + 8, Token{3, fog});
    put(tokens + 16, Token{3, 123});
    put(tokens + 24, Token{7, fog});
    const uint32_t collision[]{3, 1, 4, 7, 2, 0x7fffffff};
    put(slots + 36, collision);
    put(names + 4, fog);
    put(names + 12, fog);
    put(next + 8, 3u);
    put(properties + 8, second);
    put(properties + 24, first);
    put(tags + 16, List{tagData, 2, 0});
    put(tags + 48, List{tagData, 2, 0});
    put(tagData, 0x063924dbu);
    put(tagData + 4, kShading);
    setup_blob(first, 2.75f);
    setup_blob(second, -0.125f);
}
} // namespace

int main() {
    HfApi api{};
    api.size = sizeof(api);
    api.read = memory_read;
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
    const std::filesystem::path dir = L"test-environment-capture";
    std::filesystem::create_directories(dir);
    const auto run = [&] { return capture(dir, &api, mod); };
    const auto json = [&] {
        std::ifstream input(dir / L"environment.json", std::ios::binary);
        assert(input);
        std::ostringstream text;
        text << input.rdbuf();
        return text.str();
    };
    unsigned test = 0;
    const auto reject = [&](const char* status = "components_unavailable") {
        ++test;
        const bool accepted = run();
        if (accepted) std::cerr << "Unexpectedly accepted fixture " << test << '\n';
        assert(!accepted);
        auto text = json();
        assert(text.find(status) != std::string::npos && text.find("\"components\":[]") != std::string::npos);
        assert(reads < 300);
        setup();
    };

    setup();
    assert(!capture(dir, nullptr, nullptr) && json().find("sdk_unavailable") != std::string::npos);
    build = "unknown";
    reject("unsupported_build");
    build = "25480438";
    put(game + offsetof(HfGame, level), Address{});
    reject("level_unavailable");
    put(world + 0x230c78, Address{});
    reject("manager_unavailable");
    put(labels, kShading);
    reject("category_unavailable");
    put(lists + 24, 513u);
    reject("category_unavailable");
    put(manager + 0xac, 8u);
    reject("entity_table_unavailable");
    put(slots + 44, 3u);
    reject();
    put(slots + 56, 0xfffffffeu);
    reject();
    put(next + 8, 2u);
    reject();
    put(tagData + 4, 42u);
    reject();
    put(tagData, 42u);
    reject();
    put(tags + 56, 17u);
    reject();
    put(properties + 24, UINTPTR_MAX);
    reject();
    put(first, 16385u);
    reject();
    put(first + 4, 257u);
    reject();
    put(first + 8, 161u);
    reject();
    put(first + 12, 175u);
    reject();
    put(first + 24, kTemplate);
    reject();
    put(first + 208, '!');
    reject();
    put(first + 272, '!');
    reject();
    put(first + 56, (4u << 16) | 208);
    reject();
    put(first + 88, 2u);
    reject();
    put(first + 104, NAN);
    reject();
    put(first + 276, INFINITY);
    reject();
    put(first + 120, (12u << 16) | 360);
    reject();
    put(first + 120, (12u << 16) | 16);
    reject();
    changeHeader = true;
    reject();
    failAddress = first;
    reject();
    Reader r{&api, 3};
    uint32_t word{};
    assert(!r.read(base, 0, word) && r.exhausted && reads == 0);
    // A type-5 resource is allowed only under the matching template and key.
    put(first + 16 + 7*4, 0xd0470baau);
    put(first + 48 + 7*16, Variant{5, 0, 0x41dffe22, 0xcb16eb11});
    assert(run() && json().find("0xcb16eb1141dffe22") == std::string::npos);
    put(tokens, Token{7, 0x4168b2df});
    put(names + 12, 0x4168b2dfu);
    put(tagData, 0x98c722c7u);
    put(first, Header{480, 8, 272, 208});
    put(first + 56, (80u << 16) | 368);
    put(first + 72, (32u << 16) | 448);
    put(first + 368, "core/stingray_renderer/shading_environment_components/volumetric_clouds_dynamic");
    put(first + 448, "Volumetric Clouds Dynamic");
    assert(run() && json().find("\"type\":5,\"value\":\"0xcb16eb1141dffe22\"") != std::string::npos);
    setup();
    put(lists + 24, 4u);
    assert(run() && json().find("\"status\":\"partial\"") != std::string::npos &&
           json().find("\"rejected_components\":1") != std::string::npos);
    put(lists + 24, 3u);
    put(properties + 8, Address{});
    assert(run() && json().find("\"component_count\":1") != std::string::npos);
    put(properties + 8, second);
    assert(run());
    const auto text = json();
    for (const char* expected : {"\"status\":\"ok\"", "\"component_count\":2",
            "\"blend_weights_verified\":false", "\"final_render_verified\":false",
            "\"skipped_properties\":4", "\"excluded_components\":1", "\"entity\":3",
            "\"entity\":7", "\"component_hash\":\"0x119f3392\"", "\"value\":true",
            "\"key\":\"0x88ba5089\",\"type\":2,\"value\":2.75", "\"value\":-0.125",
            "\"value\":[0.25,0.5,1.25]", "content/levels/lighting/day-night_01"})
        assert(text.find(expected) != std::string::npos);
    for (const char* unexpected : {"private", "deadbeef", "0xabcdefff", "0x11223344"})
        assert(text.find(unexpected) == std::string::npos);
    std::cout << "Environment capture fixture passed.\n";
}
