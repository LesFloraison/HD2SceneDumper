#pragma once
// Read-only game-thread inputs for the overlay. The session's engine-logs/
// is an exit-time copy. Only the live userdata/logs console can follow play.
#include <windows.h>
#include <charconv>
#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>

namespace hd2_sources {
namespace fs = std::filesystem;

struct Operation {
    uint64_t serial = 0;
    int32_t operation_id = -1, planet = -1, war = -1;
};
struct Create : Operation {
    int32_t seed = 0, difficulty = -1, node = -1, race = -1;
    uint32_t settings = 0;
};
struct Start : Operation {
    int32_t index = -1, territory = -1, region = -1;
};

namespace detail {
inline uint64_t timestamp(FILETIME t) {
    return (uint64_t(t.dwHighDateTime) << 32) | t.dwLowDateTime;
}

struct File {
    HANDLE handle;
    explicit File(const fs::path &path)
        : handle(CreateFileW(path.c_str(), GENERIC_READ,
                             FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                             nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr)) {}
    ~File() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    File(const File &) = delete;
    File &operator=(const File &) = delete;
};

// Request bodies are small UTF-8 JSON files written directly by HellForge.
// Walk only their top-level integer fields, skipping strings and nested
// objects (including participants). Never save a raw request or participant IDs.
inline std::string_view trim(std::string_view s) {
    constexpr auto space = " \t\r\n";
    const auto first = s.find_first_not_of(space);
    if (first == s.npos) return {};
    return s.substr(first, s.find_last_not_of(space) - first + 1);
}

// Return one complete JSON value up to the next comma at this depth.
inline std::string_view value(std::string_view &rest) {
    unsigned depth = 0;
    bool quoted = false;
    size_t n = 0;
    for (; n < rest.size(); ++n) {
        const char c = rest[n];
        if (quoted && c == '\\') ++n;
        else if (c == '"') quoted = !quoted;
        else if (!quoted) {
            if (c == '{' || c == '[') ++depth;
            else if (c == '}' || c == ']') {
                if (!depth) return {};
                --depth;
            } else if (c == ',' && !depth) break;
        }
    }
    if (quoted || depth) return {};
    const auto result = trim(rest.substr(0, n));
    rest = n < rest.size() ? trim(rest.substr(n + 1)) : std::string_view{};
    return result;
}

inline std::string_view field(std::string_view object, std::string_view name) {
    if (object.size() < 2 || object.front() != '{' || object.back() != '}') return {};
    auto rest = trim(object.substr(1, object.size() - 2));
    while (!rest.empty() && rest.front() == '"') {
        const auto end = rest.find('"', 1);
        if (end == rest.npos) return {};
        const auto key = rest.substr(1, end - 1);
        rest = trim(rest.substr(end + 1));
        if (rest.empty() || rest.front() != ':') return {};
        rest.remove_prefix(1);
        const auto item = value(rest);
        if (item.empty() || key == name) return item;
    }
    return {};
}

template<class T>
inline bool number(std::string_view json, const char *name, T &out) {
    const auto s = field(json, name);
    if (s.empty()) return false;
    const auto end = s.data() + s.size();
    const auto parsed = std::from_chars(s.data(), end, out);
    return parsed.ec == std::errc{} && parsed.ptr == end;
}

inline bool parse(std::string_view json, Create &c) {
    auto entries = field(json, "operations");
    if (entries.size() < 2 || entries.front() != '[' || entries.back() != ']') return false;
    entries = entries.substr(1, entries.size() - 2);
    const auto op = value(entries);
    // A multi-operation batch has no unambiguous selected row at Create time.
    return entries.empty() && number(op, "id", c.operation_id) && number(op, "planetIndex", c.planet)
        && number(op, "warId", c.war) && number(op, "seed", c.seed)
        && number(op, "difficulty", c.difficulty) && number(op, "race", c.race)
        && number(op, "operationSettingsId", c.settings) && number(op, "placementNodeIndex", c.node);
}
inline bool parse(std::string_view json, Start &s) {
    return number(json, "operationId", s.operation_id) && number(json, "planetIndex", s.planet)
        && number(json, "warId", s.war) && number(json, "missionIndex", s.index)
        && number(json, "territoryIndex", s.territory) && number(json, "regionIndex", s.region);
}

struct Candidate {
    fs::path path;
    uint64_t created = 0;
    void consider(const fs::path &dir, const WIN32_FIND_DATAW &info) {
        const auto time = timestamp(info.ftCreationTime);
        if (time > created || (time == created && path.filename().native() < info.cFileName)) {
            created = time;
            path = dir / info.cFileName;
        }
    }
};

template<class F>
inline void files(const fs::path &pattern, F each) {
    WIN32_FIND_DATAW info{};
    const auto handle = FindFirstFileExW(pattern.c_str(), FindExInfoBasic, &info,
                                         FindExSearchNameMatch, nullptr, 0);
    if (handle == INVALID_HANDLE_VALUE) return;
    struct Close { HANDLE h; ~Close() { FindClose(h); } } close{handle};
    do {
        if (!(info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) each(info);
    } while (FindNextFileW(handle, &info));
}

template<class T>
inline bool request(const Candidate &file, T &out) {
    File input(file.path);
    char bytes[8192];
    DWORD count = 0;
    if (input.handle == INVALID_HANDLE_VALUE ||
        !ReadFile(input.handle, bytes, sizeof bytes, &count, nullptr) || count == sizeof bytes) return false;
    std::string_view text(bytes, count);
    if (text.substr(0, 3) == "\xef\xbb\xbf") text.remove_prefix(3);
    text = trim(text);
    auto rest = text;
    return !text.empty() && value(rest) == text && parse(text, out);
}
} // namespace detail

class Sources {
    fs::path logs_, bodies_, console_;
    uint64_t process_start_ = 0, next_read_ = 0, next_find_ = 0, next_body_ = 0;
    uint64_t serial_ = 0, create_time_ = 0, start_time_ = 0;
    uint64_t offset_ = 0, file_id_ = 0;
    std::string partial_, tail_;
    bool skip_ = false;

