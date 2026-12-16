#pragma once
#include "overlay_view.h"

// All GDI and HfDraw access stays in the one render callback. The host can
// render game fonts, but those do not always have Chinese glyphs. Rasterize
// only the caption panel, never read back the frame or create another window.
namespace hd2_panel {

class Surface {
    HDC dc{};
    HBITMAP dib{};
    HGDIOBJ old{};
    uint32_t* pixels{};
    HFONT normal{}, large{}, caption{}, numeric{};
    static HFONT font(int size, int weight, const wchar_t* face=L"Microsoft YaHei UI") {
        return CreateFontW(-size,0,0,0,weight,FALSE,FALSE,FALSE,DEFAULT_CHARSET,OUT_DEFAULT_PRECIS,
                           CLIP_DEFAULT_PRECIS,ANTIALIASED_QUALITY,DEFAULT_PITCH,face);
    }
    void fill(int x,int y,int w,int h,COLORREF color) {
        RECT r{x,y,x+w,y+h};
        SetDCBrushColor(dc,color);
        FillRect(dc,&r,static_cast<HBRUSH>(GetStockObject(DC_BRUSH)));
    }
    void text(int x,int y,int right,const wstring& value,HFONT face,COLORREF color,
              UINT align=DT_LEFT) {
        SelectObject(dc,face);
        SetTextColor(dc,color);
        RECT r{x,y-17,right,y+17};
        DrawTextW(dc,value.c_str(),-1,&r,align|DT_VCENTER|DT_SINGLELINE|DT_NOPREFIX|DT_END_ELLIPSIS);
    }

public:
    static constexpr int width=490, height=342;
    Surface() {
        dc=CreateCompatibleDC(nullptr);
        if (!dc) return;
        BITMAPINFO info{};
        info.bmiHeader.biSize=sizeof(BITMAPINFOHEADER);
        info.bmiHeader.biWidth=width;
        info.bmiHeader.biHeight=-height;
        info.bmiHeader.biPlanes=1;
        info.bmiHeader.biBitCount=32;
        info.bmiHeader.biCompression=BI_RGB;
        void* bits=nullptr;
        dib=CreateDIBSection(dc,&info,DIB_RGB_COLORS,&bits,nullptr,0);
        if (!dib || !bits) return;
        old=SelectObject(dc,dib);
        if (!old || old==HGDI_ERROR) return;
        pixels=static_cast<uint32_t*>(bits);
        SetBkMode(dc,TRANSPARENT);
        normal=font(18,FW_NORMAL);
        large=font(24,FW_BOLD); caption=font(16,FW_NORMAL);
        numeric=font(18,FW_NORMAL,L"Consolas");
    }
    Surface(const Surface&)=delete;
    Surface& operator=(const Surface&)=delete;
    ~Surface() {
        if (dc) {
            if (old && old!=HGDI_ERROR) SelectObject(dc,old);
            DeleteDC(dc);
        }
        if (dib) DeleteObject(dib);
        for (auto face:{normal,large,caption,numeric}) if (face) DeleteObject(face);
    }
    uint32_t* paint(const Panel& a,int& used) {
        if (!pixels || a.rows.size()>6) return nullptr;
        constexpr auto base=RGB(13,20,27), bar=RGB(27,38,48), amber=RGB(255,217,78),
                       dim=RGB(164,186,202), light=RGB(240,245,248), green=RGB(108,238,192);
        constexpr const wchar_t* tabs[]{L"星图",L"预览",L"行动",L"入舱",L"投送",L"任务"};
        used=186+26*int(a.rows.size());
        fill(0,0,width,height,base);
        fill(0,0,width,32,bar);
        fill(0,32,3,used-32,amber);
        for (int i=0; i<6; ++i) {
            int x=5+i*80;
            if (i==a.tab) {
                fill(x,0,80,32,RGB(67,59,33));
                fill(x,30,80,2,amber);
            }
            text(x,15,x+80,tabs[i],caption,i==a.tab?amber:dim,DT_CENTER);
        }
        text(20,55,352,a.title,large,light);
        if (!a.past) fill(width-67,52,7,7,green);
        text(349,55,width-18,a.badge,caption,a.past?amber:green,DT_RIGHT);
        text(20,86,width-13,a.note,normal,amber);
        fill(20,106,width-38,1,RGB(57,72,82));
        int y=124;
        for (const auto& row:a.rows) {
            const int column=a.mono ? 92 : 151;
            text(20,y,column-6,row.first,caption,dim);
            text(column,y,width-14,row.second,a.mono?numeric:normal,light);
            y+=26;
        }
        text(20,y+2,width-13,a.source,caption,dim);
        fill(3,used-37,width-3,37,bar);
        text(20,used-19,186,a.past?L"Shift+F5  实时":L"F5  回看",caption,a.past?amber:light);
        text(174,used-19,338,L"F6  数据  "+a.position,caption,light);
        text(340,used-19,width-18,L"F7  隐藏",caption,light,DT_RIGHT);
        GdiFlush();
        // DIB = BGRX. HfImage expects straight RGBA with R in the low byte.
        for (int i=0; i<width*height; ++i) {
            auto v=pixels[i];
            pixels[i]=HF_RGBA((v>>16)&255,(v>>8)&255,v&255,i>=width*used?0:
                     (v&0xffffff)==0x0d141b?222:250);
        }
        return pixels;
    }
};

class Renderer {
    // HellForge owns the one image for this screen until session end.
    HfImage* texture{};
    std::optional<Surface> surface;
    Panel cached;
    int height{};
    uint64_t next{};
    Stage stage=Stage::idle;
    unsigned last_page{},last_back{};
public:
    void draw(const HfDraw* d,const Frame& f,const Labels& labels,
              unsigned page,unsigned back,unsigned total,bool right) {
        if (!d || f.stage==Stage::idle || d->size < offsetof(HfDraw,image)+sizeof(d->image)) return;
        const uint64_t now=GetTickCount64();
        if (now>=next || stage!=f.stage || page!=last_page || back!=last_back) {
            const auto a=describe(f,labels,page%pages(f),back,total);
            if ((!texture || !(cached==a)) && d->image_create && d->image_update && d->image) {
                if (!surface) surface.emplace();
                if (auto* data=surface->paint(a,height)) {
                    if (!texture) texture=d->image_create(Surface::width,Surface::height,data);
                    else d->image_update(texture,data);
                    if (texture) cached=a;
                }
            }
            next=now+(texture?80:1000);
            stage=f.stage; last_page=page; last_back=back;
        }
        if (!texture || !d->image) {
            if (d->text) d->text(26,810,"Scene overlay unavailable  |  F7",18,HF_FACE_BODY,
                                 HF_ALIGN_LEFT,HF_RGBA(255,217,78,255));
            return;
        }
        const float x=right ? d->width-Surface::width-24.f : 24.f;
        const HfRect box{x,850.f-float(height),x+Surface::width,850.f};
        const HfRect part{0,0,1,float(height)/Surface::height};
        d->image(texture,&box,&part,HF_RGBA(255,255,255,255));
    }
};
} // namespace hd2_panel
