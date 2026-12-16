// No game or log files required. Exercise both orders of SDK and console events.
#include "overlay_timeline.h"
#include <cassert>
#include <iostream>

namespace {
using namespace hd2_panel;
constexpr auto ship = HF_STATE_SHIP, prepare = HF_STATE_PREPARE_MISSION, mission = HF_STATE_MISSION;
constexpr auto preview_line = "[LevelGeneration] Setting up minimap generation using the ";
constexpr auto formal_line = "[LevelGeneration] Setting up level generation with seed ";
constexpr auto enter_prepare = "[Game] on game state change, Exit: Ship, Enter: PrepareMission";
constexpr auto enter_mission = "[Game] on game state change, Exit: PrepareMission, Enter: Mission";
constexpr auto bridge = "[Cutscene] play_scene: ship_bridge_hellpod_launch";
constexpr auto play = "[Cutscene] play_scene: ship_hellpod_launch";
constexpr auto finish_movie = "[Cutscene] end_scene: ship_hellpod_launch";
constexpr auto pkg = "[PackageLoader] Loaded package #ID[0000000000000001]";
constexpr auto choice = "rpc_sync_stratagem_changes stratagem count: 3";
const string a = "f3fb6261394ad85f60d70307b60f3d4f0a0b2bbb282ac9bfda01b891bc91010664714d87357eacdd"
                 "6cac3f28c46443b2f1969b14a80219460302010600000800000001a087d5a7";
const string b = "f3fb5d2ffd1bd85f60d70307ab0f3d4f0a0b2bbb282ac9bfda013742151c01067997522c84083571"
                 "f1969b146cac3f289de117abfdab51c30301020600000800010001a087d5a7";

hd2_progress::Snapshot snapshot(const string& wire, bool preview = true) {
    auto seed = decode(wire);
    assert(seed.valid);
    hd2_progress::Snapshot p{};
    p.valid = p.has_descriptor = true;
    p.preview = preview;
    p.initial_seed = p.seed = seed.seed;
    p.descriptor[9] = uint8_t(seed.difficulty);
    p.descriptor[0x1a] = wire == a ? 0 : 1;
    std::memcpy(p.descriptor, &seed.seed, 4);
    std::memcpy(p.descriptor + 0xc, &seed.planet, 4);
    return p;
}

void previews(const HfApi& api) {
    Timeline t;
    Labels labels;
    labels.packages[1].name = L"选星资源";
    t.sdk(ship, 15, false);
    t.progress(snapshot(a), &api);
    t.progress(snapshot(b), &api);
    assert(t.live.previews == 2 && t.live.input.native);
    const auto before = t.size();
    t.log(pkg, labels);
    t.log(preview_line + a, labels);
    assert(t.live.stage == Stage::preview && t.live.input.seed == decode(b).seed);
    t.log(preview_line + b, labels);
    assert(t.live.input.wire == b && t.live.previews == 2 && t.size() == before);
    t.progress(snapshot(a), &api);
    hd2_sources::Create c;
    c.serial = 10;
    t.backend(c, {});
    t.log(preview_line + a, labels);
    assert(t.live.stage == Stage::selected && t.live.previews == 3 && t.live.input.wire == a);
    t.sdk(prepare, 0, false);
    assert(!t.live.input.valid && !t.live.pass.valid && !t.live.compared);
    t.formal(decode(a), true);
    assert(t.live.from_user && t.live.compared && t.live.same);
    t.progress(snapshot(b, false), &api);
    assert(t.live.input.native && t.live.input.seed == decode(b).seed);
    assert(!t.live.same && !t.live.compared && !t.live.from_user);
    t.log(formal_line + a, labels);
    assert(t.live.input.native && t.live.input.seed == t.live.pass.initial_seed);
    t.log(formal_line + b, labels);
    assert(t.live.compared && !t.live.same && t.live.input.wire == b);
    t.progress({}, &api);
    t.formal(decode(a));
    assert(!t.live.pass.valid && t.live.input.wire == b);

    Timeline reverse;
    reverse.sdk(ship, 15, false);
    for (auto s : {a, b, a}) {
        reverse.log(preview_line + s, labels);
        reverse.progress(snapshot(s), &api);
        assert(reverse.live.input.wire == s);
    }
    assert(reverse.live.previews == 3);
    reverse.sdk(prepare, 0, false);
    reverse.formal(decode(a));
    auto missing = snapshot(b, false);
    missing.has_descriptor = false;
    reverse.progress(missing, nullptr);
    assert(!reverse.live.input.valid && !reverse.live.compared && reverse.live.pass.valid);
}

void timing() {
    Timeline t;
    t.live.console = true;
    t.sdk(ship, 14, false);
    t.log(finish_movie, {});
    assert(!t.live.ended);
    t.log(bridge, {});
    assert(t.live.stage == Stage::launch && !t.live.launch_seen);
    t.sdk(prepare, 0, false);
    t.log(pkg, {}); // earlier load flushed late
    assert(t.live.packages == 0);
    t.sdk(mission, 0, true);
    assert(t.live.stage == Stage::flight && t.live.spawned);
    t.log(play, {});
    t.log(enter_prepare, {});
    t.log(formal_line + a, {});
    t.log(pkg, {});
    t.log(pkg, {});
    t.log(enter_mission, {});
    t.log(pkg, {});
    t.sdk(mission, 0, true);
    assert(t.live.packages == 2 && t.live.last_package == 1 && t.live.input.wire == a);
    assert(t.live.launch_seen && !t.live.ended && t.live.stage == Stage::flight);
    t.log(finish_movie, {});
    assert(t.live.ended && t.live.stage == Stage::ground);
    t.sdk(ship, 14, false);
    t.log(finish_movie, {}); // stale previous flight
    assert(!t.live.ended && !t.live.launch_seen && !t.live.packages);
    t.log(bridge, {});
    t.log(play, {});
    t.log(enter_prepare, {});
    t.log(formal_line + b, {});
    t.log(pkg, {});
    assert(t.live.stage == Stage::launch && !t.live.input.valid);
    t.sdk(prepare, 0, false);
    assert(t.live.input.wire == b && t.live.packages == 1);
    t.log(enter_mission, {});
    t.log(finish_movie, {});
    t.sdk(mission, 0, false);
    assert(t.live.ended && t.live.stage == Stage::ground);
    Timeline standalone;
    standalone.sdk(mission, 0, true);
    assert(standalone.live.stage == Stage::ground && !standalone.live.ended);
}

void cancel() {
    Timeline t;
    t.sdk(ship, 15, false);
    t.log(preview_line + a, {});
    t.sdk(ship, 0, false);
    t.live.stamp += 1000;
    t.sdk(ship, 0, false);
    assert(t.live.stage == Stage::ship && !t.live.input.valid && !t.live.previews);
    t.sdk(ship, 15, false);
    t.log(preview_line + b, {});
    t.sdk(ship, 0, false);
    t.live.stamp += 400;
    hd2_sources::Create c;
    c.serial = 1;
    t.backend(c, {});
    t.live.stamp += 1000;
    t.sdk(ship, 0, false);
    assert(t.live.stage == Stage::selected && t.live.input.wire == b);
    t.sdk(ship, 14, false);
    t.log(choice, {});
    assert(t.live.stage == Stage::loadout && t.live.choices == 3);
    t.sdk(ship, 0, false);
    t.live.stamp += 1000;
    t.sdk(ship, 0, false);
    assert(t.live.stage == Stage::ship && !t.live.choices && !t.live.create.serial);
    t.sdk(ship, 14, false);
    t.log(choice, {});
    t.sdk(ship, 0, false);
    t.log(bridge, {});
    t.live.stamp += 1000;
    t.sdk(ship, 0, false);
    assert(t.live.stage == Stage::launch && t.live.choices == 3);
}
void histories(const HfApi& api) {
    Timeline t;
    t.sdk(ship, 15, false);
    t.log(preview_line + a, {});
    t.log(pkg, {});
    assert(t.live.preview_loads == 1 && t.live.preview_package == 1);
    t.log(preview_line + b, {});
    assert(!t.live.preview_loads && !t.live.preview_package);
    t.sdk(prepare, 0, false);
    auto step = snapshot(b,false);
    step.count = 100;
    for (unsigned i = 0; i < step.count; ++i) {
        step.op = step.cursor = i;
        t.progress(step, &api);
    }
    t.progress({}, &api);
    assert(t.size(true) == 64 && t.prior(1,true).pass.op == 99);
    assert(t.prior(1).stage == Stage::preview && t.prior(2).preview_loads == 1);
}
void manager() {
    // Verify the in-memory path with an empty console throughout, a buffer
    // without a terminator and a generator still finishing the previous card.
    Timeline t;
    t.sdk(ship,15,false);
    t.residency(0x1234,false,false);
    assert(t.live.stage==Stage::planet && t.live.package_planet);
    hd2_progress::Preview v{};
    v.state=1;
    v.length=uint32_t(a.size());
    std::memset(v.text,'d',sizeof(v.text));
    std::memcpy(v.text,a.data(),v.length);
    t.card(v);
    assert(t.live.stage==Stage::preview && t.live.card_bytes && t.live.input.wire==a);
    v.state=2; t.card(v);
    t.progress(snapshot(b),nullptr);
    assert(!t.live.pass.valid && t.live.input.wire==a);
    t.progress(snapshot(a),nullptr);
    assert(t.live.pass.valid);
    v.state=3; v.radius_m=380; t.card(v);
    assert(t.live.card_radius_m==380 && t.live.previews==1);
    t.log(preview_line+b,{});
    assert(t.live.input.wire==a);
    t.live.menu=0;
    hd2_sources::Create c;
    c.serial=1;
    t.backend(c,{});
    t.travel(17,18,false);
    assert(t.live.stage==Stage::departure && t.live.travel_inferred);
    t.travel(17,18,true);
    assert(t.live.stage==Stage::arrival && t.live.travel_inferred);
    t.sdk(ship,14,false);
    t.loadout(0);
    assert(t.live.stage==Stage::briefing);
    t.loadout(1);
    assert(t.live.stage==Stage::loadout);
    t.residency(0,true,true);
    assert(t.live.stage==Stage::launch && t.live.input.wire==a);
    t.sdk(prepare,0,false);
    assert(!t.live.card_bytes && !t.live.input.valid);
    t.formal(decode(a),true);
    assert(t.live.same);
    t.sdk(mission,0,true);
    assert(t.live.stage==Stage::flight);
    t.residency(0,false,false);
    assert(t.live.stage==Stage::ground && t.live.released && !t.live.ended);
}
} // namespace

int main() {
    HfApi api{};
    api.module_base = [](const char*, size_t* size) -> uintptr_t {
        *size = 0x4744000;
        return 0x10000;
    };
    api.read = [](uintptr_t p, void* dest, size_t count) {
        assert(count == 4);
        const uint32_t value = p == 0x10000 + 0x3773420 ? 0xb891bc91 : 0x3742151c;
        std::memcpy(dest, &value, 4);
        return 0;
    };
    previews(api);
    timing();
    cancel();
    histories(api);
    manager();
    std::cout << "Overlay timeline tests passed\n";
}
