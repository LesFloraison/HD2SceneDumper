// Development only. Explicitly requested, pre-mission, read-only file export.
// This code is never linked to the standalone generator.
static void export_generation_config(const HfApi *api, const fs::path &folder) {
    if (read<uint64_t>(api, run.base + 0xfbbf50) != 0x6c894810245c8948)
        throw std::runtime_error("Unsupported generation settings loader");
    const auto engine = read<uintptr_t>(api, run.base + 0x3326308);
    const auto files = read<uintptr_t>(api, engine + 0x170);
    const auto load = read<void* (*)(const char*, uint32_t*)>(api, files + 8);
    const auto release = read<void (*)(void*)>(api, files + 0x20);
    if (!load || !release) throw std::runtime_error("Missing file reader");
    fs::create_directory(folder);
    auto save_table = [&](const fs::path &destination, const char *name, uint32_t limit) {
        std::ofstream out(destination / name, std::ios::binary);
        uint32_t size = 0;
        auto data = load(name, &size);
        if (!data) throw std::runtime_error(std::string("Cannot read ") + name);
        const bool valid = size && size <= limit;
        if (valid) out.write(static_cast<const char*>(data), size);
        release(data);
        out.close();
        if (!valid || !out) throw std::runtime_error(std::string("Cannot export ") + name);
    };
    for (const auto name : {
        "generated_generation_settings.dl_bin", "generated_region_settings.dl_bin",
        "generated_planet_data.dl_bin", "generated_planet_types_settings.dl_bin",
        "generated_route_settings.dl_bin", "generated_zone_data.dl_bin",
        "generated_scenario_settings.dl_bin", "generated_planet_territory_graphs.dl_bin",
        "generated_planet_region_settings.dl_bin", "generated_planet_override_settings.dl_bin",
        "generated_location_groups.dl_bin", "generated_satellite_groups.dl_bin",
        "generated_stamp_settings.dl_bin", "dl_library.dl_typelib",
        "generated_sky_settings.dl_bin", "generated_weather_settings.dl_bin",
        "generated_weather_color_set_settings.dl_bin",
        "generated_environment_settings.dl_bin", "generated_solar_system_settings.dl_bin",
        "generated_layer_package_indirection_settings.dl_bin"
    }) {
        save_table(folder, name, 16u << 20);
    }
    if (run.tables_only) {
        // These have a different container layout from the generation LDLD tables.
        const auto extra = folder / "visibility";
        fs::create_directory(extra);
        for (const auto name : {"generated_entities.dl_bin", "generated_destruction_settings.dl_bin",
                                "generated_entity_deltas.dl_bin"}) {
            save_table(extra, name, 64u << 20);
        }
    }
    std::vector<char> sandy(0x4d000);
    if (api->read(run.base + 0x2a42000, sandy.data(), sandy.size()))
        throw std::runtime_error("Missing sandy scatter settings");
    std::ofstream(folder.parent_path() / "sandy.bin", std::ios::binary)
        .write(sandy.data(), sandy.size());
}

static void measure_stamps(const HfApi *api, uintptr_t pass, uint32_t seed,
                           uint32_t cursor, const fs::path &folder) {
    const voronoi_trace::Buffer buf(api, pass, 0x68, 0x70, 0xe0, 32768);
    std::ostringstream rows;
    rows.imbue(std::locale::classic());
    rows << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor
         << ",\"stamps\":[";
    for (uint32_t i = 0; i < buf.count; ++i) {
        rows << (i ? ",[\"" : "[\"") << std::hex << buf.get<uint64_t>(i, 0xa0) << std::dec << '"';
        for (unsigned j : {0, 4, 8, 0xb0, 0xb4, 0xb8, 0xbc, 0xc0}) {
            float x = buf.get<float>(i, j);
            if (!std::isfinite(x)) throw std::runtime_error("Invalid stamp value");
            rows << ',' << x;
        }
        rows << ']';
    }
    rows << "]}\n";
    std::ofstream(folder / "stamp_trace.jsonl", std::ios::binary | std::ios::app) << rows.str();
}

