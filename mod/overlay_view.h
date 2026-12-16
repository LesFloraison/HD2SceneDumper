#pragma once
#include "overlay_timeline.h"

namespace hd2_panel {
using std::to_wstring;

inline wstring known(uint32_t v) { return v == UINT32_MAX ? L"—" : to_wstring(v); }
inline wstring identifier(uint32_t key) { return L"0x" + hex(key); }
inline wstring pair_of(int64_t a, int64_t b) { return to_wstring(a) + L"  /  " + to_wstring(b); }
inline wstring point_xy(const Landing& value) {
    if (!value.valid) return L"未读到有效选区";
    wchar_t text[64]{};
    swprintf_s(text,L"%.2f   /   %.2f",double(value.x),double(value.y));
    return text;
}

enum class Detail { overview, input, operation, generator, targets, effects, wire, status };
struct Page {
    Detail type;
    size_t offset;
};
inline Page page_at(const Frame& f, unsigned which, unsigned* count = nullptr) {
    Page out{Detail::overview,0};
    unsigned n = 0;
    const auto add = [&](Detail t, size_t offset=0) {
        if (n++ == which) out = {t,offset};
    };
    add(Detail::overview);
    if (f.input.valid) add(Detail::input);
    if (f.stage == Stage::preview || f.stage == Stage::generation) add(Detail::generator);
    if (f.create.serial || f.start.serial) add(Detail::operation);
    for (size_t i = 0; i < f.input.objectives.size(); i+=6) add(Detail::targets,i);
    for (size_t i = 0; i < f.input.effects.size(); i+=6) add(Detail::effects,i);
    for (size_t i = 0; i < f.input.wire.size(); i+=6*36) add(Detail::wire,i);
    add(Detail::status);
    if (count) *count = n;
    return out;
}
inline unsigned pages(const Frame& f) {
    unsigned n;
    page_at(f,0,&n);
    return n;
}

struct Panel {
    int tab = 0;
    bool past = false, mono = false;
    wstring title, note, source, badge, position;
    std::vector<std::pair<wstring,wstring>> rows;
    void row(wstring key, wstring value) {
        rows.emplace_back(std::move(key),std::move(value));
    }
    bool operator==(const Panel& b) const {
        return tab == b.tab && past == b.past && mono == b.mono && title == b.title &&
            note == b.note && source == b.source && badge == b.badge &&
            position == b.position && rows == b.rows;
    }
};

inline wstring input_source(const Frame& f) {
    if (!f.input.valid) return L"未读取任务描述";
    if (f.card_bytes) return L"预览 F3FB · 客户端预览管理器";
    const wchar_t* what = f.stage < Stage::generation ? L"预览" : L"正式";
    return wstring(what) + (f.input.native ? (f.input.wire.empty()?L"描述 · 客户端内存":L"描述 · 内存字段重编码") :
        f.from_user ? L" F3FB · 本地玩家记录" : L" F3FB · 引擎日志");
}

inline Panel describe(const Frame& f, const Labels& labels, unsigned index, unsigned back, unsigned total) {
    Panel a;
    const auto& v = f.input;
    const auto& p = f.pass;
    const auto& c = f.create;
    const auto& s = f.start;
    const auto t = f.stage;
    unsigned count;
    auto page = page_at(f,index,&count);
    a.past = back != 0;
    a.badge = back ? L"回看  " + pair_of(back,total) : L"实时";
    a.position = to_wstring(index+1) + L"/" + to_wstring(count);
    a.tab = t <= Stage::planet ? 0 : t == Stage::preview ? 1 : t <= Stage::arrival ? 2 :
            t <= Stage::loadout ? 3 : t <= Stage::generation ? 4 : 5;
    auto mission = [&] {
        if (v.valid) {
            a.row(L"星球  /  难度", Labels::name(labels.planets,v.planet) + L"    D" + to_wstring(v.difficulty));
            a.row(L"任务模板", Labels::name(labels.missions,v.mission));
            a.row(t < Stage::generation ? L"预览种子" : L"任务种子", identifier(v.seed) +
                    L"    ·    " + to_wstring(v.objectives.size()) + L" 条目标");
        } else if (p.valid) a.row(L"初始种子",identifier(p.initial_seed));
        else a.row(L"任务描述",L"尚未读到");
    };
    auto request = [&] {
        if (c.serial) {
            a.row(L"行动种子",to_wstring(c.seed));
            a.row(L"行动  /  节点",pair_of(c.operation_id,c.node));
        }
    };
    auto steps = [&] {
        if (p.valid) {
            if (p.cursor == p.count) a.row(L"步骤列表", to_wstring(p.count) + L" 步已执行完");
            else a.row(L"步骤 " + to_wstring(p.cursor+1) + L"/" + to_wstring(p.count), wide(p.name));
            a.row(L"当前种子",identifier(p.seed) + L"    ·    重试 " + to_wstring(p.restarts) + L" 次");
        }
    };
    auto title = [&](const wchar_t* name,const wchar_t* note,wstring src) {
        a.title=name; a.note=note; a.source=std::move(src);
    };
    switch (page.type) {
    case Detail::input: {
        title(L"任务描述",L"星球与模板键指向本地配置，种子驱动布局计算。",input_source(f));
        a.row(L"种子", identifier(v.seed) + L"    " + to_wstring(v.seed));
        a.row(L"星球  /  模板",identifier(v.planet) + L"   " + identifier(v.mission));
        a.row(L"难度  /  阵营",pair_of(v.difficulty,v.race) + L"    子阵营 " + to_wstring(v.subfaction));
        a.row(L"roll  /  kind",pair_of(v.roll,v.kind) + L"    分支 c5  " + to_wstring(v.branch));
        wstring tags;
        for (auto id : v.tags) tags += (tags.empty() ? L"" : L"  ") + to_wstring(id);
        a.row(L"标签",tags.empty() ? L"无" : tags);
        a.row(L"目标  /  效果",pair_of(v.objectives.size(),v.effects.size()));
        break;
    }
    case Detail::operation: {
        title(L"行动与任务登记",L"节点与领土是配置索引，不能当作空投坐标。",L"客户端 → 本机后端 · 请求字段");
        const hd2_sources::Operation& op = s.serial ? static_cast<const hd2_sources::Operation&>(s) : c;
        a.row(L"战争  /  星球",pair_of(op.war,op.planet));
        a.row(L"行动  /  槽位",to_wstring(op.operation_id) + L"  /  " + (s.serial?to_wstring(s.index):L"未读到"));
        if (c.serial) {
            a.row(L"行动种子",to_wstring(c.seed) + L"    " + identifier(uint32_t(c.seed)));
            a.row(L"行动配置",identifier(c.settings) + L"    节点 " + to_wstring(c.node));
            a.row(L"难度  /  阵营",pair_of(c.difficulty,c.race));
        }
        if (s.serial) a.row(L"领土  /  区域",pair_of(s.territory,s.region));
        break;
    }
    case Detail::generator:
        title(t == Stage::preview ? L"预览生成器" : L"正式生成器",
              p.valid ? work(p.op) : L"当前未取得稳定的生成步骤。",L"客户端内存 · 生成器与临时工作区");
        if (p.valid) {
            a.row(L"当前操作",p.cursor == p.count ? L"列表结束" : to_wstring(p.op) + L"   " + wide(p.name));
            a.row(L"已执行步骤",pair_of(p.cursor,p.count) + L"    重试 " + to_wstring(p.restarts) + L" 次");
            a.row(L"初始 → 当前",hex(p.initial_seed) + L"  →  " + hex(p.seed));
            a.row(L"范围半径",p.radius_m > 0 ? to_wstring(int(p.radius_m+0.5f)) + L" m" : L"—");
            a.row(L"路线格",p.route_cells ? to_wstring(p.route_cells) : L"—");
            a.row(L"放置记录",p.locations ? to_wstring(p.locations) + L"  ·  含地形模板" : L"—");
        } else {
            const bool preview = t == Stage::preview;
            const auto n = preview ? f.preview_loads : f.packages;
            const auto key = preview ? f.preview_package : f.last_package;
            a.row(L"已读加载记录",n ? to_wstring(n) : L"—");
            a.row(L"最近资源包",key ? hex(key,16) : L"—");
            a.source = preview ? L"引擎日志 · 本次预览期间" : L"引擎日志 · 正式生成期间";
        }
        break;
    case Detail::targets:
    case Detail::effects: {
        const bool obj = page.type == Detail::targets;
        const auto& ids = obj ? v.objectives : v.effects;
        title(obj?L"目标输入顺序":L"效果配置键",obj ? L"按原顺序列出，同一目标可以对应多个地点。" :
              L"仅显示任务描述包含的效果，具体作用取决于规则。",input_source(f));
        for (auto i=page.offset; i<ids.size() && i<page.offset+6; ++i) {
            auto it = labels.objectives.find(ids[i]);
            a.row(L"#" + to_wstring(i+1) + L"    " + hex(ids[i]),
                !obj ? L"效果 " + to_wstring(ids[i]) : it == labels.objectives.end() ?
                L"未匹配名称" : it->second.name);
        }
        break;
    }
    case Detail::wire:
        title(v.native ? L"F3FB 重编码" : L"F3FB 原始字节",L"每行左侧为字节偏移，按顺序连接即为完整描述。",input_source(f));
        a.title += L"    " + to_wstring(v.wire.size()/2) + L" B";
        a.mono = true;
        for (auto i=page.offset; i<v.wire.size() && i<page.offset+216; i+=36)
            a.row(hex(i/2,4),wide(v.wire.substr(i,36)));
        break;
    case Detail::status:
        title(L"数据来源",L"菜单和世界状态来自 SDK，日志可能晚于画面。",L"离线单人 · 仅显示本次会话");
        a.row(L"状态  /  菜单",known(f.state) + L"  /  " + known(f.menu));
        a.row(L"引擎日志",f.console ? L"已读到本局日志" : f.console_file ? L"本局文件尚未写入" : L"未检测到");
        a.row(L"本机后端",s.serial ? L"已读到 Start" : c.serial ? L"已读到 Create" : L"未读取到行动请求");
        a.row(L"任务输入",input_source(f));
        if (t < Stage::generation) a.row(L"预览加载记录",f.preview_loads ? to_wstring(f.preview_loads) : L"—");
        else a.row(L"正式加载记录",f.packages ? to_wstring(f.packages) : L"—");
        if (t < Stage::generation && f.preview_package) a.row(L"最近资源包",hex(f.preview_package,16));
        else if (f.last_package) a.row(L"最近资源包",hex(f.last_package,16));
        else if (f.planet_package) a.row(L"选星资源包",hex(f.planet_package,16));
        break;
    default: break;
    }
    if (page.type != Detail::overview) return a;
    const auto ship_source = f.console ? L"客户端 · 菜单与引擎日志" : L"客户端 · SDK 菜单状态";
    switch (t) {
    case Stage::idle:
    case Stage::ship:
    case Stage::table:
        if (t == Stage::table)
            title(L"战术桌 · 浏览星图",L"浏览星球与行动，选中任务卡时可读取预览输入。",ship_source);
        else title(L"舰桥 · 等待选取任务",L"打开战术桌后可跟踪星球资源和任务预览。",ship_source);
        a.row(L"当前界面",t == Stage::table ? L"星图  /  Hologram" : L"舰船  /  Ship");
        a.row(L"任务种子",L"尚未读到");
        break;
    case Stage::planet: {
        title(L"星球资源已载入",L"多颗星球可共用资源，等任务描述确认星球。",
              f.package_planet ? L"客户端 · 资源驻留状态与行星表" : L"引擎日志 · 本地行星配置表");
        a.row(L"资源包",hex(f.planet_package,16));
        auto it=labels.packages.find(f.planet_package);
        if (it!=labels.packages.end()) a.row(L"匹配范围",it->second.extra);
        a.row(L"任务输入",L"等待新预览");
        break;
    }
    case Stage::preview:
        title(L"任务卡 · 小地图预览", f.card_state==3 ? L"预览已生成，可查看任务布局和目标位置。" :
              f.card_state==1 ? L"已取得任务描述，等待客户端生成小地图。" :
              p.valid ? work(p.op) : f.card_state==2 ? L"正在生成小地图，计算地形、目标和危险区。" :
              L"已读取预览输入，用于计算地形、目标和危险区。",
              input_source(f) + (p.valid ? L"  ·  步骤来自内存" : L""));
        mission(); steps();
        if (!p.valid && f.card_radius_m>0)
            a.row(L"预览范围半径",to_wstring(int(f.card_radius_m+0.5f))+L" m");
        else if (!p.valid && !v.objectives.empty())
            a.row(L"首项目标",Labels::name(labels.objectives,v.objectives.front()));
        if (f.previews) a.row(L"预览记录",to_wstring(f.previews) + L" 次设置" +
            (f.preview_loads ? L"   ·   本次载入 " + to_wstring(f.preview_loads) + L" 包" : wstring{}));
        break;
    case Stage::selected:
    case Stage::departure:
    case Stage::arrival:
        if (f.travel_inferred && t!=Stage::selected) {
            title(t==Stage::departure ? L"舰船跃迁 · 推断" : L"行星资源切换完成",
                  t==Stage::departure ? L"星图已关闭，新旧行星资源包同时驻留。" :
                                        L"原行星资源包已释放，新行星资源仍在内存。",
                  L"根据 Create 请求、菜单和资源驻留状态推断");
            mission();
            a.row(L"原资源包",hex(f.travel_from,16));
            a.row(L"新资源包",hex(f.travel_to,16));
            break;
        }
        title(t==Stage::departure ? L"舰船跃迁 · 离开" : t==Stage::arrival ? L"舰船跃迁 · 抵达" : L"行动已选定",
              t==Stage::selected ? L"已登记行动，等待登舱或下一次选取。" : L"播放星球间航行过场，保留最近的任务预览。",
              c.serial ? L"客户端 → 本机后端 · Create 与最近预览" : ship_source);
        mission(); request();
        break;
    case Stage::boarding:
    case Stage::briefing:
    case Stage::loadout:
        title(t==Stage::boarding ? L"进入空投舱" : t==Stage::briefing ? L"任务简报 · 选择落区" : L"配装同步",
            t==Stage::boarding ? L"进入座位，准备打开简报和配装界面。" : t==Stage::briefing ?
            L"简报使用已有布局，选点与配装共用这一界面。" : L"本机会话正在同步所选配装。",ship_source);
        mission();
        if (t == Stage::loadout && (f.choices || f.loadout_count!=UINT32_MAX))
            a.row(f.choices ? L"配装同步" : L"本机配装记录",
                  to_wstring(f.choices ? f.choices : f.loadout_count) + L" 项");
        if (t==Stage::briefing || t==Stage::loadout) {
            a.row(L"当前落区 X/Y",point_xy(f.drop));
            if (t==Stage::briefing && f.has_briefing_pack) a.row(L"简报资源",L"本地视频包已载入");
            if (f.drop.valid) a.note=L"落区来自当前简报记录，实际出舱位置可能变化。";
        }
        if (c.serial) {
            a.row(L"行动种子",to_wstring(c.seed));
            a.source = L"客户端 · 最近预览  /  本机后端 · Create 请求";
        }
        break;
    case Stage::launch:
        title(L"投送 · 发射准备",L"等待引擎进入正式生成，以下为最近的预览输入。",
              s.serial ? L"客户端 → 本机后端 · Start 与最近预览" : ship_source);
        mission();
        if (s.serial) {
            a.row(L"行动  /  槽位",pair_of(s.operation_id,s.index));
            a.row(L"领土  /  区域",pair_of(s.territory,s.region));
        }
        if (f.drop.valid) a.row(L"简报落区 X/Y",point_xy(f.drop));
        break;
    case Stage::generation:
        title(L"投送 · 正式生成",p.valid ? work(p.op) : L"已进入 PrepareMission，准备地形、子关卡和导航。",
              p.valid ? L"客户端内存 · 生成步骤" + (v.valid ? L"  /  " + input_source(f) : wstring{}) :
              v.valid ? input_source(f) : L"客户端 · SDK 状态");
        mission(); steps();
        if (!p.valid && f.packages) a.row(L"已读加载记录",to_wstring(f.packages));
        if (f.compared) a.row(L"预览对照", f.same ? L"F3FB 逐字节一致" : L"与最近预览不同");
        break;
    case Stage::flight:
    case Stage::ground:
        title(f.ended ? L"投送结束 · 地面任务" : f.released ? L"地面任务 · 过场包已释放" :
              f.launch_seen || f.has_launch_pack ? L"投送中 · 世界已运行" : L"任务世界已运行",
              f.ended ? L"投送过场已结束，世界中的对象仍会动态变化。" :
              f.released ? L"已检测到投送资源卸载，无法确定准确触地时刻。" :
              f.has_launch_pack ? L"已进入 Mission，投送过场包仍在内存中。" : f.launch_seen ?
              L"已进入 Mission，尚未读到投送过场结束事件。" : L"已进入 Mission，暂时无法确认过场进度。",
              L"客户端 · 世界与任务管理器" + (f.ended ? wstring(L"  /  引擎日志") : wstring{}));
        if (v.valid) a.row(L"当前任务",Labels::name(labels.missions,v.mission) + L"    D" + to_wstring(v.difficulty));
        a.row(L"世界单位",known(f.units));
        a.row(L"关卡槽位",known(f.levels));
        a.row(L"目标实例",known(f.instances));
        a.row(L"本地角色",f.spawned ? L"已收到生成事件" : L"尚未读到生成事件");
        if (v.valid) a.row(L"任务种子",identifier(v.seed));
        break;
    }
    return a;
}
} // namespace hd2_panel
