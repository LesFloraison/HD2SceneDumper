// Included inside hd2snap::generation. Optional, read-only cross-check for
// the two Voronoi site buffers in build 25480438. No pointers are persisted.
static void sample_sites(const HfApi *api, uintptr_t level, const fs::path &output,
                         bool routes, uint64_t &sampled_seed) {
    try {
        const auto seed = read<uint32_t>(api, level + 0xf0);
        if (sampled_seed == seed) return;
        const auto list = read<uintptr_t>(api, level + 0x2a8);
        const auto count = read<uint32_t>(api, list + 0x19b000);
        const auto cursor = read<uint32_t>(api, list + 0x19b004);
        if (!count || count > 256 || !cursor || cursor > count) return;
        uintptr_t pass = 0;
        bool finalized = false;
        for (uint32_t i = 0; i < cursor; ++i) {
            const auto p = list + 0x19b0 * i;
            const auto op = read<uint32_t>(api, p);
            if (op == (routes ? 7u : 0x25u)) pass = p;
            if (op == 0xa3 || op == 0xa4) finalized = true;
        }
        if (!pass || (routes && finalized)) return;
        // +C1A42C/+C1A501 initialize different buffers, counts and capacities.
        const auto n = read<uint32_t>(api, read<uintptr_t>(api, pass + (routes ? 0x38 : 0x48)));
        const auto capacity = read<uint32_t>(api, pass + (routes ? 0x40 : 0x50));
        const auto sites = read<uintptr_t>(api, pass + (routes ? 0x20 : 0x18));
        if (!sites || !n || n > capacity || capacity > (routes ? 0x400u : 0x1630u)) return;
        const size_t stride = routes ? 0x110 : 0x88;
        std::vector<uint8_t> bytes(stride * n);
        if (api->read(sites, bytes.data(), bytes.size())) return;
        const auto settings = read<uintptr_t>(api, read<uintptr_t>(api, level + 0x2d0) + 0x68);
        const auto spacing = read<float>(api, settings + (routes ? 4 : 0));
        const auto fraction = read<float>(api, settings + 0x0c);
        const auto world = read<float>(api, level + 0x1e0);
        const auto bounds = read<std::array<float, 3>>(api, level + 0x2d84);
        if (!std::isfinite(spacing) || !std::isfinite(fraction) || !std::isfinite(world) ||
            !std::all_of(bounds.begin(), bounds.end(), [](float v) { return std::isfinite(v); })) return;

        std::ostringstream out;
        out.imbue(std::locale::classic());
        out << std::setprecision(std::numeric_limits<float>::max_digits10) << std::boolalpha << '{';
        if (routes) {
            const auto type = read<uint8_t>(api, read<uintptr_t>(api, level + 0x2de0) + 0x1d);
            const auto mission = read<float>(api, level + 0x2d70);
            const auto margin = read<float>(api, settings + 0x48);
            const auto inner = read<float>(api, level + 0x2d74);
            if (!std::isfinite(mission) || !std::isfinite(margin) || !std::isfinite(inner)) return;
            out << "\"map_type\":" << unsigned(type) << ",\"mission_fraction\":" << mission
                << ",\"margin\":" << margin << ",\"inner_fraction\":" << inner
                << ",\"end_state\":" << read<uint64_t>(api, pass + 0x1990) << ',';
        }
        out << "\"seed\":" << seed << ",\"progress\":" << cursor << ",\"finalized\":" << finalized
            << ",\"world\":" << world << ",\"spacing\":" << spacing << ",\"fraction\":" << fraction
            << ",\"bounds\":[" << bounds[0] << ',' << bounds[1] << ',' << bounds[2] << "],\"sites\":[";
        for (uint32_t i = 0; i < n; ++i) {
            float xy[2];
            std::memcpy(xy, bytes.data() + i * stride, sizeof(xy));
            if (!std::isfinite(xy[0]) || !std::isfinite(xy[1])) return;
            out << (i ? "," : "") << '[' << xy[0] << ',' << xy[1] << ']';
        }
        out << "]}\n";
        const auto name = routes ? "route_trace.jsonl" : "grid_trace.jsonl";
        std::ofstream file(output / name, std::ios::binary | std::ios::app);
        file << out.str();
        file.close();
        if (file) sampled_seed = seed;
    } catch (const std::exception &) {
        // Missing or transient generation buffers must never abort a mission.
    }
}

static void observe_grid(const HfApi *api, uintptr_t level, const fs::path &output) {
    static uint64_t grid_seed = UINT64_MAX, route_seed = UINT64_MAX;
    if (!level) return;
    sample_sites(api, level, output, false, grid_seed);
    sample_sites(api, level, output, true, route_seed);
}
