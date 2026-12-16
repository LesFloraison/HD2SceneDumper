#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include "overlay_packages.h"
#include <cassert>
#include <iostream>
#include <unordered_set>

namespace {
using namespace hd2_panel;
constexpr uint64_t launch = 0x7abbdd092bcd1bd9ULL, briefing = 0x7bf0dc623c3d5d07ULL;
std::unordered_set<uint64_t> resident;
unsigned calls{}, resolutions{};
bool available{};
uint32_t lookup(uint64_t id) {
    assert(id != 3); // Unrelated package.
    ++calls;
    return resident.count(id) ? 1u : 0u;
}
uintptr_t resolve(HfMod*, const char* name) {
    assert(std::strcmp(name, "PackageHasLoaded") == 0);
    ++resolutions;
    return available ? reinterpret_cast<uintptr_t>(&lookup) : 0;
}
}

int main() {
    HfApi api{};
    const HfApi* ptr = &api;
    auto mod = reinterpret_cast<HfMod*>(&ptr);
    Labels labels;
    labels.packages[1].name = labels.packages[2].name = L"选星资源";
    labels.packages[3].name = L"无关资源";
    PackageWatch watch;
    auto poll = [&](uint64_t now, uint32_t menu = 15, uint32_t state = HF_STATE_SHIP) {
        return watch.poll(&api, mod, state, menu, now, labels);
    };
    assert(!poll(0).valid);
    api.size = sizeof(api);
    assert(!poll(0).valid);
    api.function = resolve;
    assert(!poll(0, 15, HF_STATE_TITLE).valid && !resolutions);
    assert(!poll(0).valid && resolutions == 1 && !calls);
    available = true;
    assert(!poll(50).valid && resolutions == 1);
    resident = {1, briefing};
    auto r = poll(120);
    assert(r.valid && r.briefing && !r.launch && !r.planet && calls == 4);
    resident.insert(2);
    assert(!poll(175).planet && calls == 4);
    assert(poll(240).planet == 2 && calls == 8);
    assert(!poll(241).planet && calls == 8);
    assert(!poll(360).planet && resolutions == 2);
    resident.clear();
    assert(!poll(480).planet);
    resident = {1, 2};
    assert(!poll(600).planet); // Two simultaneous loads have no unique winner.
    resident.erase(1);
    assert(!poll(720).planet);
    resident.insert(1);
    assert(poll(840).planet == 1);

    const auto before = calls;
    resident = {launch, briefing};
    r = poll(960, 14);
    assert(r.valid && r.launch && r.briefing && !r.planet && calls == before + 2);
    resident = {1, launch};
    r = poll(1080);
    assert(r.valid && r.launch && !r.briefing && !r.planet);
    assert(poll(1200, 0, HF_STATE_PREPARE_MISSION).launch);
    resident.clear();
    assert(!poll(1320, 0, HF_STATE_MISSION).launch);
    assert(!poll(1321, 0, HF_STATE_PREPARE_SHIP).valid);
    resident = {1};
    assert(!poll(1322).planet);

    // Only observing a single original package, an overlap, then the
    // destination alone constitutes a completed resource transition.
    watch = PackageWatch{};
    constexpr uint64_t a = 0xa35094f4c8bf7b5cULL, b = 0x0f2d44a2d286543fULL;
    constexpr uint64_t c = 0x1f698fb23759b194ULL;
    for (auto id : {a, b, c}) labels.packages[id].name = L"行动资源";
    auto unknown = [](const PackageWatch::Result& sample) {
        assert(sample.valid && !sample.travel_from && !sample.travel_to && !sample.travel_ready);
    };
    resident = {a};
    unknown(poll(0));
    resident = {a, b, 1};
    r = poll(120);
    assert(r.planet == 1 && r.travel_from == a && r.travel_to == b && !r.travel_ready);
    r = poll(240, 0); // Closing the table does not discard an observed overlap.
    assert(!r.planet && r.travel_from == a && r.travel_to == b && !r.travel_ready);
    resident = {b};
    assert(!poll(241, 0).travel_ready);
    r = poll(360, 0);
    assert(r.travel_ready && r.travel_from == a && r.travel_to == b);
    assert(poll(480, 14).travel_ready);
    unknown(poll(481)); // New table, even within the sampling interval.
    unknown(poll(600));
    resident = {a, b};
    r = poll(720);
    assert(r.travel_from == b && r.travel_to == a && !r.travel_ready);
    unknown(poll(721, 0, HF_STATE_PREPARE_MISSION));
    unknown(poll(840, 0, HF_STATE_MISSION));

    unknown(poll(960)); // Both already resident on entry.
    resident = {b};
    unknown(poll(1080));
    unknown(poll(1200, 0));
    unknown(poll(1320));
    resident = {a, b, c};
    unknown(poll(1440)); // Two simultaneous incoming packages.
    resident = {a, b};
    unknown(poll(1560));
    resident = {b};
    unknown(poll(1680, 0));
    unknown(poll(1800));
    resident = {a};
    unknown(poll(1920)); // No overlap.
    unknown(poll(2040, 0));
    unknown(poll(2160));
    resident.insert(c);
    assert(poll(2280).travel_to == c);
    resident.erase(c); // Cancelled.
    unknown(poll(2400, 0));
    resident.clear();
    unknown(poll(2520));
    resident = {a, b};
    unknown(poll(2640)); // No original package.
    std::cout << "overlay package sampling passed\n";
}
