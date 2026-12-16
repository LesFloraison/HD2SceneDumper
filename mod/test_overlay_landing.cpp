// Read-only SDK fixture, with no live process or game files.
#include "overlay_landing.h"
#include <cassert>
#include <iostream>
#include <limits>

namespace {
constexpr uintptr_t base = 0x10000000, cell = base + 0x347cee8, owner = 0x20000000;
constexpr uintptr_t slot = owner + 0x17a298, table = owner + 0xf9a10, total = owner + 0xffc08;
uint8_t memory[0x17a2bc]{};
uint32_t calls{}, table_reads{};
uintptr_t fail{}, change{};
const char* build = "25480438";

template<class T>
void put(uintptr_t addr, T value) {
    assert(addr >= owner && addr + sizeof value <= owner + sizeof memory);
    std::memcpy(memory + addr - owner, &value, sizeof value);
}

int read_fixture(uintptr_t addr, void* dst, size_t n) {
    assert(++calls <= 17);
    if (addr == fail) return -1;
    if (addr == cell) {
        const uintptr_t value = addr == change && calls > 1 ? owner + 8 : owner;
        assert(n == sizeof value);
        std::memcpy(dst, &value, n);
        return 0;
    }
    assert(addr >= owner && addr + n <= owner + sizeof memory);
    if (addr >= table && addr < total) {
        ++table_reads;
        assert(n <= 32 * 0x4c && addr + n <= total);
        if (change == slot) put(slot + 0x18, uint8_t{0});
        if (change == total) put(total, 1u);
    }
    std::memcpy(dst, memory + addr - owner, n);
    return 0;
}
} // namespace

int main() {
    HfApi api{};
    api.version = 20;
    api.size = sizeof api;
    api.build_id = [] { return build; };
    api.module_base = [](const char* name, size_t* size) {
        assert(!std::strcmp(name, "game.dll"));
        *size = 0x4744000;
        return base;
    };
    api.read = read_fixture;
    const HfApi* sdk = &api;
    auto* mod = reinterpret_cast<HfMod*>(&sdk);
    const auto poll = [&] {
        calls = table_reads = 0;
        return hd2_panel::landing(&api, mod);
    };
    put(slot, 7);
    put(slot + 0xc, 9);
    put(slot + 0x10, 4u);
    put(slot + 0x1c, -120.5f);
    put(slot + 0x20, 42.25f);
    put(total, 330u);
    const auto row = table + 329 * 0x4c;
    put(row + 0x2c, 9);
    put(row + 0x3c, 4u);
    assert(!poll().valid && calls == 2); // old coordinates without an active selection
    put(slot + 0x18, uint8_t{1});
    const auto hit = poll();
    assert(hit.valid && hit.x == -120.5f && hit.y == 42.25f && table_reads == 11);
    put(slot + 0x1c, 0.f);
    put(slot + 0x20, 0.f);
    assert(poll().valid); // the origin is a possible choice
    put(slot + 0x1c, 1025.f);
    assert(!poll().valid && !table_reads);
    put(slot + 0x1c, std::numeric_limits<float>::quiet_NaN());
    assert(!poll().valid && !table_reads);
    put(slot + 0x1c, 0.f);
    put(slot + 0xc, -1);
    assert(!poll().valid && !table_reads);
    put(slot + 0xc, 9);
    put(row + 0x3c, 5u);
    assert(!poll().valid); // stale key
    put(row + 0x3c, 4u);
    put(total, 331u);
    assert(!poll().valid && !table_reads);
    put(total, 330u);
    fail = table;
    assert(!poll().valid);
    fail = 0;
    for (auto addr : {slot, cell, total}) {
        change = addr;
        assert(!poll().valid);
        put(slot + 0x18, uint8_t{1});
        put(total, 330u);
    }
    change = 0;
    build = "different";
    assert(!poll().valid && !calls);
    assert(!hd2_panel::landing(nullptr, mod).valid && !hd2_panel::landing(&api, nullptr).valid);
    std::cout << "Overlay landing tests passed\n";
}
