#pragma once
#include <windows.h>
#include <hellforge_mod.h>
#include "overlay_data.h"

namespace hd2_panel {

// Game thread only. PackageHasLoaded observes the engine's own references.
// Never request a package here: doing so would change the signal we measure.
class PackageWatch {
public:
    struct Result {
        uint64_t planet{}; // A single rising edge, not a planet identifier.
        bool valid{}, launch{}, briefing{};
        uint64_t travel_from{}, travel_to{}; // Action package IDs. Many planets share one.
        bool travel_ready{};
    };

private:
    static constexpr uint64_t launch_id = 0x7abbdd092bcd1bd9ULL;
    static constexpr uint64_t briefing_id = 0x7bf0dc623c3d5d07ULL;
    struct Slot { uint64_t id{}; bool loaded{}; };
    std::array<Slot, 64> slots{}; // 26 selection packages in the current labels.
    size_t count{};
    std::array<uint64_t, 64> actions{}; // 25 action packages.
    size_t action_count{};
    uint64_t origin{};
    bool baseline{};
    HfFn_PackageHasLoaded loaded{};
    uint64_t next{};
    Result result{};

    void reset_travel() {
        origin = result.travel_from = result.travel_to = 0;
        result.travel_ready = false;
    }

    void begin(const Labels& labels) {
        count = action_count = 0;
        unsigned residents = 0;
        for (const auto& [id, entry] : labels.packages) {
            if (!id) continue;
            // An unexpectedly large label file must not turn into unbounded
            // engine calls or an arbitrary subset of possible matches.
            if (entry.name == L"选星资源" && count < slots.size()) {
                slots[count++] = {id, loaded(id) == 1};
            } else if (entry.name == L"行动资源" && action_count < actions.size()) {
                actions[action_count++] = id;
                if (loaded(id) == 1) { origin = id; ++residents; }
            } else if (entry.name == L"行动资源" || entry.name == L"选星资源") {
                count = residents = 0;
                break;
            }
        }
        if (residents != 1) origin = 0;
        baseline = true;
    }

    // Only A -> A+B -> B is unambiguous. Once the table closes, follow
    // the observed pair until the old package is released. Never infer a
    // particular cutscene, its timing or a planet from this evidence alone.
    void travel() {
        bool old = false;
        uint64_t other = 0;
        for (size_t i = 0; i < action_count; ++i) {
            const auto id = actions[i];
            if (loaded(id) != 1) continue;
            if (id == origin) old = true;
            else if (!other) other = id;
            else { reset_travel(); return; }
        }
        if (result.travel_to) {
            if (other != result.travel_to) reset_travel();
            else if (!old) result.travel_ready = true;
        } else if (!old) {
            reset_travel();
        } else if (other) {
            result.travel_from = origin;
            result.travel_to = other;
        }
    }

public:
    Result poll(const HfApi* api, HfMod* mod, uint32_t state, uint32_t menu,
                uint64_t now, const Labels& labels) {
        if ((state != HF_STATE_SHIP && state != HF_STATE_PREPARE_MISSION && state != HF_STATE_MISSION) ||
            !api || !mod || api->size < offsetof(HfApi, hook_function) + sizeof(void*) || !api->function) {
            *this = PackageWatch{};
            return {};
        }
        const bool table = state == HF_STATE_SHIP && menu == 15;
        if (state != HF_STATE_SHIP || (table && !baseline)) reset_travel();
        if (state != HF_STATE_SHIP || (!table && menu != UINT32_MAX)) baseline = false;
        result.planet = 0;
        if (now < next) return result;
        next = now + 120;
        if (!loaded) loaded = hf_fn_PackageHasLoaded(mod);
        if (!loaded) return {};

        result.valid = true;
        result.launch = loaded(launch_id) == 1;
        result.briefing = loaded(briefing_id) == 1;
        if (origin && !result.travel_ready && (table || result.travel_to)) travel();
        if (!table) return result;
        if (!baseline) {
            begin(labels); // Ignore packages already resident on entry.
            return result;
        }
        unsigned rises = 0;
        for (size_t i = 0; i < count; ++i) {
            auto& slot = slots[i];
            const bool current = loaded(slot.id) == 1;
            if (!slot.loaded && current) {
                ++rises;
                result.planet = slot.id;
            }
            slot.loaded = current;
        }
        if (rises > 1) result.planet = 0; // Sampling cannot order simultaneous changes.
        return result;
    }
};

} // namespace hd2_panel
