// Native smoke test. Optional arguments: saved session folder, local labels
// and output .rgba file. The replay path is not linked into the mod.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include "overlay_runtime.h"
#include <cassert>
#include <iostream>
#include <algorithm>
using namespace hd2_panel;
namespace fs = std::filesystem;
namespace {
HfScreen screen{};
unsigned shown{}, creates{}, updates{}, draws{};
uint32_t role=HF_SESSION_SOLO;
HfRect last_box{};
void smoke() {
    HfApi api{};
    api.size=sizeof(api); api.version=20;
    api.logs_folder=[](HfMod*) -> const char* { return nullptr; };
    api.global=[](HfMod*,const char*) -> uintptr_t { return 0; };
    api.function=api.global;
    api.build_id=[] { return "25480438"; };
    api.read=[](uintptr_t,void*,size_t){return -1;};
    api.session=[](HfMod*,HfSession* s){s->role=role;};
    api.add_screen=[](HfMod*,const HfScreen* s) {
        screen=*s; return 42;
    };
    api.screen_show=[](HfMod*,int id,int open) { assert(id==42 && open); ++shown; };
    const HfApi* ptr=&api;
    auto* mod=reinterpret_cast<HfMod*>(&ptr);
    Runtime app;
    assert(app.start(&api,mod,{}));
    assert(shown==1 && screen.key==VK_F7 && screen.flags==0 && screen.user);
    HfDraw d{};
    d.size=sizeof(d); d.width=1920; d.height=1080; d.pixels=1;
    d.image_create=[](uint32_t w,uint32_t h,const void* pixels) {
        assert(w==Surface::width && h==Surface::height && pixels);
        ++creates;
        return reinterpret_cast<HfImage*>(&creates);
    };
    d.image_update=[](HfImage*,const void* pixels) {assert(pixels); ++updates;};
    d.image=[](HfImage* im,const HfRect* box,const HfRect* part,HfColour tint) {
        assert(im && box && part && part->y1>0 && part->y1<=1 && tint==UINT32_MAX);
        assert(box->x0>=0 && box->x1<=1920 && box->y0>0 && box->y1<=1080);
        ++draws; last_box=*box;
    };
    screen.opened(screen.user,1);
    HfInput input{};
    auto draw=[&] {return screen.draw(screen.user,&d,&input,0.016f);};
    app.update(&api,mod,HF_STATE_TITLE,false);
    assert(draw() && draws==0);
    app.update(&api,mod,HF_STATE_SHIP,false);
    assert(draw() && draw() && draws==2 && creates==1 && !updates);
    app.update(&api,mod,HF_STATE_PREPARE_MISSION,false);
    assert(draw() && updates==1);
    role=HF_SESSION_HOST;
    assert(draw() && draws==3);
    app.update(&api,mod,HF_STATE_MISSION,true);
    assert(draw() && draws==3);
    role=HF_SESSION_SOLO;
    input.closing=1;
    assert(!draw() && draws==3);
    screen.opened(screen.user,0);
    Labels labels;
    Renderer renderer;
    Frame f; f.stage=Stage::ship;
    renderer.draw(&d,f,labels,0,0,0,true);
    assert(last_box.x0>960);
    f.stage=Stage::generation;
    f.input.valid=true; f.input.objectives.assign(32,0x01234567u);
    f.input.effects.assign(8,1); f.input.wire.assign(510,'f');
    f.compared=f.same=f.pass.valid=true;
    f.pass.count=156; f.pass.cursor=37; f.pass.op=125;
    strcpy_s(f.pass.name,"FixUnreachableAreas");
    f.create.serial=1; f.start.serial=2;
    f.has_briefing_pack=true; f.drop={true,0,-192.25f}; f.loadout_count=4;
    assert(describe(f,labels,0,0,0).note==work(125));
    assert(pages(f)==16);
    for (int i=int(Stage::ship); i<=int(Stage::ground); ++i) {
        f.stage=Stage(i);
        for (unsigned n=0; n<pages(f); ++n) {
            auto a=describe(f,labels,n,2,8);
            assert(!a.title.empty() && !a.note.empty() && !a.source.empty() && a.past);
            assert(!a.rows.empty() && a.rows.size()<=6);
            renderer.draw(&d,f,labels,n,2,8,false);
        }
    }
    assert(last_box.x1<960 && creates==2);
    assert(!decode("f3fb").valid);
    assert(!decode(string(520,'f')).valid);
}

void replay(const fs::path& path,const fs::path& tsv,const fs::path& output) {
    Labels labels;
    labels.load(tsv);
    hd2_sources::Create c;
    hd2_sources::Start s;
    for (auto& file:fs::directory_iterator(path/"backend"/"mission-bodies")) {
        const auto name=file.path().filename().string();
        if (name.find("-Operation_Create.json")!=string::npos &&
            hd2_sources::detail::request({file.path(),0},c)) c.serial=1;
        if (name.find("-Operation_Mission_Start.json")!=string::npos &&
            hd2_sources::detail::request({file.path(),0},s)) s.serial=2;
    }
    Timeline run;
    Frame& f=run.live;
    f.console=true;
    std::array<Frame,16> last{};
    auto state=[&](uint32_t v,uint32_t menu) {
        run.sdk(v,menu,false); f.state=v; f.menu=menu;
    };
    state(HF_STATE_SHIP,0);
    for (auto& file:fs::directory_iterator(path/"engine-logs")) {
        if (file.path().filename().string().find("console_")==string::npos) continue;
        std::ifstream log(file.path());
        string line;
        while (std::getline(log,line)) {
            auto has=[&](string_view text){return line.find(text)!=line.npos;};
            unsigned h,m,sec,ms;
            if (sscanf_s(line.c_str(),"%u:%u:%u.%u",&h,&m,&sec,&ms)==4)
                f.stamp=((h*60+m)*60+sec)*1000+ms;
            if (has("on_enter(Hologram)")) state(HF_STATE_SHIP,15);
            if (has("on_exit(Hologram)")) state(HF_STATE_SHIP,0);
            if (has("on_enter(Loadout)")) state(HF_STATE_SHIP,14);
            if (has("on_exit(Loadout)")) state(HF_STATE_SHIP,0);
            if (has("Enter: PrepareMission")) state(HF_STATE_PREPARE_MISSION,0);
            if (has("Enter: Mission")) state(HF_STATE_MISSION,0);
            if (has("play_scene: ship_planet_departure")) run.backend(c,{});
            if (has("play_scene: ship_bridge_hellpod_launch")) run.backend(c,s);
            run.log(line,labels);
            last[size_t(f.stage)]=f;
        }
    }
    std::cout<<"labels "<<labels.planets.size()<<"/"<<labels.missions.size()
             <<" previews "<<f.previews<<" create "<<bool(f.create.serial)<<" start "<<bool(f.start.serial)
             <<" compare "<<f.compared<<" same "<<f.same<<" loaded "<<f.packages
             <<" choices "<<f.choices<<" end "<<f.ended<<" stages:";
    for (size_t n=0;n<last.size();++n) if (last[n].stage!=Stage::idle) std::cout<<" "<<n;
    std::cout<<std::endl;
    assert(f.input.valid && f.compared && f.ended && f.create.serial && f.start.serial);
    Surface surface;
    constexpr int margin=14, w=(Surface::width+margin)*2+margin, hgt=(Surface::height+margin)*3+margin;
    std::vector<uint32_t> sheet(w*hgt,HF_RGBA(44,54,63,255));
    const auto put=[&](int n,Stage stage,Detail type) {
        const auto& frame=last[size_t(stage)];
        assert(frame.stage==stage);
        unsigned i=0;
        while (i<pages(frame) && page_at(frame,i).type!=type) ++i;
        assert(i<pages(frame));
        auto a=describe(frame,labels,i,0,0);
        a.past=true;
        a.badge=L"日志回放";
        int height=0;
        auto pixels=surface.paint(a,height);
        assert(pixels && height<=Surface::height);
        for (int y=0; y<height; ++y) {
            const int top=margin+n/2*(Surface::height+margin);
            const int left=margin+n%2*(Surface::width+margin);
            std::copy_n(pixels+y*Surface::width,Surface::width,&sheet[(top+y)*w+left]);
        }
    };
    put(0,Stage::preview,Detail::overview); put(1,Stage::departure,Detail::overview);
    put(2,Stage::briefing,Detail::overview); put(3,Stage::launch,Detail::operation);
    put(4,Stage::generation,Detail::overview); put(5,Stage::flight,Detail::targets);
    std::ofstream out(output,std::ios::binary);
    out.write(reinterpret_cast<const char*>(sheet.data()),sheet.size()*4);
    assert(out);
    std::cout<<"RGBA "<<w<<"x"<<hgt<<std::endl;
}
}
int wmain(int argc,wchar_t** argv) {
    smoke();
    std::cout<<"Overlay SDK, GDI and page fixtures passed."<<std::endl;
    if (argc==4) replay(argv[1],argv[2],argv[3]);
}
