#pragma once
#include <cstdint>
#include <vector>
#include "hellforge_mod.h"

namespace hd2_world {
struct ArrayHeader {
    uint32_t count, capacity;
    uintptr_t data;
};
static_assert(sizeof(ArrayHeader) == 16);

template<typename T>
inline bool read_array(const HfApi* api, uintptr_t src, uint32_t limit, std::vector<T>& result) {
    ArrayHeader h{};
    if (!src || api->read(src, &h, sizeof(h)) || h.count > h.capacity || h.count > limit) return false;
    result.resize(h.count);
    return !h.count || (h.data && !api->read(h.data, result.data(), h.count * sizeof(T)));
}

inline bool read_levels(const HfApi* api, uintptr_t world, std::vector<uintptr_t>& levels) {
    return world && read_array(api, world + 0x230588, 131072, levels);
}
} // namespace hd2_world
