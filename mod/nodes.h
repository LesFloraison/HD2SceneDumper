#pragma once

// Included by scene.cpp after UnitTable and Snapshot. All engine reads take
// place on the same SDK game-thread callback as the root transforms.
namespace hd2snap {
namespace detail {
struct NodeRecord {
    uint32_t unit, index;
    int32_t parent;
    uint32_t flags;
    Matrix world;
    std::array<float, 15> local; // rotation[9], position[3], scale[3]
};
struct MeshRecord {
    uint32_t unit, index;
    int32_t node;
    uint32_t flags, name_key, visibility_raw;
};
static_assert(sizeof(NodeRecord) == 140 && offsetof(NodeRecord, local) == 80);
static_assert(sizeof(MeshRecord) == 24 && offsetof(MeshRecord, visibility_raw) == 20);
constexpr uint32_t world_ok = 1, local_ok = 2, parent_ok = 4;
constexpr uint32_t mesh_node_ok = 1, mesh_name_read = 2, mesh_mask_read = 4;

template <size_t N>
static bool pose_data(const HfApi *api, const float *src, std::array<float, N> &out) {
    if (src && !api->read(reinterpret_cast<uintptr_t>(src), out.data(), sizeof(out)) &&
        std::all_of(out.begin(), out.end(), [](float x) { return std::isfinite(x); })) return true;
    out.fill(0);
    return false;
}

// The graph reference and node index found in older run37..40 mesh
// inventories are only accepted if the address of that exact world matrix
// also comes back from UnitWorldPose. SDK UnitDeltaPosition documents +0x28.
struct Binding {
    uintptr_t graph;
    int32_t node;
};
static_assert(offsetof(Binding, node) == 8);
static int32_t bound_node(const HfApi *api, Binding b, uintptr_t unit,
                          const std::vector<const float *> &poses) {
    uintptr_t worlds = 0;
    // Static and dynamic units embed their graphs at different offsets.
    if ((b.graph != unit + 0x60 && b.graph != unit + 0x48) ||
        b.node < 0 || static_cast<size_t>(b.node) >= poses.size() || !poses[b.node] ||
        api->read(b.graph + 0x28, &worlds, sizeof(worlds)) || !worlds ||
        worlds + b.node * sizeof(Matrix) != reinterpret_cast<uintptr_t>(poses[b.node])) return -1;
    return b.node;
}

// Some static UnitMesh objects have no per-mesh graph reference. Resolve
// the embedded graph independently via the SDK's node count and exact pose
// addresses. No references to the captured unit survive this call.
struct UnitGraph {
    bool is_static = false;
    std::vector<uint32_t> parents, names, sorted_names;

    static bool array(const HfApi *api, uintptr_t field, size_t count, std::vector<uint32_t> &v) {
        uintptr_t ptr{};
        const size_t bytes = count * sizeof(uint32_t);
        if (api->read(field, &ptr, sizeof(ptr)) || ptr < 0x10000 || ptr > UINTPTR_MAX - bytes)
            return false;
        v.resize(count);
        if (!api->read(ptr, v.data(), bytes)) return true;
        v.clear();
        return false;
    }

    void load(const HfApi *api, uintptr_t unit, const std::vector<const float *> &poses,
              bool need_parents, bool need_names) {
        is_static = false;
        parents.clear();
        names.clear();
        sorted_names.clear();
        if ((!need_parents && !need_names) || poses.empty() || !poses[0]) return;
        uintptr_t graph{};
        for (auto candidate : {unit + 0x48, unit + 0x60}) {
            uint32_t count{};
            uintptr_t worlds{};
            if (api->read(candidate + 0x10, &count, sizeof(count)) || count != poses.size() ||
                api->read(candidate + 0x28, &worlds, sizeof(worlds)) ||
                worlds != uintptr_t(poses[0]) || worlds > UINTPTR_MAX - count * sizeof(Matrix)) continue;
            if (graph) return; // Ambiguous owner.
            graph = candidate;
        }
        if (!graph) return;
        for (size_t i = 1; i < poses.size(); ++i)
            if (poses[i] && uintptr_t(poses[i]) != uintptr_t(poses[0]) + i * sizeof(Matrix)) return;
        is_static = graph == unit + 0x48;
        if (need_parents) array(api, graph + 0x38, poses.size(), parents);
        if (is_static && need_names && array(api, graph + 0x40, poses.size(), names)) {
            sorted_names = names;
            std::sort(sorted_names.begin(), sorted_names.end());
        }
    }

