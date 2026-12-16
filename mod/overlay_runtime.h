#pragma once
#include <windows.h>
#include <hellforge_mod.h>
#include "overlay_panel.h"
#include "overlay_packages.h"
#include "world_arrays.h"
#include <atomic>
#include <memory>

namespace hd2_panel {

// Everything in a View is owned. A render callback keeps its copy alive
// across draw(), even if the game publishes another view in the meantime.
struct View {
    Frame frame;
    unsigned page{}, back{}, total{};
    bool right{};
    uint32_t session_version{};
};

class Runtime {
    Labels labels; // immutable after add_screen
    std::shared_ptr<const View> published;
    std::atomic<bool> visible{true};
    const HfApi* sdk{};
    HfMod* owner{};

    // Game thread only. Freeze the entire bounded history on the first F5
    // so that later events cannot move the frame under the reader.
    Timeline timeline;
    hd2_sources::Sources sources;
    PackageWatch packages;
    std::vector<Frame> frozen;
    unsigned page{}, back{};
    bool right{}, f5{}, f6{}, reviewing_steps{};
    uint64_t next_view{}, next_world{}, next_wire{}, next_drop{};
    uint32_t role = HF_SESSION_SOLO, version{};

    HfSession session() const noexcept {
        HfSession result{};
        result.role = UINT32_MAX; // SOLO is zero. An empty reply must not opt in.
        sdk->session(owner, &result);
        return result;
    }

    static int draw(void* user, const HfDraw* d, const HfInput* input, float) noexcept {
        if (input && input->closing) return 0;
        auto& self = *static_cast<Runtime*>(user);
        const auto view = std::atomic_load(&self.published);
        if (view && d) {
            // SDK session() just copies the loader's synchronized role data.
            // It can change while the game thread is paused between updates.
            const auto current = self.session();
            if (current.role != HF_SESSION_SOLO || current.version != view->session_version) return 1;
            try {
                static Renderer renderer; // only constructed and used on the render thread
                renderer.draw(d, view->frame, self.labels, view->page, view->back, view->total, view->right);
            } catch (...) {
                // A drawing failure must not unwind into the overlay host.
                return 0;
            }
        }
        return 1;
    }

    static bool key(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }
    const Frame& selected() const { return back ? frozen[back - 1] : timeline.live; }

    bool controls() {
        // Also accept a short tap entirely between game ticks if Windows
        // still has the press bit. Holding a key must not repeat pages.
        const SHORT previous = GetAsyncKeyState(VK_F5), next = GetAsyncKeyState(VK_F6);
        const bool step = (previous & 0x8001) && !f5, turn = (next & 0x8001) && !f6;
        f5 = (previous & 0x8000) != 0;
        f6 = (next & 0x8000) != 0;
        if (!(step || turn) || !visible.load()) return false;
        DWORD pid = 0;
        GetWindowThreadProcessId(GetForegroundWindow(), &pid);
        if (pid != GetCurrentProcessId()) return false;
        if (step) {
            if (key(VK_SHIFT)) {
                frozen.clear();
                back = 0;
            } else {
                const bool detail = key(VK_CONTROL);
                if ((!back || reviewing_steps != detail) && timeline.size(detail)) {
                    reviewing_steps = detail;
                    back = 0;
                    frozen.clear();
                    frozen.reserve(timeline.size(detail));
                    for (size_t n = 1; n <= timeline.size(detail); ++n)
                        frozen.push_back(timeline.prior(n, detail));
                }
                if (reviewing_steps == detail && back < frozen.size()) ++back;
            }
            page = 0;
        }
        if (turn) {
            if (key(VK_CONTROL)) right = !right;
            else if (++page >= pages(selected())) page = 0;
        }
        return true;
    }

    void world(const HfApi* api, HfMod* mod) {
        auto& f = timeline.live;
        f.units = f.levels = f.instances = UINT32_MAX;
        if (f.state != HF_STATE_MISSION) return;
        // Read counts only. No entity enumeration, pose reads or array copies.
        using hd2_progress::detail::read;
        const auto main_world = hf_fn_MainWorld(mod);
        const auto w = main_world ? reinterpret_cast<uintptr_t>(main_world()) : 0;
        hd2_world::ArrayHeader levels{};
        uint32_t n{};
        if (read(api, w, 0x2305b8, n) && n <= (1u << 22)) f.units = n;
        if (read(api, w, 0x230588, levels) && levels.count <= levels.capacity &&
            levels.count <= 131072 && (!levels.count || levels.data)) f.levels = levels.count;
        const auto objectives = reinterpret_cast<uintptr_t>(hf_global_ObjectiveManager(mod));
        if (read(api, objectives, offsetof(HfObjectiveManager, instance_count), n)) f.instances = n;
    }

