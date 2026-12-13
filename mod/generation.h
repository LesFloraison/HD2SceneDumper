// Included inside hd2snap only for the temporary, solo generation DLL.
// One game-thread request per process, bound to the CLI's current run folder.
namespace generation {
struct Run {
    bool armed = false, continued = false, started = false, finished = false;
    uint32_t state = UINT32_MAX, last_seed = 0;
    uint64_t entered = 0, poll = 0;
    uintptr_t base = 0;
    fs::path output;
    std::string seed;
    std::array<float, 3> drop{};
    unsigned delay_ms = 0;
    std::vector<std::string> attempts;
    std::vector<uint32_t> objectives;
    bool diagnostics = false;
    bool tables_only = false;
};
static Run run;

template<class T> static T read(const HfApi *api, uintptr_t address) {
    T v{};
    if (!address || api->read(address, &v, sizeof(v))) throw std::runtime_error("Generation read failed");
    return v;
}

#include "generation_grid.h"
#include "trace_voronoi.h"
#include "trace_layout.h"
#include "trace_height_grid.h"
#include "trace_subregions.h"

// Reject a changed entry point before invoking any private build-specific function.
template<class F> static F entry(const HfApi *api, uintptr_t offset, uint64_t signature) {
    if (read<uint64_t>(api, run.base + offset) != signature)
        throw std::runtime_error("Unexpected game.dll function signature");
    return reinterpret_cast<F>(run.base + offset);
}

// FC39F0 is a trusted-data parser. Bound its variable-length writes here as
// well as in the Python encoder. All sizes below are decoded bytes.
static bool valid_seed(const std::string &hex) {
    if (hex.size() < 80 || hex.size() >= 512 || hex.size() % 2 || hex.compare(0, 4, "f3fb") ||
        hex.find_first_not_of("0123456789abcdef") != std::string::npos) return false;
    size_t at = 31;
    auto array = [&](size_t limit, size_t width) {
        if ((at + 1) * 2 > hex.size()) return false;
        const auto count = std::stoul(hex.substr(2 * at, 2), nullptr, 16);
        at += 1 + width * count;
        return count <= limit && at * 2 <= hex.size();
    };
    if (!array(32, 4) || !array(8, 1) || !array(3, 1) || !array(2, 1)) return false;
    ++at; // subfaction
    if (!array(4, 4)) return false;
    at += 2; // flags
    return array(8, 4) && at * 2 == hex.size();
}

static bool arm(HfMod *mod) {
    const auto api = HF_API(mod);
    if (run.output.empty()) {
        std::ifstream paths(context.folder / "outputs.txt", std::ios::binary);
        run.output = config_path(paths);
    }
    std::ifstream request(run.output / "request.txt", std::ios::binary);
    if (!request) return false;
    const auto logs = api->logs_folder(mod);
    std::string id;
    if (!(request >> id) || !logs || id != fs::u8path(logs).filename().u8string())
        throw std::runtime_error("Request is for a different session");
    if (!(request >> run.seed)) throw std::runtime_error("Missing generation request");
    run.tables_only = run.seed == "tables";
    if (!run.tables_only && (!(request >> run.delay_ms >> run.drop[0] >> run.drop[1]) ||
        !valid_seed(run.seed) || run.delay_ms > 60000 ||
        !(std::abs(run.drop[0]) <= 1024 && std::abs(run.drop[1]) <= 1024)))
        throw std::runtime_error("Invalid F3FB request");
    size_t size = 0;
    run.base = api->module_base("game.dll", &size);
    if (!run.base || size != 0x4744000 || !api->session)
        throw std::runtime_error("Expected build 25480438 with solo session API");
    std::string extra;
    if (request >> extra) run.diagnostics = (extra == "layout");
    api->log(mod, "Generation armed for %s", id.c_str());
    run.armed = true;
    return true;
}

static void check_request() {
    if (!fs::is_regular_file(run.output / "request.txt"))
        throw std::runtime_error("Generation request cancelled");
}

static void launch(HfMod *mod, uintptr_t user) {
    const auto api = HF_API(mod);
    const auto decode = entry<void (*)(void*, const char*, uint32_t)>(api, 0xfc3d60, 0x83485708245c8948);
    const auto encode = entry<uint32_t (*)(const void*, char*, uint32_t)>(api, 0xfc3e20, 0x74894818245c8948);
    const auto select = entry<uint32_t (*)(const void*, uint32_t*, uint32_t*)>(api, 0x1756660, 0xc0ec814857565340);
    const auto set_seed = entry<void (*)(uintptr_t, const char*)>(api, 0x1350180, 0x83485718245c8948);
    const auto set_drop = entry<void (*)(uintptr_t, const float*)>(api, 0x1350540, 0x4c894818245c8948);
    const auto transition = entry<void (*)(uintptr_t, int)>(api, 0x1350680, 0x8b4870ec83485340);

    // Native decode maps mission id to a row. Missing ids silently become row
    // zero, so insist on a lossless native round trip before starting a world.
    alignas(16) std::array<uint8_t, 0xe8> descriptor{};
    std::array<char, 512> encoded{}, accepted{};
    decode(descriptor.data(), run.seed.c_str(), static_cast<uint32_t>(run.seed.size()));
    encode(descriptor.data(), encoded.data(), static_cast<uint32_t>(encoded.size()));
    if (std::strncmp(encoded.data(), run.seed.c_str(), encoded.size()) ||
        descriptor[8] < 2 || descriptor[8] > 4 || !descriptor[9] || descriptor[9] > 10)
        throw std::runtime_error("Unsupported mission row, faction, difficulty or descriptor");
    // Cross-check objective selection from a descriptor with no supplied IDs.
    // Exact F3FB replay still respects the supplied order, including duplicates.
    std::fill(descriptor.begin() + 0x1d, descriptor.begin() + 0xa0, uint8_t{0});
    std::array<uint32_t, 32> ids{};
    const auto n = select(descriptor.data(), ids.data(), nullptr);
    if (n > ids.size()) throw std::runtime_error("Unexpected objective count");
    run.objectives.assign(ids.begin(), ids.begin() + n);
    check_request();
    set_seed(user, encoded.data());
    if (api->read(user + 0x164b8, accepted.data(), accepted.size()) ||
        std::strncmp(accepted.data(), encoded.data(), encoded.size()))
        throw std::runtime_error("The engine did not accept the requested seed");
    set_drop(user, run.drop.data());
    run.started = true;
    api->log(mod, "Starting solo level generation with %u independently selected objectives", n);
    transition(user, 3); // normal ship -> PrepareMission path
}

// Read the pass list once per effective seed. The restart counter advances
// before the previous attempt is dismantled, so it cannot signal a new list.
static void trace(const HfApi *api, uintptr_t lg, bool done) {
    const auto seed = read<uint32_t>(api, lg + 0xf0);
    const auto restarts = read<uint32_t>(api, lg + 0xf954);
    const auto initial = read<uint32_t>(api, lg + 8);
    if (run.attempts.empty() || seed != run.last_seed) {
        if (run.attempts.size() >= 128) throw std::runtime_error("Too many generation attempts");
        const auto list = read<uintptr_t>(api, lg + 0x2a8);
        const auto count = read<uint32_t>(api, list + 0x19b000);
        if (!count || count > 256) throw std::runtime_error("Invalid generation pass list");
        std::ostringstream out;
        out << "{\"seed\":" << seed << ",\"restarts\":" << restarts << ",\"progress\":"
            << read<uint32_t>(api, list + 0x19b004) << ",\"passes\":[";
        for (uint32_t i = 0; i < count; ++i) {
            const auto p = list + 0x19b0 * i;
            const auto name = read<std::array<char, 128>>(api, read<uintptr_t>(api, p + 0x1988));
            const std::string label(name.begin(), std::find(name.begin(), name.end(), '\0'));
            if (label.empty() || label.size() == name.size() ||
                label.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") != std::string::npos)
                throw std::runtime_error("Invalid generation pass name");
            out << (i ? "," : "") << "\n{\"op\":" << read<uint32_t>(api, p)
                << ",\"name\":\"" << label << "\",\"state\":" << read<uint64_t>(api, p + 0x1990) << "}";
        }
        out << "]}";
        run.attempts.emplace_back(out.str());
        run.last_seed = seed;
    }
    if (!done) return;
    std::ofstream file;
    file.exceptions(std::ios::badbit | std::ios::failbit);
    file.open(run.output / "pass_trace.json", std::ios::binary);
    file << "{\"initial\":" << initial << ",\"effective\":" << seed << ",\"restarts\":" << restarts
         << ",\"selected_objectives\":[";
    for (size_t i = 0; i < run.objectives.size(); ++i) file << (i ? "," : "") << run.objectives[i];
    file << "],\"attempts\":[";
    for (size_t i = 0; i < run.attempts.size(); ++i) file << (i ? "," : "") << run.attempts[i];
    file << "]}\n";
    file.close();
}

static void update(HfMod *mod) {
    const auto api = HF_API(mod);
    const auto now = GetTickCount64();
    if (run.finished || now < run.poll) return;
    const auto state = api->game_state(mod);
    if (state < HF_STATE_TITLE) return;
    if (!run.armed && !arm(mod)) { run.poll = now + 250; return; }
    HfSession session{};
    session.role = UINT32_MAX;
    api->session(mod, &session);
    if (session.role != HF_SESSION_SOLO) throw std::runtime_error("Refusing non-solo session");
    if (run.state != state) {
        run.entered = now;
        run.state = state;
        api->log(mod, "Generation state %u", state);
    }
    const auto game = hf_global_Game(mod);
    const auto user = reinterpret_cast<uintptr_t>(hf_global_LocalUser(mod));
    if (!game || !user) return;
    const auto elapsed = now - run.entered;
    if (run.started) {
        if (state != HF_STATE_PREPARE_MISSION && state != HF_STATE_MISSION) return;
        hd2_water::observe(api, mod, state);
        const bool ready = state == HF_STATE_MISSION && elapsed >= run.delay_ms;
        const auto lg = reinterpret_cast<uintptr_t>(game->level);
        trace(api, lg, ready);
        if (state == HF_STATE_PREPARE_MISSION && run.diagnostics) {
            observe_voronoi(api, lg, run.output);
            observe_layout(api, lg, run.output);
            observe_height_grid(api, lg, run.output);
            observe_subregions(api, lg, run.output);
        }
        if (state == HF_STATE_PREPARE_MISSION) observe_grid(api, lg, run.output);
        if (ready) {
            run.finished = true;
            check_request();
            capture(mod, state, false);
            api->log(mod, "Generation complete");
        }
        return;
    }
    if (read<uint32_t>(api, user + 0x159c8) != 1) return;
    if (state == HF_STATE_TITLE && !run.continued && elapsed >= 5500) {
        const auto title = reinterpret_cast<uintptr_t>(game) + 0x11e8;
        if (read<uint32_t>(api, user + 0x159cc) || read<uint32_t>(api, title + 0x30)) return;
        const auto ready = entry<bool (*)(uintptr_t)>(api, 0xad6e40, 0x8b4860ec83485340);
        const auto begin = entry<void (*)(uintptr_t, float)>(api, 0xad7130, 0x74894808245c8948);
        const auto enter = entry<void (*)(uintptr_t)>(api, 0xad6c70, 0x518b30ec83485340);
        if (ready(title)) {
            check_request();
            run.continued = true;
            begin(title, 0.f);
            enter(title);
        }
    } else if (state == HF_STATE_SHIP && elapsed >= 11000 && read<uint32_t>(api, user + 0x166dc) == 2) {
        if (run.diagnostics || run.tables_only) {
            check_request();
            export_generation_config(api, run.output / "config");
        }
        if (run.tables_only) {
            run.finished = true;
            api->log(mod, "Static tables exported");
            return;
        }
        launch(mod, user);
    }
}
} // namespace generation

static void tick(HfMod *mod, float, void *) {
    try {
        generation::update(mod);
    } catch (const std::exception &e) {
        generation::run.finished = true;
        HF_API(mod)->log(mod, "Generation failed: %s", e.what());
    }
}
