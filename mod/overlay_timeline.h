#pragma once
#include <deque>
#include <optional>
#include "overlay_sources.h"
#include "overlay_progress.h"
#include "overlay_data.h"
#include "overlay_landing.h"

namespace hd2_panel {

enum class Stage { idle, ship, table, planet, preview, selected, departure, arrival,
                   boarding, briefing, loadout, launch, generation, flight, ground };

struct Frame {
    Stage stage = Stage::idle;
    uint32_t state = HF_STATE_NONE;
    uint32_t menu = UINT32_MAX;
    uint64_t stamp{}, last_package{}, planet_package{};
    uint64_t preview_package{};
    uint32_t preview_loads{};
    uint32_t card_state{};
    float card_radius_m{};
    bool card_bytes{}, console_file{}, package_planet{}, has_launch_pack{}, has_briefing_pack{}, released{};
    uint32_t loadout_count=UINT32_MAX;
    Landing drop{};
    uint64_t travel_from{}, travel_to{};
    bool travel_inferred{};
    uint32_t packages{}, previews{}, choices{};
    uint32_t units = UINT32_MAX, levels = UINT32_MAX, instances = UINT32_MAX;
    bool console{}, spawned{}, compared{}, same{}, from_user{};
    bool launch_seen{}, ended{}; // ship_hellpod_launch play/end, not the earlier bridge movie
    hd2_sources::Create create{};
    hd2_sources::Start start{};
    hd2_progress::Snapshot pass{};
    Seed input{};
};

// Use the actual opcode from the current conditional program. A cursor is
// neither a time percentage nor a fixed-size list shared by all missions.
inline const wchar_t* work(uint32_t op) {
    switch (op) {
    case 0: case 1: case 25: case 27: case 144: return L"读取地域规则和任务范围";
    case 3: case 7: case 18: case 37: case 117: case 121: return L"构建地形分区与路线格";
    case 6: case 21: case 22: case 23: case 24: case 130: case 139:
    case 140: case 141: case 142: case 152: case 160: return L"安排目标、地点和哨站";
    case 125: return L"检查地图可达性";
    case 2: case 8: case 9: case 14: case 15: case 134: case 135:
    case 136: case 143: case 171: return L"计算路线、路段与通行区域";
    case 4: case 13: case 44: case 45: case 46: case 60: case 61: case 62:
    case 63: case 64: case 66: case 91: case 92: case 93: case 94: case 99:
    case 146: case 147: case 148: return L"计算和合成地形高度";
    case 28: case 29: case 30: case 31: case 33: case 34: case 35:
    case 36: case 96: case 165: return L"排队或等待本地资源包";
    case 43: case 47: case 48: case 49: case 108: return L"放置模板与关卡图层";
    case 10: case 11: case 12: return L"生成水域和水面高度";
    case 65: case 76: case 186: return L"生成地表材质和分区纹理";
    case 104: case 110: case 111: case 112: case 113: return L"构建地形与建筑导航";
    case 73: case 74: case 75: case 149: case 150: case 151:
    case 187: return L"初始化植被与环境散布";
    case 79: case 80: case 81: case 82: return L"制作局内地图与可玩边界";
    case 85: case 86: case 87: case 88: case 89: case 90: case 98:
    case 157: return L"准备小地图、代理或危险区";
    case 177: return L"设置空投舱避障";
    case UINT32_MAX: return L"生成列表已到末尾";
    default: return L"执行当前地图生成步骤";
    }
}

class Timeline {
    uint64_t seen_create{}, seen_start{};
    uint32_t previous_state = HF_STATE_NONE, previous_menu = 0;
    std::deque<Frame> history, steps;
    Seed last_preview, pending_preview, pending_formal;
    std::optional<uint32_t> generator_seed, sampled_preview;
    std::optional<uint32_t> logged_candidate;
    uint32_t log_previews{}, sdk_previews{};
    uint64_t close_after{};
    bool log_generating{}, log_in_mission{};

