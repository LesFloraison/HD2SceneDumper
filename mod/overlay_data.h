#pragma once

// Wire order follows generation_seed.py. Do not feed UI input back to the game.
#include <array>
#include <charconv>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace hd2_panel {
using std::string;
using std::wstring;
using std::string_view;

inline wstring wide(string_view s) {
    if (s.empty() || s.size() > 1024) return {};
    const int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()), nullptr, 0);
    wstring w(n, 0);
    if (n) MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()), w.data(), n);
    return w;
}
inline wstring hex(uint64_t n, unsigned digits = 8) {
    wchar_t text[24]{};
    swprintf_s(text, L"%0*llX", int(digits), static_cast<unsigned long long>(n));
    return text;
}
inline bool unhex(string_view s, uint64_t& v) {
    if (s.empty() || s.size() > 16) return false;
    auto res = std::from_chars(s.data(), s.data() + s.size(), v, 16);
    return res.ec == std::errc{} && res.ptr == s.data() + s.size();
}

struct Labels {
    struct Entry { wstring name, extra; };
    std::unordered_map<uint64_t, Entry> planets, missions, objectives, packages;
    void load(const std::filesystem::path& path) {
        std::ifstream f(path, std::ios::binary);
        string s;
        for (int n = 0; n < 4096 && std::getline(f, s); ++n) {
            if (s.size() < 12 || s.size() > 768 || s[1] != '\t') continue;
            if (s.back() == '\r') s.pop_back();
            auto i = s.find('\t', 2);
            if (i != (s[0] == 'K' ? 18u : 10u)) continue;
            auto j = s.find('\t', i + 1);
            uint64_t k{};
            if (j == string::npos || !unhex(string_view(s).substr(2, i-2), k)) continue;
            auto table = s[0]=='P' ? &planets : s[0]=='M' ? &missions :
                         s[0]=='O' ? &objectives : s[0]=='K' ? &packages : nullptr;
            if (table) table->emplace(k, Entry{wide(s.substr(i+1, j-i-1)), wide(s.substr(j+1))});
        }
    }
    static wstring name(const std::unordered_map<uint64_t, Entry>& table, uint32_t id) {
        auto it = table.find(id);
        return it != table.end() && !it->second.name.empty() ? it->second.name : L"0x" + hex(id);
    }
};

struct Seed {
    uint32_t seed{}, planet{}, mission{}, race{}, difficulty{}, roll{}, kind{}, branch{}, subfaction{};
    std::vector<uint32_t> objectives, effects, tags;
    string wire; // Only populated when we actually have all serialized fields.
    bool valid{}, native{};
};

inline Seed decode(string_view text) {
    if (text.size() < 80 || text.size() >= 512 || text.size() % 2) return {};
    Seed s;
    size_t at = 0;
    bool ok = true;
    auto number = [&](size_t bytes) {
        uint64_t x{};
        if (!ok || at + bytes * 2 > text.size() || !unhex(text.substr(at, bytes * 2), x)) ok = false;
        else at += bytes * 2;
        return uint32_t(x);
    };
    auto array = [&](unsigned max, unsigned bytes, std::vector<uint32_t>* dst = nullptr) {
        auto n = number(1);
        if (n > max) { ok = false; return; }
        for (unsigned i = 0; ok && i < n; ++i) {
            auto value = number(bytes);
            if (dst) dst->push_back(value);
        }
    };
    if (number(2) != 0xf3fb) return {};
    s.seed = number(4); number(4);
    s.race = number(1); s.difficulty = number(1); s.roll = number(1);
    s.planet = number(4); number(8); number(1);
    s.mission = number(4); s.kind = number(1);
    array(32,4,&s.objectives); array(8,1,&s.tags); array(3,1); array(2,1);
    s.subfaction = number(1); array(4,4);
    s.branch = number(1); number(1); array(8,4,&s.effects);
    if (!ok || at != text.size() || s.branch > 1 || !s.difficulty || s.difficulty > 11) return {};
    s.wire.assign(text);
    for (char& c : s.wire) if (c >= 'A' && c <= 'F') c += 'a'-'A';
    s.valid = true;
    return s;
}

// A generator holds an aligned 0xe8-byte record, not a serialized F3FB.
// Its mission field is a uint16 row, not a hash. Resolve only on the pinned build.
inline Seed from_level(const HfApi* api, const uint8_t (&bytes)[0xe8]) {
    if (!api || !api->module_base || !api->read || !bytes[9] || bytes[9] > 11) return {};
    const unsigned row = bytes[0x1a] + 256u * bytes[0x1b];
    if (row >= 162) return {};
    size_t size = 0;
    const auto base = api->module_base("game.dll", &size);
    Seed s;
    if (!base || size != 0x4744000 ||
        api->read(base + 0x3773420 + row * 0x380, &s.mission, 4) || !s.mission) return {};
    auto u32 = [&](unsigned offset) {
        uint32_t value{};
        std::memcpy(&value, bytes + offset, 4);
        return value;
    };
    s.seed = u32(0); s.planet = u32(0x0c); s.race = bytes[8]; s.difficulty = bytes[9];
    s.roll = bytes[0x0a]; s.kind = bytes[0x1c]; s.branch = bytes[0xc5]; s.subfaction = bytes[0xb0];
    // Keep independently readable fields when an optional list is incomplete.
    if (bytes[0x1d] <= 32)
        for (unsigned i = 0; i < bytes[0x1d]; ++i) s.objectives.push_back(u32(0x20 + 4*i));
    if (bytes[0xc7] <= 8)
        for (unsigned i = 0; i < bytes[0xc7]; ++i) s.effects.push_back(u32(0xc8 + 4*i));
    if (bytes[0xa0] <= 8) s.tags.assign(bytes + 0xa1, bytes + 0xa1 + bytes[0xa0]);
    s.native = s.valid = true;
    // Compare bytes only for a complete record. The generation profile is
    // a nonzero u64 hash. A zeroed profile can occur before initialization.
    if ((!u32(0x10) && !u32(0x14)) || s.branch > 1 || bytes[0x1d] > 32 ||
        bytes[0xa0] > 8 || bytes[0xa9] > 3 || bytes[0xad] > 2 ||
        bytes[0xc4] > 4 || bytes[0xc7] > 8) return s;

    // F3FB prints each number most significant digit first, skipping native
    // alignment padding. The count byte at C4 follows its array in memory.
    s.wire.reserve(458);
    s.wire = "f3fb";
    auto number = [&](uint32_t value, unsigned width = 1) {
        for (unsigned bits = width * 8; bits; bits -= 4)
            s.wire += "0123456789abcdef"[(value >> (bits - 4)) & 15];
    };
    auto list = [&](unsigned count, unsigned first, unsigned width) {
        number(count);
        for (unsigned i = 0; i < count; ++i, first += width)
            number(width == 4 ? u32(first) : bytes[first], width);
    };
    number(s.seed, 4); number(u32(4), 4);
    number(s.race); number(s.difficulty); number(s.roll);
    number(s.planet, 4); number(u32(0x14), 4); number(u32(0x10), 4);
    number(bytes[0x18]); number(s.mission, 4); number(s.kind);
    list(bytes[0x1d], 0x20, 4); list(bytes[0xa0], 0xa1, 1);
    list(bytes[0xa9], 0xaa, 1); list(bytes[0xad], 0xae, 1);
    number(s.subfaction); list(bytes[0xc4], 0xb4, 4);
    number(s.branch); number(bytes[0xc6]); list(bytes[0xc7], 0xc8, 4);
    return s;
}
} // namespace hd2_panel
