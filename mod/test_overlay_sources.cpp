// File fixtures only. No running game, SDK, real profiles or log access.
#include "overlay_sources.h"
#include <cassert>
#include <fstream>
#include <iostream>
#include <vector>

namespace {
namespace fs = std::filesystem;
void write(const fs::path &path, const std::string &bytes, uint64_t stamp = 0) {
    std::ofstream out(path, std::ios::binary | (stamp ? std::ios::trunc : std::ios::app));
    out << bytes;
    out.close();
    assert(out);
    if (stamp) {
        auto handle = CreateFileW(path.c_str(), FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                  nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        assert(handle != INVALID_HANDLE_VALUE);
        FILETIME time{DWORD(stamp), DWORD(stamp >> 32)};
        const auto ok = SetFileTime(handle, &time, nullptr, nullptr);
        CloseHandle(handle);
        assert(ok);
    }
}

const char *creation = R"({"operations":[{"id":2, "missions":[{"id":123,"index":0}],
    "seed":-1646458410, "race":3, "planetIndex":111, "warId":801, "operationSettingsId":2807074392,
    "difficulty":7, "placementNodeIndex":27}]})";
const char *mission = R"({"participants":["text, ]}","\"operationId\":42"],
    "operationId":2,"planetIndex":111,"warId":801,"missionIndex":2,"territoryIndex":69,"regionIndex":-1})";
}

int main() {
    FILETIME clock{};
    GetSystemTimeAsFileTime(&clock);
    const auto t = hd2_sources::detail::timestamp(clock) + 10000000;
    const auto root = fs::temp_directory_path() / ("hd2-overlay-test-" + std::to_string(t));
    if (!fs::create_directory(root)) return 1;
    const auto run = root / "logs" / "sessions" / "fixture";
    const auto logs = root / "userdata" / "logs";
    const auto bodies = run / "backend" / "mission-bodies";
    fs::create_directories(logs);
    hd2_sources::Sources input;
    std::vector<std::string> lines;
    auto poll = [&](uint64_t time) {
        input.poll(time, [&](const std::string &s) { lines.push_back(s); });
    };
    poll(0);
    write(logs / "console_old.txt", "stale\n", 1);
    input.init(run);
    poll(0);
    assert(lines.empty() && !input.console_found && !input.create.serial && !input.start.serial);

    const auto file = logs / "console_2026-12-16-a.txt";
    write(file, "first\r\nnext", t);
    poll(100);
    assert(!input.console_found);
    poll(500);
    assert(input.console_found && lines.size() == 1 && lines.back() == "first");
    write(file, " line\nthird\r");
    poll(550);
    assert(lines.size() == 1);
    poll(600);
    assert(lines.size() == 2 && lines.back() == "next line");
    write(file, "\npartial");
    poll(700);
    assert(lines.size() == 3 && lines.back() == "third");
    write(file, "after\n", t);
    poll(800);
    assert(lines.size() == 4 && lines.back() == "after");
    write(file, std::string(17000, 'x') + "\nsmall\n");
    poll(900);
    assert(lines.size() == 4);
    poll(1000);
    assert(lines.size() == 5 && lines.back() == "small");

    fs::create_directories(bodies);
    const auto create = bodies / "235959000-Operation_Create.json";
    const auto start = bodies / "000001000-Operation_Mission_Start.json";
    write(create, R"({"operations":[)", t + 1);
    poll(1400);
    assert(!input.create.serial);
    write(create, std::string("\xef\xbb\xbf") + creation + "\r\n", t + 1);
    write(start, std::string(mission).substr(0, std::string(mission).size() - 1), t + 2);
    poll(1800);
    assert(input.create.serial == 1 && !input.start.serial);
    assert(input.create.seed == -1646458410 && input.create.settings == 2807074392u);
    assert(input.create.operation_id == 2 && input.create.node == 27 && input.create.difficulty == 7);
    write(start, "}");
    poll(2200);
    assert(input.start.serial == 2 && input.start.operation_id == 2 && input.start.territory == 69 &&
           input.start.index == 2 && input.start.region == -1);
    write(logs / "console_2026-12-16-b.txt", "rotated\n", t + 3);
    poll(2600);
    assert(lines.size() == 6 && lines.back() == "rotated");
    assert(input.start.serial == 2 && input.create.serial == 1);

    // UTC midnight: creation order, not the HHmmssfff suffix, selects the latest.
    write(bodies / "000002000-Operation_Create.json", creation, t + 4);
    poll(3000);
    assert(input.create.serial == 3 && !input.start.serial);
    poll(3400);
    assert(!input.start.serial);
    write(bodies / "000003000-Operation_Mission_Start.json", mission, t + 5);
    poll(3800);
    assert(input.start.serial == 4);
    write(logs / "console_2026-12-16-b.txt", "replacement\n", t + 3);
    poll(3900);
    poll(4000);
    assert(lines.size() == 7 && lines.back() == "replacement");
    write(bodies / "000004000-Operation_Create.json", R"({"operations":[{},{}]})", t + 6);
    write(bodies / "000005000-Operation_Mission_Start.json", mission, t + 7);
    poll(4200);
    assert(!input.create.serial && input.start.serial == 5 && input.start.territory == 69);
    const auto sandbox = root / "logs" / "sessions" / "next" / "game";
    fs::create_directories(sandbox / "userdata" / "logs");
    write(sandbox / "userdata" / "logs" / "console_test.txt", "new run\n", t + 6);
    input.init(sandbox);
    poll(0);
    assert(lines.size() == 8 && lines.back() == "new run");
    assert(!input.start.serial && !input.create.serial);
    fs::remove_all(root);
    std::cout << "Overlay sources OK\n";
}
