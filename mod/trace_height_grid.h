// Optional game-thread diagnostic inside hd2snap::generation. Observe only
// completed CPU readbacks. No additional GPU submissions or generation calls.
static void observe_height_grid(const HfApi* api, uintptr_t level, const fs::path& output) {
    static uint64_t previous = UINT64_MAX;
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
                                std::to_string(index) + (op == 94 ? ".f32" : ".f16"));
    if (fs::exists(file)) return;
    auto texture = read<hd2_terrain::Texture>(api, address);
    const unsigned side = op == 94 ? 4096 : 1024;
    if (texture.width != side || texture.height != side) return;
    std::vector<uint8_t> pixels;
    if (!hd2_terrain::read_pixels(api, texture, op == 94 ? 4 : 2, pixels)) return;
    std::ofstream out(file, std::ios::binary);
    out.write(reinterpret_cast<const char*>(pixels.data()), pixels.size());
    if (!out) throw std::runtime_error("Could not save pre-merge height readback");
}