    void wire(const HfApi* api, HfMod* mod, const hd2_progress::Snapshot& p) {
        const auto& f = timeline.live;
        if (p.preview || f.stage != Stage::generation || (!f.input.native && !f.input.wire.empty()) ||
            f.stamp < next_wire) return;
        next_wire = f.stamp + 100;
        // The timeline checks this against current generation inputs.
        const auto user = reinterpret_cast<uintptr_t>(hf_global_LocalUser(mod));
        char text[512]{};
        if (!hd2_progress::detail::read(api, user, 0x164b8, text)) return;
        const auto end = static_cast<const char*>(std::memchr(text, 0, sizeof(text)));
        if (!end) return;
        auto seed = decode(string_view(text, size_t(end - text)));
        timeline.accepted(std::move(seed),p);
    }

public:
    bool start(const HfApi* api, HfMod* mod, const std::filesystem::path& folder) {
        if (api->size < offsetof(HfApi, screen_show) + sizeof(api->screen_show) ||
            !api->add_screen || !api->screen_show || !api->session) return false;
        sdk = api;
        owner = mod;
        labels.load(folder / L"overlay-labels.tsv");
        if (const char* logs = api->logs_folder(mod)) sources.init(std::filesystem::u8path(logs));
        const HfScreen screen{sizeof(HfScreen), "Scene generation", VK_F7, 0, this, draw,
            [](void* user, int open) { static_cast<Runtime*>(user)->visible.store(open != 0); }, nullptr};
        const int id = api->add_screen(mod, &screen);
        if (id <= 0) return false;
        api->screen_show(mod, id, 1);
        return true;
    }

    void discard() noexcept {
        std::atomic_store(&published, std::shared_ptr<const View>{});
    }

    void update(const HfApi* api, HfMod* mod, uint32_t state, bool spawned) {
        const auto current = session();
        if (current.role != role || current.version != version) {
            discard();
            timeline = Timeline{};
            packages = PackageWatch{};
            // The log directory spans role changes. Do not replay co-op
            // records if this process returns to solo play.
            sources = hd2_sources::Sources{};
            frozen.clear();
            back = page = 0;
            next_wire = next_world = next_view = 0;
            f5 = f6 = true;
            role = current.role;
            version = current.version;
        }
        if (role != HF_SESSION_SOLO) return;
        Frame& f = timeline.live;
        const Stage before = f.stage;
        const bool transition = state != f.state;
        const auto now = GetTickCount64();
        f.stamp = now;
        f.console = sources.console_has_data;
        f.console_file = sources.console_found;
        uint32_t menu{};
        const auto menus = reinterpret_cast<uintptr_t>(hf_global_MenuStates(mod));
        if (!hd2_progress::detail::read(api, menus, offsetof(HfMenuStates, presenter), menu)) menu = UINT32_MAX;
        timeline.sdk(state, menu, spawned);
        f.state = state;
        f.menu = menu;
        if (transition || now >= next_world) {
            world(api, mod);
            next_world = now + 200;
        }
        sources.poll(now, [&](string_view line) {
            f.console = sources.console_has_data;
            timeline.log(line, labels);
            f.state = state;
            f.menu = menu;
        });
        f.console = sources.console_has_data;
        f.console_file = sources.console_found;
        const auto packs = packages.poll(api, mod, state, menu, now, labels);
        if (packs.valid) timeline.residency(packs.planet, packs.briefing, packs.launch);
        if (state==HF_STATE_SHIP && menu==14) {
            if (now>=next_drop) {
                f.drop=landing(api,mod);
                next_drop=now+100;
            }
            const auto history=reinterpret_cast<uintptr_t>(hf_global_PlayerHistory(mod));
            uint32_t n{};
            using hd2_progress::detail::read;
            if (read(api,history,offsetof(HfPlayerHistory,count),n) && n==1 &&
                read(api,history,0x38+0x788,n)) timeline.loadout(n);
        }
        const bool table = state==HF_STATE_SHIP && f.stage>=Stage::table && f.stage<=Stage::preview;
        if (table) timeline.card(hd2_progress::card(api,mod));
        const auto p = table || state==HF_STATE_PREPARE_MISSION ?
            hd2_progress::sample(api, mod, state) : hd2_progress::Snapshot{};
        timeline.progress(p, api);
        wire(api, mod, p);
        timeline.backend(sources.create, sources.start);
        if (packs.valid) timeline.travel(packs.travel_from,packs.travel_to,packs.travel_ready);

        const bool changed = f.stage != before;
        if (changed && api->log) api->log(mod,
            "Scene panel stage %u, SDK %u/menu %u, card %u, descriptor %u, step %u, console data %u",
            unsigned(f.stage),state,menu,f.card_state,unsigned(f.input.valid),unsigned(f.pass.valid),unsigned(f.console));
        if (!back && changed) page = 0;
        if (!controls() && (back || (!changed && now < next_view))) return;
        if (page && page >= pages(selected())) page = 0;
        const auto total = static_cast<unsigned>(back ? frozen.size() : timeline.size());
        std::atomic_store(&published, std::make_shared<const View>(View{selected(), page, back, total, right, version}));
        next_view = now + 33;
    }
};

// Registration can race a game update. Publish the fully initialized runtime
// once, and keep the independent F9 capture path available on any failure.
inline std::atomic<Runtime*> running{};

inline bool init(const HfApi* api, HfMod* mod, const std::filesystem::path& folder) noexcept {
    try {
        static Runtime runtime;
        if (!runtime.start(api, mod, folder)) return false;
        running.store(&runtime);
        return true;
    } catch (...) {
        return false;
    }
}

inline void tick(const HfApi* api, HfMod* mod, uint32_t state, bool spawned) noexcept {
    if (auto runtime = running.load()) {
        try {
            runtime->update(api, mod, state, spawned);
        } catch (...) {
            running.store(nullptr);
            runtime->discard();
            api->log(mod, "Scene overlay sampling stopped after an error. F9 capture is still available.");
        }
    }
}
} // namespace hd2_panel