static void measure_roads(const HfApi *api, uintptr_t pass, uint32_t seed,
                          uint32_t cursor, const fs::path &folder) {
    const voronoi_trace::Buffer edges(api, pass, 0x30, 0x58, 0x48, 1621);
    const voronoi_trace::Buffer vertices(api, pass, 0x28, 0x48, 0x98, 975);
    const voronoi_trace::Buffer cells(api, pass, 0x20, 0x38, 0x110, 1024);
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor
        << ",\"roads\":[";
    for (uint32_t i = 0; i < edges.count; ++i) {
        out << (i ? ",[" : "[");
        for (unsigned j : {16, 24}) out << vertices.index(edges.get<uintptr_t>(i, j)) << ',';
        for (unsigned j : {32, 40}) out << cells.index(edges.get<uintptr_t>(i, j)) << ',';
        float width = edges.get<float>(i, 0x30);
        if (!std::isfinite(width)) throw std::runtime_error("Invalid width");
        out << width << ',' << unsigned(edges.get<uint8_t>(i, 0x34)) << ','
            << edges.get<uint16_t>(i, 0x44) << ']';
    }
    out << "],\"vertices\":[";
    for (uint32_t i = 0; i < vertices.count; ++i) {
        auto x = vertices.get<float>(i, 0), y = vertices.get<float>(i, 4);
        if (!std::isfinite(x) || !std::isfinite(y)) throw std::runtime_error("Invalid road vertex");
        out << (i ? ",[" : "[") << x << ',' << y << ']';
    }
    out << "]}\n";
    std::ofstream(folder / "road_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
}

// Numeric observations at pass boundaries. No game addresses are serialized.
static void observe_layout(const HfApi *api, uintptr_t level, const fs::path &folder) {
    static uint64_t previous = UINT64_MAX;
    try {
        const auto seed = read<uint32_t>(api, level + 0xf0);
        const auto list = read<uintptr_t>(api, level + 0x2a8);
        const auto count = read<uint32_t>(api, list + 0x19b000);
        const auto cursor = read<uint32_t>(api, list + 0x19b004);
        const auto key = (uint64_t(seed) << 32) | cursor;
        if (key == previous || !count || count > 256 || !cursor || cursor > count) return;
        previous = key;
        uintptr_t mission = 0, objectives = 0;
        std::ostringstream out;
        out.imbue(std::locale::classic());
        out << std::setprecision(9) << "{\"seed\":" << seed << ",\"progress\":" << cursor << ",\"states\":[";
        for (uint32_t i = 0; i < count; i++) {
            const auto pass = list + i * 0x19b0;
            const auto op = read<uint32_t>(api, pass);
            if (op == 21) mission = pass + 8;
            if (op == 22) objectives = pass + 8;
            if (op == 7 && cursor >= 27 && cursor <= 93) {
                try { measure_roads(api, pass, seed, cursor, folder); }
                catch (const std::exception &) {}
            }
            if (op == 49 && cursor >= 51 && cursor <= 104) {
                try { measure_stamps(api, pass, seed, cursor, folder); }
                catch (const std::exception &) {}
            }
            if (i < cursor) out << (i ? "," : "") << read<uint64_t>(api, pass + 0x1990);
        }
        out << ']';
        if (mission && objectives && cursor <= 61) {
            auto ptr = [&](uintptr_t p) { return read<uintptr_t>(api, p); };
            auto u32 = [&](uintptr_t p) { return read<uint32_t>(api, p); };
            auto number = [&](uintptr_t p) {
                auto v = read<float>(api, p);
                if (!std::isfinite(v)) throw std::runtime_error("Invalid sample");
                return v;
            };
            const auto ng = u32(ptr(mission + 8)), nm = u32(ptr(mission + 0x28));
            if (ng > 512 || nm > 8192) return;
            static bool checked_groups = false;
            if (!checked_groups && ng && cursor >= 13) {
                std::ostringstream rows;
                rows.imbue(std::locale::classic());
                rows << std::setprecision(9);
                for (unsigned i = 0; i < ng; ++i) {
                    const auto g = ptr(ptr(mission) + 8 * i);
                    const auto nc = u32(g + 0x30);
                    if (nc > 256) return;
                    for (unsigned j = 0; j < nc; ++j) {
                        const auto cat = ptr(g + 0x28) + j * 24;
                        const auto nv = u32(cat + 16);
                        if (nv > 2048) return;
                        for (unsigned k = 0; k < nv; ++k) {
                            const auto v = ptr(cat + 8) + k * 0x1c8;
                            rows << '[' << i << ',' << j << ',' << k << ",\"" << std::hex
                                 << read<uint64_t>(api, v+8) << std::dec << "\"," << u32(v+0xe8)
                                 << ',' << u32(v+0x60) << ',' << number(v+0x68) << ',' << number(v+0xd8)
                                 << ',' << u32(v+0x15c) << ',' << u32(v+0x160) << "]\n";
                        }
                    }
                }
                std::ofstream(folder / "group_trace.jsonl", std::ios::binary) << rows.str();
                checked_groups = true;
            }
            out << ",\"scale\":" << number(ptr(objectives) + 0xc);
            out << ",\"groups\":[";
            for (unsigned i = 0; i < ng; i++) {
                const auto g = ptr(ptr(mission) + 8 * i);
                out << (i ? "," : "") << u32(g);
            }
            out << "],\"candidates\":[";
            for (unsigned i = 0; i < nm; i++) {
                const auto c = ptr(mission + 0x18) + 16 * i;
                out << (i ? ",[" : "[") << read<uint16_t>(api,c) << ',' << read<uint16_t>(api,c+2)
                    << ',' << read<uint16_t>(api,c+4) << ',' << u32(c+8) << ',' << u32(c+12) << ']';
            }
            const auto n = u32(ptr(objectives + 0x108));
            if (n > 4096) return;
            out << "],\"boundary\":" << number(objectives + 0x138) << ",\"locations\":[";
            for (unsigned i = 0; i < n; i++) {
                const auto loc = ptr(objectives + 0xc0) + 0x108 * i;
                const auto g = ptr(loc);
                const auto group = g && u32(loc+8) == 0xadc32faa ? u32(g) : 0;
                auto flag = [&](unsigned offset) { return unsigned(read<uint8_t>(api, loc + offset)); };
                out << (i ? ",[" : "[") << group << ',' << flag(0xa1) << ',' << flag(0xa2)
                    << ',' << number(loc+0xa4) << ',' << number(loc+0xa8) << ',' << number(loc+0xac)
                    << ',' << flag(0xdc) << ',' << flag(0xf0) << ',' << read<uint16_t>(api,loc+0xb0);
                const auto s = ptr(loc + 0x98);
                if (s) out << ",\"" << std::hex << read<uint64_t>(api,s+0xa0) << std::dec << "\","
                           << number(s) << ',' << number(s+4) << ',' << number(s+8);
                out << ']';
            }
            out << "],\"connection_counts\":[";
            for (unsigned i = 0; i < n; i++) {
                const auto loc = ptr(objectives + 0xc0) + 0x108 * i;
                out << (i ? "," : "") << unsigned(read<uint8_t>(api, loc + 0xa0));
            }
            out << ']';
        }
        out << "}\n";
        std::ofstream(folder / "layout_trace.jsonl", std::ios::binary | std::ios::app) << out.str();
    } catch (const std::exception &) {
        // A transient unavailable buffer does not affect generation.
    }
}
