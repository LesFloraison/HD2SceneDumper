// Optional game-thread diagnostic inside hd2snap::generation. Observe only
// completed CPU readbacks. No additional GPU submissions or generation calls.
static void record_height_edges(const HfApi* api, uintptr_t pass, const fs::path& file) {
    using voronoi_trace::Buffer;
    const Buffer cells(api, pass, 0xb8, 0xd0, 0x90, 0x33a8);
    const Buffer vertices(api, pass, 0xb0, 0xc0, 0x90, 0x665d);
    // Cell links are ordered. Edge XY endpoints at +0x20 can differ from
    // the shared vertex at +0x80. Keep both, identified only by ordinal.
    struct Edge {
        uintptr_t endpoints[2], neighbors[2];
        float xy[4];
    };
    std::unordered_map<uintptr_t, size_t> index;
    std::vector<Edge> records;
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"cells\":[";
    for (uint32_t i = 0; i < cells.count; ++i) {
        out << (i ? ",[" : "[");
        for (size_t j = 0; j < 16; ++j) {
            const auto link = cells.get<uintptr_t>(i, j * 8);
            if (!link) break;
            const auto result = index.emplace(link, records.size());
            if (result.second) {
                if (records.size() >= 65536) return;
                records.push_back(read<Edge>(api, link));
            }
            if (j) out << ',';
            out << result.first->second;
        }
        out << ']';
    }
    out << "],\"edges\":[";
    for (size_t i = 0; i < records.size(); ++i) {
        const auto& edge = records[i];
        out << (i ? ",[" : "[") << vertices.index(edge.endpoints[0]) << ','
            << vertices.index(edge.endpoints[1]);
        for (float value : edge.xy) {
            if (!std::isfinite(value)) return;
            out << ',' << value;
        }
        out << ']';
    }
    out << "]}\n";
    std::ofstream(file, std::ios::binary) << out.str();
}

static void record_grid_values(const HfApi* api, uintptr_t pass, const fs::path& file) {
    // +F49A4D and +F49A51 use parallel scalar and flag arrays, both indexed
    // by the regular op 37 graph. Read only the validated normal-map size.
    if (read<uint32_t>(api, read<uintptr_t>(api, pass + 0xa0)) != 5680) return;
    std::vector<float> values(5849);
    std::vector<uint16_t> flags(5849);
    if (api->read(read<uintptr_t>(api, pass + 0x20), values.data(), values.size()*sizeof(float)) ||
        api->read(read<uintptr_t>(api, pass + 0x38), flags.data(), flags.size()*sizeof(uint16_t))) return;
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << '[';
    for (size_t i = 0; i < values.size(); ++i) {
        if (!std::isfinite(values[i])) return;
        out << (i ? ",[" : "[") << values[i] << ',' << flags[i] << ']';
    }
    out << "]\n";
    std::ofstream(file, std::ios::binary) << out.str();
}

static void observe_height_grid(const HfApi* api, uintptr_t level, const fs::path& output) {
    static uint64_t previous = UINT64_MAX;
    static uint64_t mesh = UINT64_MAX;
    static uint64_t grid = UINT64_MAX;
    const auto seed = read<uint32_t>(api, level + 0xf0);
    const auto list = read<uintptr_t>(api, level + 0x2a8);
    const auto count = read<uint32_t>(api, list + 0x19b000);
    const auto cursor = read<uint32_t>(api, list + 0x19b004);
    const uint64_t key = (uint64_t(seed) << 32) | cursor;
    if (key == previous || !cursor || cursor > count || count > 256) return;
    previous = key;
    uintptr_t address = 0;
    uint32_t op = 0, index = 0;
    for (uint32_t i = 0; i < cursor; ++i) {
        const auto pass = list + i * 0x19b0;
        const auto code = read<uint32_t>(api, pass);
        if (code == 4 && mesh != seed) {
            mesh = seed;
            try {
                record_height_edges(api, pass, output / ("height_edges_" + std::to_string(seed) + ".json"));
            } catch (const std::exception&) {}
        }
        if (code == 60 && grid != seed) {
            grid = seed;
            try {
                record_grid_values(api, pass, output / ("height_grid_" + std::to_string(seed) + ".json"));
            } catch (const std::exception&) {}
        }
        if (code == 99) return;
        if (code == 91 || code == 93) address = 0;
        if (code == 92 || code == 94) {
            // +F538E9 writes eight 24-byte descriptors starting at slot 0.
            // +F53C18 writes the full-resolution descriptor in slot 8.
            const auto table = read<uintptr_t>(api, pass + (code == 92 ? 0x20 : 0x38));
            if (!table) return;
            address = table + (code == 92 ? 0 : 0xc0);
            index = i;
            op = code;
        }
    }
    if (!address) return;
    const auto file = output / ("height_" + std::to_string(seed) + "_pass_" +
                                std::to_string(index) + ".f32");
    if (fs::exists(file)) return;
    auto texture = read<hd2_terrain::Texture>(api, address);
    const unsigned side = op == 94 ? 4096 : 1024;
    if (texture.width != side || texture.height != side) return;
    std::vector<uint8_t> pixels;
    if (!hd2_terrain::read_pixels(api, texture, 4, pixels)) return;
    std::ofstream out(file, std::ios::binary);
    out.write(reinterpret_cast<const char*>(pixels.data()), pixels.size());
    if (!out) throw std::runtime_error("Could not save pre-merge height readback");
}
