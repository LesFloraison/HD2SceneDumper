// Optional game-thread diagnostic, included inside hd2snap::generation.
// Extract numeric fields only. Convert every graph link to a checked ordinal.
namespace voronoi_trace {
struct Buffer {
    uintptr_t base;
    size_t stride;
    uint32_t count;
    std::vector<uint8_t> bytes;

    Buffer(const HfApi *api, uintptr_t pass, unsigned data_offset, unsigned count_offset,
           size_t size, unsigned limit)
        : base(read<uintptr_t>(api, pass + data_offset)), stride(size),
          count(read<uint32_t>(api, read<uintptr_t>(api, pass + count_offset))) {
        if (!base || !count || count > limit || count > read<uint32_t>(api, pass + count_offset + 8))
            throw std::runtime_error("Invalid Voronoi buffer");
        bytes.resize(count * stride);
        if (api->read(base, bytes.data(), bytes.size())) throw std::runtime_error("Missing Voronoi buffer");
    }

    template<class T> T get(uint32_t row, size_t offset) const {
        T value;
        std::memcpy(&value, bytes.data() + row * stride + offset, sizeof(value));
        return value;
    }

    int index(uintptr_t p) const {
        if (!p) return -1;
        if (p < base || p - base >= bytes.size() || (p - base) % stride)
            throw std::runtime_error("Invalid Voronoi link");
        return int((p - base) / stride);
    }
};

static void snapshot(const HfApi *api, uintptr_t pass, uint32_t seed, uint32_t cursor,
                     const fs::path &output, bool routes) {
    const Buffer cells(api, pass, routes ? 0x20 : 0x18, routes ? 0x38 : 0x48,
                       routes ? 0x110 : 0x88, routes ? 1024 : 5680);
    const Buffer vertices(api, pass, routes ? 0x28 : 0x08, routes ? 0x48 : 0x28,
                          routes ? 0x98 : 0x48, routes ? 975 : 5849);
    const Buffer edges(api, pass, routes ? 0x30 : 0x10, routes ? 0x58 : 0x38,
                       routes ? 0x48 : 0x30, routes ? 1621 : 11528);
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(std::numeric_limits<float>::max_digits10)
        << "{\"seed\":" << seed << ",\"progress\":" << cursor;
    auto points = [&](const Buffer &buf, size_t offset, size_t limit) {
        for (uint32_t i = 0; i < buf.count; ++i) {
            const auto x = buf.get<float>(i, 0), y = buf.get<float>(i, 4);
            if (!std::isfinite(x) || !std::isfinite(y)) throw std::runtime_error("Nonfinite site");
            out << (i ? ",[" : "[") << x << ',' << y;
            for (size_t j = 0; j < limit; ++j) {
                const int link = edges.index(buf.get<uintptr_t>(i, offset + j * 8));
                if (link < 0) break;
                out << ',' << link;
            }
            out << ']';
        }
    };
    out << ",\"cells\":[";
    points(cells, 8, 16);
    out << "],\"vertices\":[";
    points(vertices, routes ? 16 : 8, routes ? 16 : 8);
    out << "],\"edges\":[";
    const size_t endpoint = routes ? 16 : 0;
    for (uint32_t i = 0; i < edges.count; ++i) {
        out << (i ? ",[" : "[") << vertices.index(edges.get<uintptr_t>(i, endpoint)) << ','
            << vertices.index(edges.get<uintptr_t>(i, endpoint + 8)) << ','
            << cells.index(edges.get<uintptr_t>(i, 32)) << ',' << cells.index(edges.get<uintptr_t>(i, 40));
        for (size_t j = 0; j < 4; ++j) {
            const auto x = edges.get<float>(i, 16 - endpoint + j * 4);
            if (!std::isfinite(x)) throw std::runtime_error("Nonfinite edge");
            out << ',' << x;
        }
        out << ']';
    }
    out << "]}\n";
    const auto name = routes ? "route_voronoi.jsonl" : "grid_voronoi.jsonl";
    std::ofstream file(output / name, std::ios::binary | std::ios::app);
    file << out.str();
    file.close();
    if (!file) throw std::runtime_error("Could not write Voronoi trace");
}

static void record_regions(const HfApi *api, uintptr_t level, const fs::path &output,
                           uint32_t seed, uint32_t cursor, uintptr_t init, uintptr_t paint,
                           uintptr_t basic, bool settings, bool owners, bool noise) {
    const Buffer cells(api, init, 8, 0x18, 0x110, 1024);
    const Buffer regions(api, init, 0x10, 0x28, 0x20, 1024);
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor;
    if (settings) {
        const auto r = read<uintptr_t>(api, level + 0x2dd0);
        out << ",\"settings\":[" << read<uint32_t>(api, r);
        for (unsigned offset : {0xc, 0x10, 0x14, 0x18, 0x1c, 0x20, 0x28, 0x2c, 0x30, 0x34}) {
            const float v = read<float>(api, r + offset);
            if (!std::isfinite(v)) throw std::runtime_error("Invalid region settings");
            out << ',' << v;
        }
        out << ',' << unsigned(read<uint8_t>(api, r + 0x684)) << ']';
    }
    out << ",\"regions\":[";
    for (uint32_t i = 0; i < regions.count; ++i) {
        const int link = cells.index(regions.get<uintptr_t>(i, 0x18));
        out << (i ? ",[" : "[") << regions.get<uint32_t>(i, 0) << ','
            << regions.get<int32_t>(i, 4) << ',' << regions.get<int32_t>(i, 8)
            << ',' << regions.get<int32_t>(i, 12) << ',' << link;
        if (link >= 0) {
            for (size_t j = 0x88; j < 0x98; j += 4) {
                const float v = cells.get<float>(link, j);
                if (!std::isfinite(v)) throw std::runtime_error("Invalid region bounds");
                out << ',' << v;
            }
            if (cursor >= 67)
                for (size_t j = 0xa0; j < 0xb0; j += 4) out << ',' << cells.get<uint32_t>(link, j);
        }
        out << ']';
    }
    out << ']';
    if (owners) {
        const Buffer indices(api, paint, 0x50, 0x58, 2, 5849);
        out << ",\"owners\":[";
        for (uint32_t i = 0; i < indices.count; ++i) out << (i ? "," : "") << indices.get<uint16_t>(i, 0);
        out << ']';
    }
    if (noise) {
        const Buffer values(api, basic, 0x60, 0x88, 4, 5849);
        out << ",\"noise\":[";
        for (uint32_t i = 0; i < values.count; ++i) {
            const float v = values.get<float>(i, 0);
            if (!std::isfinite(v)) throw std::runtime_error("Invalid noise value");
            out << (i ? "," : "") << v;
        }
        out << "],\"specials\":[";
        const auto types = read<uintptr_t>(api, basic + 0x18);
        for (unsigned i = 0; i < 32; ++i) out << (i ? "," : "") << unsigned(read<uint8_t>(api, types+i));
        out << ']';
    }
    out << "}\n";
    std::ofstream(output / "region_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
}

static void record_heights(const HfApi *api, const fs::path &output, uint32_t seed,
                           uint32_t cursor, uintptr_t pass) {
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor;
    for (bool cells : {false, true}) {
        const Buffer rows(api, pass, cells ? 0xb8 : 0xb0, cells ? 0xd0 : 0xc0, 0x90,
                          cells ? 0x33a8 : 0x665d);
        out << (cells ? ",\"cells\":[" : ",\"vertices\":[");
        for (uint32_t i = 0; i < rows.count; ++i) {
            const float x = rows.get<float>(i, 0x80), y = rows.get<float>(i, 0x84);
            if (!std::isfinite(x) || !std::isfinite(y)) throw std::runtime_error("Invalid height point");
            out << (i ? ",[" : "[") << x << ',' << y << ',' << rows.get<uint32_t>(i, 0x88)
                << ',' << rows.get<uint32_t>(i, 0x8c) << ']';
        }
        out << ']';
    }
    out << "}\n";
    std::ofstream(output / "height_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
}

static void record_clusters(const HfApi *api, const fs::path &output, uint32_t seed,
                            uint32_t cursor, uintptr_t pass) {
    const Buffer locations(api, pass, 0x20, 0x30, 0x108, 4096);
    const Buffer groups(api, pass, 0x28, 0x40, 0xe0, 256);
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor
        << ",\"clusters\":[";
    for (uint32_t i = 0; i < groups.count; ++i) {
        const auto count = groups.get<uint32_t>(i, 0xd0);
        const auto x = groups.get<float>(i, 0), y = groups.get<float>(i, 4);
        const auto radius = groups.get<float>(i, 0xd4);
        if (count > 24 || !std::isfinite(x) || !std::isfinite(y) || !std::isfinite(radius))
            throw std::runtime_error("Invalid location cluster");
        out << (i ? ",[" : "[") << x << ',' << y << ',' << radius << ','
            << unsigned(groups.get<uint8_t>(i, 0xd8));
        for (uint32_t j = 0; j < count; ++j)
            out << ',' << locations.index(groups.get<uintptr_t>(i, 0x10 + 8 * j));
        out << ']';
    }
    out << "]}\n";
    std::ofstream(output / "cluster_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
}

static void record_segments(const HfApi *api, const fs::path &output, uint32_t seed,
                            uint32_t cursor, uintptr_t pass) {
    const Buffer edges(api, pass, 0x40, 0x68, 0x48, 1621);
    const Buffer points(api, pass, 0x48, 0x78, 0x08, 131072);
    const Buffer cells(api, pass, 0x50, 0x88, 0x110, 1024);
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor
        << ",\"segments\":[";
    for (uint32_t i = 0; i < edges.count; ++i) {
        out << (i ? ",[" : "[") << unsigned(edges.get<uint8_t>(i, 0x34))
            << ',' << edges.get<uint16_t>(i, 0x44);
        const auto end = edges.get<uint32_t>(i, 0x3c);
        if (end > points.count) throw std::runtime_error("Invalid route segment span");
        for (uint32_t j = edges.get<uint32_t>(i, 0x38); j < end; ++j) {
            const float x = points.get<float>(j, 0), y = points.get<float>(j, 4);
            if (!std::isfinite(x) || !std::isfinite(y)) throw std::runtime_error("Invalid route segment");
            out << ',' << x << ',' << y;
        }
        out << ']';
    }
    out << "],\"merged\":[";
    for (uint32_t i = 0; i < cells.count; ++i)
        out << (i ? ",[" : "[") << cells.get<uint32_t>(i, 0xb0)
            << ',' << cells.get<uint32_t>(i, 0xb4) << ']';
    out << "]}\n";
    std::ofstream(output / "segment_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
}

static void observe_regions(const HfApi *api, uintptr_t level, const fs::path &output) {
    static uint64_t previous = UINT64_MAX, settings = UINT64_MAX, noise = UINT64_MAX;
    static uintptr_t painted = 0;
    static uint64_t mesh = UINT64_MAX, heights = UINT64_MAX, segments = UINT64_MAX;
    const auto seed = read<uint32_t>(api, level + 0xf0);
    const auto list = read<uintptr_t>(api, level + 0x2a8);
    const auto count = read<uint32_t>(api, list + 0x19b000);
    const auto cursor = read<uint32_t>(api, list + 0x19b004);
    const auto key = (uint64_t(seed) << 32) | cursor;
    if (key == previous || cursor < 9 || cursor > 84 || cursor > count || count > 256) return;
    previous = key;
    uintptr_t init = 0, paint = 0, basic = 0, height = 0;
    bool geometry = false, complete = false;
    for (uint32_t i = 0; i < count; ++i) {
        const auto pass = list + i * 0x19b0;
        const auto op = read<uint32_t>(api, pass);
        if (op == 4) { height = pass; complete = i < cursor; }
        if (i >= cursor) continue;
        if (op == 117) init = pass;
        if (op == 121) paint = pass;
        if (op == 116) basic = pass;
        if (op == 3) geometry = true;
        if (op == 14 && segments != seed) {
            try {
                record_segments(api, output, seed, cursor, pass);
                segments = seed;
            } catch (const std::exception &) {}
        }
        if (op == 24 && cursor < 29) {
            try {
                record_clusters(api, output, seed, cursor, pass);
            } catch (const std::exception &) {}
        }
    }
    if (!init || !paint) return;
    const bool want_mesh = height && geometry && (complete ? heights : mesh) != seed;
    if (want_mesh) {
        try {
            record_heights(api, output, seed, cursor, height);
            (complete ? heights : mesh) = seed;
        } catch (const std::exception &) {}
    }
    const bool want_noise = basic && noise != seed;
    const bool want_owners = settings != seed || painted != paint;
    if (!want_mesh && !want_owners && !want_noise && !(cursor >= 21 && cursor <= 28)
        && !(cursor >= 34 && cursor <= 66)) return;
    try {
        record_regions(api, level, output, seed, cursor, init, paint, basic, settings != seed,
                       want_owners, want_noise);
        settings = seed;
        painted = paint;
        if (want_noise) noise = seed;
    } catch (const std::exception &) {
        record_regions(api, level, output, seed, cursor, init, paint, basic, false, false, false);
    }
}
} // namespace voronoi_trace

static void observe_voronoi(const HfApi *api, uintptr_t level, const fs::path &output) {
    static uint64_t grid_seed = UINT64_MAX, route_seed = UINT64_MAX;
    if (!level) return;
    try {
        voronoi_trace::observe_regions(api, level, output);
    } catch (const std::exception &) {}
    try {
        const auto seed = read<uint32_t>(api, level + 0xf0);
        if (grid_seed == seed && route_seed == seed) return;
        const auto list = read<uintptr_t>(api, level + 0x2a8);
        const auto count = read<uint32_t>(api, list + 0x19b000);
        const auto cursor = read<uint32_t>(api, list + 0x19b004);
        if (!cursor || cursor > count || count > 256) return;
        uintptr_t grid = 0, routes = 0;
        bool sorted = false;
        for (uint32_t i = 0; i < cursor; ++i) {
            const auto pass = list + 0x19b0 * i;
            const auto op = read<uint32_t>(api, pass);
            if (op == 0x25) grid = pass;
            if (op == 7) routes = pass;
            if (op == 18) sorted = true;
            if (op == 0xa3 || op == 0xa4) return;
        }
        if (routes && sorted && route_seed != seed) {
            voronoi_trace::snapshot(api, routes, seed, cursor, output, true);
            route_seed = seed;
        }
        if (grid && grid_seed != seed) {
            voronoi_trace::snapshot(api, grid, seed, cursor, output, false);
            grid_seed = seed;
        }
    } catch (const std::exception &) {
        // Optional diagnostics never interrupt generation.
    }
}
