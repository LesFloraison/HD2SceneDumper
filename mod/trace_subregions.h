// Optional validation for op 19 and op 43. Serialize checked ordinals only.
static void observe_subregions(const HfApi *api, uintptr_t level, const fs::path &output) {
    static uint64_t last = UINT64_MAX;
    try {
        const auto seed = read<uint32_t>(api, level + 0xf0);
        if (last == seed) return;
        const auto list = read<uintptr_t>(api, level + 0x2a8);
        const auto count = read<uint32_t>(api, list + 0x19b000);
        const auto cursor = read<uint32_t>(api, list + 0x19b004);
        if (!cursor || cursor > count || count > 256) return;
        uintptr_t merge = 0, diagram = 0, locations = 0, stamps = 0;
        bool completed = false;
        for (uint32_t i = 0; i < count; ++i) {
            const auto pass = list + i * 0x19b0;
            switch (read<uint32_t>(api, pass)) {
                case 7: diagram = pass; break;
                case 19: merge = pass; break;
                case 24: locations = pass; break;
                case 43: completed = i < cursor; break;
                case 49: stamps = pass; if (i < cursor) return; break;
            }
        }
        if (!completed || !diagram || !merge || !locations || !stamps) return;
        using voronoi_trace::Buffer;
        const Buffer cells(api, diagram, 0x20, 0x38, 0x110, 1024);
        const Buffer order(api, merge, 0x88, 0xa8, 8, 1024);
        const Buffer places(api, locations, 0x20, 0x30, 0x108, 4096);
        const Buffer entries(api, stamps, 0x68, 0x70, 0xe0, 32768);
        if (cells.count != order.count) return;
        std::ostringstream out;
        out.imbue(std::locale::classic());
        out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor
            << ",\"order\":[";
        for (uint32_t i = 0; i < order.count; ++i)
            out << (i ? "," : "") << cells.index(order.get<uintptr_t>(i, 0));
        auto number = [&out](float f) {
            if (!std::isfinite(f)) throw std::runtime_error("Invalid subregion value");
            out << ',' << f;
        };
        out << "],\"cells\":[";
        for (uint32_t i = 0; i < cells.count; ++i) {
            out << (i ? ",[" : "[") << places.index(cells.get<uintptr_t>(i, 0x98));
            for (unsigned j = 0xa0; j < 0xb8; j += 4) out << ',' << cells.get<uint32_t>(i, j);
            for (unsigned j = 0xfc; j < 0x10c; j += 4) number(cells.get<float>(i, j));
            const unsigned n = cells.get<uint32_t>(i, 0xf8);
            if (n > 8) return;
            for (unsigned j = 0; j < n; ++j)
                out << ',' << places.index(cells.get<uintptr_t>(i, 0xb8 + 8 * j));
            out << ']';
        }
        out << "],\"attributes\":[";
        for (uint32_t i = 0; i < entries.count; ++i) {
            out << (i ? ",[" : "[") << entries.get<uint32_t>(i, 0xd0)
                << ',' << unsigned(entries.get<uint8_t>(i, 0xcc))
                << ',' << entries.get<uint16_t>(i, 0xd4) << ',' << entries.get<uint32_t>(i, 0xd8);
            for (unsigned j : {0xc, 0xc0, 0xc4, 0xc8}) number(entries.get<float>(i, j));
            out << ']';
        }
        out << "]}\n";
        std::ofstream(output / "subregion_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
        last = seed;
    } catch (const std::exception &) {
        // An unavailable diagnostic must not interrupt the active pass.
    }
}