    void rewind_console() {
        console_has_data = false;
        offset_ = 0;
        tail_.clear();
        partial_.clear();
        skip_ = false;
    }

    void find_console() {
        detail::Candidate latest;
        detail::files(logs_ / L"console_*.txt", [&](const WIN32_FIND_DATAW &info) {
            if (detail::timestamp(info.ftCreationTime) >= process_start_) latest.consider(logs_, info);
        });
        if (console_ != latest.path) {
            console_ = latest.path;
            rewind_console();
            console_found = false;
        }
    }

    void requests() {
        detail::Candidate creation, mission;
        detail::files(bodies_ / L"*-Operation_*.json", [&](const WIN32_FIND_DATAW &info) {
            const std::wstring_view name(info.cFileName);
            if (name.find_first_not_of(L"0123456789") != 9) return;
            const auto suffix = name.substr(9);
            if (suffix == L"-Operation_Create.json") creation.consider(bodies_, info);
            if (suffix == L"-Operation_Mission_Start.json") mission.consider(bodies_, info);
        });
        if (creation.created > create_time_) {
            Create c;
            const bool valid = detail::request(creation, c);
            if (!valid && mission.created <= creation.created) return; // retry incomplete writes
            create_time_ = creation.created;
            if (create_time_ > start_time_) {
                // A later Start remains useful even if this Create is an
                // unsupported batch or the file could not be read.
                if (valid) c.serial = ++serial_;
                create = c;
                start = {};
            }
        }
        if (mission.created > start_time_ && mission.created >= create_time_) {
            Start s;
            if (!detail::request(mission, s)) return;
            start_time_ = mission.created;
            if (s.operation_id != create.operation_id || s.planet != create.planet || s.war != create.war)
                create = {};
            s.serial = ++serial_;
            start = s;
        }
    }

    template<class F> void read_lines(F &callback) {
        detail::File file(console_);
        BY_HANDLE_FILE_INFORMATION info{};
        console_found = file.handle != INVALID_HANDLE_VALUE && GetFileInformationByHandle(file.handle, &info);
        if (!console_found) return;
        const auto id = (uint64_t(info.nFileIndexHigh) << 32) | info.nFileIndexLow;
        const auto size = (uint64_t(info.nFileSizeHigh) << 32) | info.nFileSizeLow;
        if (size < offset_ || id != file_id_) {
            file_id_ = id;
            rewind_console();
        }
        // At most one chunk per poll, even after a long pause. Abandon
        // oversized lines instead of retaining a growing diagnostics dump.
        // Re-check a short overlap to detect truncate-and-regrow between
        // samples (same NTFS file ID, potentially even the same size).
        char chunk[16384];
        DWORD count = 0;
        LARGE_INTEGER at{};
        at.QuadPart = static_cast<LONGLONG>(offset_ - tail_.size());
        if (!SetFilePointerEx(file.handle, at, nullptr, FILE_BEGIN) ||
            !ReadFile(file.handle, chunk, sizeof chunk, &count, nullptr)) return;
        const auto overlap = tail_.size();
        if (std::string_view(chunk, count).substr(0, overlap) != tail_) {
            rewind_console();
            return;
        }
        if (count == overlap) return;
        console_has_data = true;
        offset_ += count - overlap;
        tail_.assign(chunk + (count > 32 ? count - 32 : 0), count > 32 ? 32 : count);
        for (size_t i = overlap; i < count; ++i) {
            if (chunk[i] == '\n') {
                if (!partial_.empty() && partial_.back() == '\r') partial_.pop_back();
                if (!skip_ && !partial_.empty()) callback(partial_);
                partial_.clear();
                skip_ = false;
            } else if (!skip_) {
                if (partial_.size() == 4096) skip_ = true;
                else partial_ += chunk[i];
            }
        }
    }

public:
    Create create;
    Start start;
    bool console_found = false;
    bool console_has_data = false;

    void init(const fs::path &session) {
        *this = Sources{};
        if (!session.is_absolute()) return;
        auto run = session.lexically_normal();
        if (run.filename().empty()) run = run.parent_path();
        const bool sandbox = run.filename() == L"game";
        const auto root = sandbox ? run : run.parent_path().parent_path().parent_path();
        if (sandbox) run = run.parent_path();
        bodies_ = run / "backend" / "mission-bodies";
        FILETIME born{}, exited{}, kernel{}, user{};
        if (GetProcessTimes(GetCurrentProcess(), &born, &exited, &kernel, &user)) {
            process_start_ = detail::timestamp(born);
            logs_ = root / "userdata" / "logs";
        }
    }

    template<class F> void poll(uint64_t now, F &&callback) {
        if (bodies_.empty() || now < next_read_) return;
        next_read_ = now + 100;
        if (now >= next_body_) {
            next_body_ = now + 400;
            requests();
        }
        if (!logs_.empty() && now >= next_find_) {
            find_console();
            next_find_ = now + (console_.empty() ? 500 : 2000);
        }
        if (!console_.empty()) read_lines(callback);
    }
};
} // namespace hd2_sources