    bool static_binding(const HfApi *api, uintptr_t mesh, int32_t node,
                        const std::vector<const float *> &poses, uint32_t &name) const {
        if (!is_static || node < 0 || size_t(node) >= names.size() || !poses[node]) return false;
        int32_t bounds_node{};
        if (api->read(mesh + 0xc8, &bounds_node, sizeof(bounds_node)) || bounds_node != node ||
            api->read(mesh + 0xd0, &name, sizeof(name)) || !name || names[node] != name) return false;
        const auto range = std::equal_range(sorted_names.begin(), sorted_names.end(), name);
        return range.second - range.first == 1;
    }
};

// Row vectors: the local basis rows are scaled independently. Allow for
// float rounding in world coordinates near the edge of the 2048 m map.
static bool agrees_with_parent(const NodeRecord &child, const NodeRecord &parent) {
    if ((child.flags & (world_ok | local_ok)) != (world_ok | local_ok) ||
        !(parent.flags & world_ok)) return false;
    for (size_t row = 0; row < 4; ++row) {
        const double scale = row == 3 ? 1. : child.local[12 + row];
        for (size_t col = 0; col < 4; ++col) {
            double expected = row == 3 ? parent.world[12 + col] : 0.;
            for (size_t k = 0; k < 3; ++k)
                expected += scale * child.local[3 * row + k] * parent.world[4 * k + col];
            if (std::abs(expected - child.world[4 * row + col]) > (row == 3 ? .0005 : .0001))
                return false;
        }
    }
    return true;
}

// SDK 20 describes the packed graph record. Some getter implementations
// return its decoded parent index (0 is the root, 1 is its first child).
// A low half of 1 alone cannot disambiguate those encodings.
static bool resolve_parent(NodeRecord &n, const std::vector<NodeRecord> &nodes,
                           const UnitGraph &graph, uint32_t raw, uint32_t root_raw) {
    const bool direct = root_raw == UINT32_MAX || root_raw == UINT16_MAX;
    if (!n.index)
        return (direct || !raw) && (graph.parents.empty() || graph.parents[0] == 0);
    uint32_t p{};
    if (!graph.parents.empty()) {
        const uint32_t edge = graph.parents[n.index];
        if ((edge & 0xffff) != 1) return false; // External parent or disconnected.
        p = edge >> 16;
        if (raw != p && raw != edge) return false;
    } else if (direct) p = raw;
    else if (!root_raw && (raw & 0xffff) == 1) p = raw >> 16;
    else return false;
    if (p >= n.index || !agrees_with_parent(n, nodes[p])) return false;
    n.parent = static_cast<int32_t>(p);
    return true;
}

// RendererWindowSize documents EngineCore+0x338 and the default window id.
// This measures the back buffer. An auxiliary render can use a different
// viewport and a different aspect ratio, even with the same camera pose.
static bool back_buffer_size(HfMod *mod, uint32_t &width, uint32_t &height) {
    const auto size = hf_fn_RendererWindowSize(mod);
    if (!size) return false;
    const auto core = reinterpret_cast<uintptr_t>(hf_global_EngineCore(mod));
    void *renderer = nullptr;
    if (!core || HF_API(mod)->read(core + 0x338, &renderer, sizeof(renderer)) || !renderer)
        return false;
    __try {
        size(renderer, 0xffffffu, &width, &height);
    } __except (EXCEPTION_EXECUTE_HANDLER) { return false; }
    return width && height && width <= 65535 && height <= 65535;
}

// UnitNumCameras is a documented getter. The camera array location is a
// hypothesis from run37 water_replay/camera/recovery. Require the SDK count,
// owner graph, node and pose all to agree. CameraWorldToScreen documents the
// projection fields. A matching last render can still be an auxiliary pass.
static uint32_t cameras(std::ostream &out, const HfApi *api, uintptr_t unit, uint32_t id,
                        uint32_t count, const std::vector<const float *> &poses,
                        const std::vector<NodeRecord> &nodes, const Snapshot &s) {
    struct CameraSlot { uintptr_t camera; uint64_t reserved; };
    struct Projection { float near_z, far_z; uint32_t type; float fov; };
    static_assert(sizeof(CameraSlot) == 16 && sizeof(Projection) == 16);
    hd2_world::ArrayHeader h{};
    uint32_t validated = 0;
    out << "{\"unit\":" << id << ",\"count\":" << count << ",\"cameras\":[";
    if (!api->read(unit + 0x110, &h, sizeof(h)) && h.count == count && h.capacity >= count &&
        count <= 256 && h.data) {
        for (uint32_t i = 0; i < count; ++i) {
            uintptr_t camera = 0;
            if (api->read(h.data + i * sizeof(CameraSlot), &camera, sizeof(camera)) || !camera) continue;
            Binding b{};
            if (api->read(camera + 0x18, &b, sizeof(b))) continue;
            const int32_t index = bound_node(api, b, unit, poses);
            if (index < 0) continue;
            const auto &pose = nodes[index].world;
            Projection projection{};
            uint32_t render_id = 0;
            if (api->read(camera + 4, &render_id, sizeof(render_id)) ||
                api->read(camera + 0x28, &projection, sizeof(projection)) ||
                !std::isfinite(projection.near_z) || !std::isfinite(projection.far_z) ||
                !std::isfinite(projection.fov)) continue;
            // Last word of the 32-byte CameraSyncFrustum payload. Explicit
            // frusta can leave an old FOV in +0x34, so retain the mode too.
            uint32_t mode{};
            const bool has_mode = !api->read(camera + 0x50, &mode, sizeof(mode));
            if (validated++) out << ',';
            out << "{\"index\":" << i << ",\"node\":" << index << ",\"render_id\":" << render_id
                << ",\"near\":" << projection.near_z << ",\"far\":" << projection.far_z
                << ",\"projection_type\":" << projection.type << ",\"vertical_fov\":" << projection.fov
                << ",\"frustum_mode\":";
            if (has_mode) out << mode;
            else out << "null";
            out << ",\"matches_last_render\":" << (s.camera_ok && s.camera == pose) << ",\"pose\":";
            matrix(out, pose);
            out << '}';
        }
    }
    out << "]}";
    return validated;
}
} // namespace detail

static void capture_nodes(HfMod *mod, const Snapshot &s, const fs::path &dir) {
    using namespace detail;
    const UnitTable table(mod);
    const auto api = table.api;
    const auto resolve = hf_fn_UnitFromHandle(mod);
    const auto alive = table.get(hf_fn_UnitAlive, 0x720, 0x1FEEB0);
    const auto node_count = table.get(hf_fn_UnitNumSceneGraphItems, 0x4F8, 0x2047B0);
    const auto mesh_count = table.get(hf_fn_UnitNumMeshes, 0x1A8, 0x200CD0);
    const auto world_pose = table.get(hf_fn_UnitWorldPose, 0x90, 0x1FD220);
    const auto local_pose = table.get(hf_fn_UnitLocalPose, 0x18, 0x1FC520);
    const auto parent = table.get(hf_fn_UnitSceneGraphParent, 0x500, 0x2047D0);
    const auto mesh = table.get(hf_fn_UnitMesh, 0x1B8, 0x200D20);
    const auto camera_count = table.get(hf_fn_UnitNumCameras, 0x6A0, 0x1FC3C0);
    if (!resolve || !node_count || !mesh_count || !world_pose)
        throw std::runtime_error("Missing required node getters");

    std::ofstream node_file, mesh_file, out;
    for (auto *f : {&node_file, &mesh_file, &out})
        f->exceptions(std::ios::failbit | std::ios::badbit);
    node_file.open(dir / "nodes.bin.tmp", std::ios::binary);
    mesh_file.open(dir / "meshes.bin.tmp", std::ios::binary);
    out.open(dir / "nodes.json.tmp", std::ios::binary);
    out.imbue(std::locale::classic());
    out << std::setprecision(std::numeric_limits<float>::max_digits10) << std::boolalpha;
    out << "{\"version\":1,\"build\":\"" << game_build << "\",\"camera_source\":\"MainWorld.last_render_pose\""
        << ",\"active_camera_verified\":false,\"camera_getter_available\":" << !!camera_count
        << ",\"back_buffer_size\":";
    uint32_t width{}, height{};
    if (back_buffer_size(mod, width, height)) out << '[' << width << ',' << height << ']';
    else out << "null";
    out << ",\"viewport_size_verified\":false,\"camera_units\":[";
    uint32_t skipped = 0, total = 0, worlds = 0, locals = 0, parents = 0, meshes = 0,
             direct_parents = 0, packed_parents = 0, static_bindings = 0,
             bindings = 0, masks = 0, camera_units = 0, camera_matches = 0;
    std::vector<NodeRecord> nodes;
    std::vector<MeshRecord> mesh_records;
    std::vector<const float *> poses;
    UnitGraph graph;
    for (const auto &u : s.units) {
        const auto unit = reinterpret_cast<uintptr_t>(resolve(u.id));
        if (!unit || (alive && !alive(u.id)) || !u.nodes || u.nodes > 65535 || u.meshes > 65535 ||
            total + u.nodes > max_slots || meshes + u.meshes > max_slots ||
            node_count(u.id) != u.nodes || mesh_count(u.id) != u.meshes) {
            ++skipped;
            continue;
        }
        nodes.resize(u.nodes);
        poses.resize(u.nodes);
        for (uint32_t i = 0; i < u.nodes; ++i) {
            auto &n = nodes[i];
            n = {u.id, i, -1, 0, {}, {}};
            const auto src = world_pose(u.id, i);
            poses[i] = nullptr;
            if (pose_data(api, src, n.world)) {
                poses[i] = src;
                n.flags |= world_ok;
                ++worlds;
            }
            if (local_pose && pose_data(api, local_pose(u.id, i), n.local)) {
                n.flags |= local_ok;
                ++locals;
            }
        }
        graph.load(api, unit, poses, parent != nullptr, mesh && u.meshes);
        if (parent) {
            const uint32_t root_raw = parent(u.id, 0);
            for (auto &n : nodes) {
                const auto raw = n.index ? parent(u.id, n.index) : root_raw;
                if (!resolve_parent(n, nodes, graph, raw, root_raw)) continue;
                n.flags |= parent_ok;
                ++parents;
                if (!n.index) continue;
                if (raw == static_cast<uint32_t>(n.parent)) ++direct_parents;
                else ++packed_parents;
            }
        }
        total += u.nodes;
        node_file.write(reinterpret_cast<const char *>(nodes.data()), nodes.size() * sizeof(NodeRecord));
        mesh_records.resize(u.meshes);
        for (uint32_t i = 0; i < u.meshes; ++i) {
            auto &m = mesh_records[i];
            m = {u.id, i, -1, 0, 0, 0};
            if (!mesh) continue;
            const auto p = reinterpret_cast<uintptr_t>(mesh(u.id, i));
            if (!p) continue;
            Binding b{};
            if (api->read(p + 0x90, &b, sizeof(b))) continue;
            uint32_t name = 0;
            if (b.graph) m.node = bound_node(api, b, unit, poses);
            else if (graph.static_binding(api, p, b.node, poses, name)) {
                m.node = b.node;
                ++static_bindings;
            }
            if (m.node < 0) continue;
            m.flags |= mesh_node_ok;
            ++bindings;
            uint8_t mask = 0;
            if (!b.graph || !api->read(p + 0xd0, &name, sizeof(name))) {
                m.name_key = name;
                m.flags |= mesh_name_read;
            }
            if (!api->read(p + 0xdc, &mask, sizeof(mask))) {
                m.visibility_raw = mask;
                m.flags |= mesh_mask_read;
                ++masks;
            }
        }
        meshes += u.meshes;
        if (u.meshes)
            mesh_file.write(reinterpret_cast<const char *>(mesh_records.data()), u.meshes * sizeof(MeshRecord));
        const auto count = camera_count ? camera_count(u.id) : 0;
        if (count) {
            if (camera_units++) out << ',';
            camera_matches += cameras(out, api, unit, u.id, count, poses, nodes, s);
        }
    }
    out << "],\"validated_camera_count\":" << camera_matches
        << ",\"source\":\"scene.json.units\",\"skipped_units\":" << skipped
        << ",\"nodes\":{\"file\":\"nodes.bin\",\"format\":\"<IIiI16f15f\",\"stride\":" << sizeof(NodeRecord)
        << ",\"fields\":[\"unit\",\"index\",\"parent\",\"flags\",\"world\",\"local\"]"
        << ",\"flags\":{\"world\":1,\"local\":2,\"parent\":4}"
        << ",\"local_layout\":\"rotation[9],position[3],scale[3]\",\"count\":" << total
        << ",\"world_valid\":" << worlds << ",\"local_valid\":" << locals << ",\"parent_valid\":" << parents
        << ",\"parent_index_verified\":" << direct_parents << ",\"parent_packed_verified\":" << packed_parents
        << "},\"meshes\":{\"file\":\"meshes.bin\",\"format\":\"<IIiIII\",\"stride\":" << sizeof(MeshRecord)
        << ",\"fields\":[\"unit\",\"index\",\"node\",\"flags\",\"name_key\",\"visibility_raw\"]"
        << ",\"flags\":{\"node_valid\":1,\"name_read\":2,\"mask_read\":4}"
        << ",\"name_offset\":\"0xd0\",\"visibility_offset\":\"0xdc\",\"visibility_semantics_verified\":false"
        << ",\"count\":" << meshes << ",\"node_valid\":" << bindings << ",\"mask_read\":" << masks
        << ",\"static_graph_bindings\":" << static_bindings << "}}\n";
    node_file.close();
    mesh_file.close();
    out.close();
    for (const auto name : {"nodes.bin", "meshes.bin", "nodes.json"})
        fs::rename(dir / (std::string(name) + ".tmp"), dir / name);
    api->log(mod, "Node capture world=%u local=%u parents=%u total=%u mesh_bindings=%u/%u masks=%u "
                  "camera_units=%u validated_cameras=%u skipped=%u",
             worlds, locals, parents, total, bindings, meshes, masks, camera_units, camera_matches, skipped);
}
} // namespace hd2snap