    // A single formal run can execute over a hundred passes. Never let its
    // short-lived steps push the earlier ship and briefing out of F5 history.
    void remember_step() {
        if (!live.pass.valid) return;
        if (steps.size() >= 64) steps.pop_front();
        steps.push_back(live);
    }
    void remember() {
        if (live.stage == Stage::idle) return;
        remember_step();
        if (history.size() >= 48) history.pop_front();
        history.push_back(live);
    }
    void move_to(Stage next, bool repeat = false) {
        if (!repeat && next == live.stage) return;
        remember();
        if (next != Stage::planet && next != Stage::preview && next != Stage::loadout)
            close_after = 0;
        live.stage = next;
        if (next != Stage::generation && next != Stage::preview) live.pass = {};
    }
    void clear(Stage next) {
        remember();
        Frame blank;
        blank.stamp = live.stamp;
        blank.state = live.state;
        blank.menu = live.menu;
        blank.console = live.console;
        blank.console_file = live.console_file;
        blank.stage = next;
        live = blank;
        last_preview = pending_preview = pending_formal = {};
        generator_seed.reset();
        sampled_preview.reset();
        logged_candidate.reset();
        log_previews = sdk_previews = 0;
        close_after = 0;
        log_generating = log_in_mission = false;
    }
    void closing() {
        // The SDK menu can disappear before the operation/launch logs are
        // flushed. Allow the next backend poll to confirm a normal transition.
        if (!close_after) close_after = live.stamp + 700;
    }
    void comparison() {
        live.compared = live.stage >= Stage::generation &&
                        !live.input.wire.empty() && !last_preview.wire.empty();
        live.same = live.compared && live.input.wire == last_preview.wire;
    }
    void prepare() {
        if (live.stage >= Stage::generation) return;
        move_to(Stage::generation);
        live.input = {}; // never promote a preview to a confirmed mission
        live.card_bytes = false;
        live.card_state = 0;
        live.pass = {};
        live.from_user = live.compared = live.same = false;
        if (pending_formal.valid) formal(std::move(pending_formal));
        pending_formal = {};
    }
    void preview(Seed s, bool sampled) {
        if (live.stage < Stage::table) return;
        const bool same = last_preview.valid && last_preview.seed == s.seed &&
                          last_preview.mission == s.mission && last_preview.planet == s.planet;
        // The same A -> B -> A sequence can be observed twice, in bursts
        // separated by many frames. Count each stream independently. The
        // longer stream is a lower bound even when one source misses steps.
        if (sampled) {
            if (!sampled_preview || *sampled_preview != s.seed) ++sdk_previews;
            sampled_preview = s.seed;
        } else ++log_previews;
        const auto count = log_previews > sdk_previews ? log_previews : sdk_previews;
        if (live.stage > Stage::preview) {
            live.previews = count;
            // Late logs may complete the selected native descriptor, but
            // cannot change the selected candidate or resurrect the table.
            if (!same || sampled) return;
            last_preview = std::move(s);
            if (live.stage < Stage::generation) live.input = last_preview;
            else comparison();
            return;
        }
        if (!sampled) pending_preview = {};
        if (!sampled && !same && sampled_preview && live.pass.valid &&
            live.pass.preview && live.pass.initial_seed != s.seed) {
            // The log poll runs before this frame's SDK read. We will know
            // whether the wire is early or late when that read arrives.
            pending_preview = std::move(s);
            live.previews = count;
            return;
        }
        if (same && sampled) {
            live.previews = count;
            return;
        }
        if (sampled && pending_preview.valid && pending_preview.seed == s.seed &&
            pending_preview.mission == s.mission && pending_preview.planet == s.planet) {
            s = std::move(pending_preview);
            pending_preview = {};
        }
        if (!same || live.stage != Stage::preview) {
            move_to(Stage::preview, true);
            live.pass = {};
            live.card_bytes = false;
            live.card_state = 0;
            live.card_radius_m = 0;
            live.preview_loads = 0;
            live.preview_package = 0;
        }
        last_preview = s;
        live.previews = count;
        live.input = std::move(s);
    }

public:
    Frame live;
    Frame prior(size_t back, bool detail = false) const {
        const auto& items = detail ? steps : history;
        return back && back <= items.size() ? items[items.size()-back] : live;
    }
    size_t size(bool detail = false) const { return detail ? steps.size() : history.size(); }
    void card(const hd2_progress::Preview& data) {
        if (live.stage < Stage::table || live.stage > Stage::preview || !data.state ||
            data.length >= sizeof(data.text)) return;
        const string_view wire(data.text,data.length);
        if (!live.card_bytes || live.input.wire != wire) {
            auto s = decode(wire);
            if (!s.valid) return;
            if (live.stage == Stage::preview && live.input.valid && live.input.seed == s.seed &&
                live.input.planet == s.planet && live.input.mission == s.mission) {
                last_preview = live.input = std::move(s);
            } else preview(std::move(s),true);
            live.card_bytes = true;
        }
        live.card_state = data.state;
        live.card_radius_m = data.radius_m;
    }
    void residency(uint64_t planet, bool briefing, bool launch) {
        if (planet && (live.stage==Stage::table || live.stage==Stage::planet)) {
            move_to(Stage::planet);
            live.planet_package = planet;
            live.package_planet = true;
        }
        if (launch && !live.has_launch_pack && live.stage>=Stage::briefing && live.stage<Stage::launch)
            move_to(Stage::launch);
        if (live.has_launch_pack && !launch && live.stage>=Stage::flight) {
            if (live.stage==Stage::flight) move_to(Stage::ground);
            live.released = true;
        }
        live.has_launch_pack = launch;
        live.has_briefing_pack = briefing;
    }
    void loadout(uint32_t n) {
        if ((live.stage!=Stage::briefing && live.stage!=Stage::loadout) || n>32) return;
        // The first count may come from a saved loadout. Only a subsequent
        // change in the open menu is evidence of active configuration.
        if (live.loadout_count!=UINT32_MAX && live.loadout_count!=n && n)
            move_to(Stage::loadout);
        live.loadout_count=n;
    }
    void travel(uint64_t from, uint64_t to, bool ready) {
        if (!from || !to || !live.create.serial || live.menu!=0 ||
            (live.stage!=Stage::selected && !live.travel_inferred)) return;
        if (live.stage==Stage::selected || (live.stage==Stage::departure && ready)) {
            move_to(ready ? Stage::arrival : Stage::departure);
            live.travel_from=from;
            live.travel_to=to;
            live.travel_inferred=true;
        }
    }
    void sdk(uint32_t state, uint32_t menu, bool spawned) {
        if (state != previous_state) {
            if (state == HF_STATE_SHIP) clear(Stage::ship);
            else if (state == HF_STATE_PREPARE_MISSION) prepare();
            else if (state == HF_STATE_MISSION) {
                prepare();
                move_to(live.ended ? Stage::ground : Stage::flight);
            } else clear(Stage::idle);
            previous_state = state;
            previous_menu = 0;
        }
        if (state == HF_STATE_MISSION) {
            live.spawned = spawned;
            // The local player can exist during the movie. When console
            // records are available, wait for the matching cutscene end.
            if (live.stage == Stage::flight && spawned && !live.has_launch_pack &&
                (!live.console || (!live.launch_seen && log_in_mission))) move_to(Stage::ground);
        }
        if (close_after && live.stamp >= close_after) clear(Stage::ship);
        if (state != HF_STATE_SHIP || menu == UINT32_MAX || menu == previous_menu) return;
        if (close_after && (menu == 14 || menu == 15)) clear(Stage::ship);
        if (menu == 15 && (live.stage < Stage::table || live.stage >= Stage::selected))
            clear(Stage::table);
        if (menu == 14 && live.stage < Stage::briefing) move_to(Stage::briefing);
        if (menu == 0 && ((previous_menu == 15 && live.stage <= Stage::preview) ||
                          (previous_menu == 14 && (live.stage == Stage::briefing ||
                                                   live.stage == Stage::loadout))))
            closing();
        previous_menu = menu;
    }
    void backend(const hd2_sources::Create& c, const hd2_sources::Start& s) {
        if (c.serial && c.serial != seen_create) {
            seen_create = c.serial;
            if (live.stage >= Stage::ship && live.stage <= Stage::preview) move_to(Stage::selected);
            live.create = c;
            live.start = {};
        }
        if (s.serial && s.serial != seen_start) {
            seen_start = s.serial;
            if (live.stage < Stage::launch) move_to(Stage::launch);
            live.create = c;
            live.start = s;
        }
    }
    void formal(Seed s, bool local_user = false) {
        if (!s.valid) return;
        if (live.stage < Stage::generation) {
            if (!local_user && (log_generating || live.stage == Stage::launch))
                pending_formal = std::move(s);
            return;
        }
        if (generator_seed && *generator_seed != s.seed) return;
        live.from_user = local_user;
        live.input = std::move(s);
        comparison();
    }
    void accepted(Seed s, const hd2_progress::Snapshot& p) {
        if (!s.valid || live.stage!=Stage::generation) return;
        // The accepted record can survive a mission. If the program was too
        // short-lived to sample, require a new Start and an exact preview match.
        if (p.valid ? (!p.preview && p.initial_seed==s.seed) :
            (live.start.serial && !s.wire.empty() && s.wire==last_preview.wire))
            formal(std::move(s),true);
    }
    void progress(const hd2_progress::Snapshot& p, const HfApi* api) {
        if (!p.valid) { remember_step(); live.pass = {}; return; }
        if (p.preview && live.stage >= Stage::table && live.stage <= Stage::preview) {
            // The table can request B while A is still finishing.
            if (live.card_bytes && live.input.valid && p.initial_seed != live.input.seed) {
                live.pass = {};
                return;
            }
            if (p.has_descriptor && api && api->read && api->module_base &&
                (!sampled_preview || *sampled_preview != p.initial_seed ||
                 !live.input.valid || live.input.seed != p.initial_seed)) {
                auto seed = from_level(api, p.descriptor);
                if (seed.valid) preview(std::move(seed), true);
            }
            if (live.input.valid && live.input.seed != p.initial_seed) {
                live.input = {};
                last_preview = {};
            }
            if (live.stage != Stage::preview || !live.input.valid) {
                live.pass = {};
                return;
            }
        } else if (p.preview || live.stage != Stage::generation) {
            live.pass = {};
            return;
        } else {
            generator_seed = p.initial_seed;
            if (live.input.valid && live.input.seed != p.initial_seed) {
                live.input = {};
                live.from_user = live.compared = live.same = false;
                live.pass = {};
            }
            if (p.has_descriptor && !live.input.valid && api && api->read && api->module_base)
                formal(from_level(api, p.descriptor));
        }
        if (live.pass.valid && (p.restarts != live.pass.restarts ||
            p.op != live.pass.op)) remember_step();
        live.pass = p;
    }
    void log(string_view line, const Labels& labels) {
        const auto has = [&](string_view x){return line.find(x) != string_view::npos;};
        // The console may flush an entire 16 KiB chunk after the SDK has
        // already entered Mission. Attribute packages by log order only.
        if (has("[Game] on game state change,")) {
            if (has("Enter: PrepareMission")) {
                log_generating = live.stage != Stage::idle;
                log_in_mission = false;
                live.packages = 0;
                live.last_package = 0;
            } else {
                log_generating = false;
                log_in_mission = has("Enter: Mission");
            }
            return;
        }
        constexpr string_view pkg = "[PackageLoader] Loaded package #ID[";
        if (auto at = line.find(pkg); at != string_view::npos) {
            uint64_t key{};
            if (!unhex(line.substr(at + pkg.size(),16),key)) return;
            if (log_generating) { ++live.packages; live.last_package = key; return; }
            if (live.stage == Stage::preview && logged_candidate && live.input.valid &&
                *logged_candidate == live.input.seed && !labels.packages.count(key)) {
                ++live.preview_loads;
                live.preview_package = key;
            }
            if (live.stage == Stage::table || live.stage == Stage::planet ||
                (live.stage == Stage::preview && !live.pass.valid && !live.card_bytes)) {
                const auto it = labels.packages.find(key);
                if (it != labels.packages.end() && it->second.name == L"选星资源") {
                    move_to(Stage::planet);
                    live.planet_package = key;
                    live.package_planet = false;
                    live.input = {};
                    last_preview = pending_preview = {};
                    sampled_preview.reset();
                }
            }
            return;
        }
        if (has("[LevelGeneration] Setting up ")) {
            const auto begin = line.find("f3fb");
            if (begin == line.npos) return;
            auto part = line.substr(begin);
            auto s = decode(part.substr(0,part.find_first_of(" \r\t")));
            if (!s.valid) return;
            if (has("Setting up minimap generation")) {
                logged_candidate = s.seed;
                if (live.card_bytes && live.stage == Stage::preview) {
                    const auto n=++log_previews;
                    if (n > live.previews) live.previews=n;
                    return;
                }
                preview(std::move(s), false);
            }
            else if (has("Setting up level generation with seed")) {
                if (generator_seed && *generator_seed != s.seed) return;
                if (!log_in_mission && live.stage >= Stage::launch) log_generating = true;
                formal(std::move(s));
            }
            return;
        }
        if (has("play_scene: ship_hellpod_launch") && live.stage >= Stage::boarding) {
            if (live.stage < Stage::launch) move_to(Stage::launch);
            live.launch_seen = true;
        }
        if (has("end_scene: ship_hellpod_launch") && live.launch_seen && !live.ended) {
            live.ended = true;
            if (live.stage == Stage::flight) move_to(Stage::ground);
        }
        // Delayed console writes must not move an SDK mission back to the ship.
        if (live.stage >= Stage::generation || live.stage == Stage::idle) return;
        if (has("play_scene: ship_planet_") || has("end_scene: ship_planet_arrival"))
            live.travel_inferred=false;
        if (has("on_enter(Hologram)") && live.stage == Stage::ship) clear(Stage::table);
        if (has("on_exit(Hologram)") && live.stage >= Stage::table &&
            live.stage <= Stage::preview && previous_menu != 15) closing();
        if (has("play_scene: ship_planet_departure") && live.stage < Stage::boarding) move_to(Stage::departure);
        if (has("play_scene: ship_planet_arrival") && live.stage < Stage::boarding) move_to(Stage::arrival);
        if (has("end_scene: ship_planet_arrival") && live.stage == Stage::arrival) move_to(Stage::selected);
        if (has("[Seater] set_entering") && live.stage < Stage::briefing) move_to(Stage::boarding);
        if (has("on_enter(Loadout)") && live.stage < Stage::briefing) move_to(Stage::briefing);
        if (has("rpc_sync_stratagem_changes") && live.stage >= Stage::briefing && live.stage < Stage::launch) {
            move_to(Stage::loadout);
            constexpr string_view mark = "stratagem count: ";
            if (auto i = line.find(mark); i != line.npos) {
                auto val = line.substr(i + mark.size());
                std::from_chars(val.data(), val.data()+val.size(), live.choices);
            }
        }
        if (has("play_scene: ship_bridge_hellpod_launch")) move_to(Stage::launch);
        if (has("on_exit(Loadout)") && previous_menu != 14 &&
            (live.stage == Stage::briefing || live.stage == Stage::loadout)) closing();
    }
};
} // namespace hd2_panel
