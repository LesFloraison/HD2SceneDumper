// Op 65. Render the zone brushes to eight RGBA8 weight maps in material ID order.
#include <d3d11.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <cstdint>
#include <cstdio>
#include <fcntl.h>
#include <io.h>
#include <stdexcept>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "d3dcompiler.lib")
using Microsoft::WRL::ComPtr;

namespace {
constexpr char source[] = R"(
Texture2D<float> ground : register(t0);
Texture2D<float> height0 : register(t1);
Texture2D<float> height1 : register(t2);
Texture2D<float> property0 : register(t3);
Texture2D<float> property1 : register(t4);
Texture2D<float> routes : register(t5);
Texture2D<float4> grain : register(t6);
Texture2D<float> height2 : register(t7);
Texture2D<float> height3 : register(t8);
SamplerState linearClamp : register(s0);
SamplerState wrapNoise : register(s1);
cbuffer Brush : register(b0) {
    float mode, id, scale, channel;
    float bias, sharpness, start, end;
    float mip, unused;
    float2 offset;
}
struct Vertex {
    float4 pos : SV_POSITION;
    float2 uv : TEXCOORD0;
    float2 noiseUV : TEXCOORD1;
    float weight : TEXCOORD2;
};
Vertex project(float3 p : POSITION) {
    float2 uv = p.xy*float2(1,-1)+.5;
    Vertex v = {float4(p.xy*4+offset,0,1), uv, uv*(2048.0/scale), p.z};
    return v;
}
Vertex screen(uint i : SV_VertexID) {
    float2 uv = float2((i << 1) & 2, i & 2);
    Vertex v = {float4(uv * float2(2,-2) + float2(-1,1), 0, 1), uv, float2(0,0), 1};
    return v;
}
float down(Vertex v) : SV_TARGET {
    return ground.SampleLevel(linearClamp, v.uv, 0);
}
float blur(float2 uv, bool vertical) {
    static const float2 taps[] = {float2(-4.30908, .055028), float2(-2.37532, .244038),
                                  float2(-.5, .40187), float2(1.37532, .244038),
                                  float2(3.30908, .055028)};
    uint x,y;
    ground.GetDimensions(x,y);
    float value = 0;
    [loop] for (int i=0; i<5; ++i) {
        float2 delta = vertical ? float2(.5, taps[i].x) : float2(taps[i].x, .5);
        value += taps[i].y * ground.SampleLevel(linearClamp, uv + delta / float2(x,y), 0);
    }
    return value;
}
float blurX(Vertex v) : SV_TARGET { return blur(v.uv, false); }
float blurY(Vertex v) : SV_TARGET { return blur(v.uv, true); }
float delta2(float2 uv, float center, float2 step) {
    float lo = ground.SampleLevel(linearClamp, uv-step, 0);
    float hi = ground.SampleLevel(linearClamp, uv+step, 0);
    return max(0, (center-lo) - (hi-center));
}
float peaks(Vertex v) : SV_TARGET {
    uint w,h;
    ground.GetDimensions(w,h);
    float c = ground.SampleLevel(linearClamp, v.uv, 0);
    float d = 1.0/w;
    float4 g = float4(delta2(v.uv,c,float2(d,0)), delta2(v.uv,c,float2(0,d)),
                      delta2(v.uv,c,float2(d,d)), delta2(v.uv,c,float2(d,-d)));
    return dot(g, float4(.5,.5,.35355339,.35355339)) * (w / 2048.0);
}
float heightAt(float2 uv) {
    return mip == 0 ? height0.SampleLevel(linearClamp, uv, 0)
         : mip == 1 ? height1.SampleLevel(linearClamp, uv, 0)
         : mip == 2 ? height2.SampleLevel(linearClamp, uv, 0)
                    : height3.SampleLevel(linearClamp, uv, 0);
}
float angle(float2 uv) {
    float side = 2048 >> int(mip + .5);
    float step = 1. / side;
    float k = side / 2048.;
    float u = heightAt(uv-float2(step,0))*k - heightAt(uv+float2(step,0))*k;
    float v = heightAt(uv+float2(0,step))*k - heightAt(uv-float2(0,step))*k;
    float3 normal = float3(u,v,2);
    float r = rsqrt(dot(normal,normal));
    float a = r * (-.0374585986) + .0742610022;
    a = a * (2*r) - .2121143937;
    a = a * (2*r) + 1.5707287788;
    return a * sqrt(1-2*r) * .6366183162;
}
float heightBand(float2 uv) {
    // a844132fbd92fe17. The third brush parameter is the full width
    // of each edge of the band, not a mip. Do the subtraction after
    // converting to the normalized height domain, as in the material.
    float2 limits = float2(start, end);
    float2 lo = (limits - mip*.5) + 500;
    float2 hi = (limits + mip*.5) + 500;
    // Preserve the driver's fused normalization of the sampled height.
    // Rounding metres + 500 first changes some narrow blends by one byte.
    precise float h = max(.00001, mad(height0.SampleLevel(linearClamp, uv, 0), .001, .5));
    precise float2 bottom = lo*.001;
    precise float2 width = mad(hi, .001, -bottom);
    precise float2 dist = mad(-lo, .001, h);
    float2 t = dist / width;
    return saturate(t.x) * saturate(1-t.y);
}
float opacity(Vertex v) {
    if (mode == 0) return v.weight;
    float factor = 1.0/rsqrt(abs(v.weight));
    if (mode == 5) {
        float p = property0.SampleLevel(linearClamp, v.uv, 0);
        float q = property1.SampleLevel(linearClamp, v.uv, 0);
        return saturate((lerp(p,q,mip)-start)/(end-start))*factor;
    }
    float mask = 1;
    if (mode == 2) mask = saturate((angle(v.uv)-start)/(end-start));
    if (mode == 3) mask = saturate((routes.Sample(linearClamp,v.uv)-start)/(end-start));
    if (mode == 6) mask = heightBand(v.uv);
    // The shader saturates a ramp per component. Integer IDs 4..7
    // therefore select alpha, like 3, instead of indexing past float4.
    float4 noise = grain.Sample(wrapNoise, v.noiseUV);
    float n = noise.x*saturate(1-channel)
            + noise.y*saturate(channel)*saturate(2-channel)
            + noise.z*saturate(channel-1)*saturate(3-channel)
            + noise.w*saturate(channel-2);
    float level = mask * bias * factor;
    float weight = saturate((n*sharpness + (level*sharpness+level))-sharpness);
    if (mode == 4) {
        float h = height0.SampleLevel(linearClamp, v.uv, 0);
        weight = saturate(weight * ((h-start)/(end-start)));
    }
    return weight;
}
struct Maps {
    float4 value[8] : SV_TARGET;
};
Maps erase(Vertex v) {
    float w = opacity(v);
    Maps m;
    [unroll] for (int i=0;i<8;i++) m.value[i] = w;
    return m;
}
Maps addBrush(Vertex v) {
    float w = opacity(v);
    Maps m;
    [unroll] for (int i=0;i<8;i++)
        m.value[i] = float4((4*i + int4(0,1,2,3)) == int(id+.5)) * w;
    return m;
}
)";

void check(HRESULT hr) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "HRESULT 0x%08lx\n", hr);
        throw std::runtime_error("D3D11 operation failed");
    }
}
template<typename T> void read(T* p, size_t count) {
    if (std::fread(p, sizeof(T), count, stdin) != count) throw std::runtime_error("Short input");
}
ComPtr<ID3DBlob> compile(const char* entry, const char* profile) {
    ComPtr<ID3DBlob> code, messages;
    auto hr = D3DCompile(source, sizeof(source)-1, nullptr, nullptr, nullptr, entry, profile,
                         0, 0, &code, &messages);
    if (messages) std::fwrite(messages->GetBufferPointer(), 1, messages->GetBufferSize(), stderr);
    check(hr);
    return code;
}

struct Surface {
    ComPtr<ID3D11Texture2D> texture;
    ComPtr<ID3D11RenderTargetView> target;
    ComPtr<ID3D11ShaderResourceView> view;
};
struct Group {
    ComPtr<ID3D11Buffer> vertices;
    UINT count;
    struct Layer { float params[9]; };
    std::vector<Layer> brushes;
};

struct Renderer {
    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    Renderer() {
        check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                                D3D11_SDK_VERSION, &dev, nullptr, &ctx));
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        D3D11_RASTERIZER_DESC raster{};
        raster.FillMode = D3D11_FILL_SOLID;
        raster.CullMode = D3D11_CULL_NONE;
        raster.DepthClipEnable = TRUE;
        ComPtr<ID3D11RasterizerState> state;
        check(dev->CreateRasterizerState(&raster, &state));
        ctx->RSSetState(state.Get());
        D3D11_SAMPLER_DESC sampler{};
        sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
        sampler.MaxLOD = D3D11_FLOAT32_MAX;
        sampler.ComparisonFunc = D3D11_COMPARISON_NEVER;
        sampler.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
        ComPtr<ID3D11SamplerState> linear, noise;
        check(dev->CreateSamplerState(&sampler, &linear));
        ctx->PSSetSamplers(0, 1, linear.GetAddressOf());
        sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
        sampler.MaxAnisotropy = 16;
        sampler.Filter = D3D11_FILTER_ANISOTROPIC;
        check(dev->CreateSamplerState(&sampler, &noise));
        ctx->PSSetSamplers(1, 1, noise.GetAddressOf());
    }
    Surface surface(UINT side, DXGI_FORMAT format = DXGI_FORMAT_R32_FLOAT,
                    const D3D11_SUBRESOURCE_DATA* init=nullptr, UINT mips=1) {
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = desc.Height = side;
        desc.ArraySize = desc.SampleDesc.Count = 1;
        desc.MipLevels = mips;
        desc.Format = format;
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | (init ? 0 : D3D11_BIND_RENDER_TARGET);
        Surface s;
        check(dev->CreateTexture2D(&desc, init, &s.texture));
        check(dev->CreateShaderResourceView(s.texture.Get(), nullptr, &s.view));
        if (!init) check(dev->CreateRenderTargetView(s.texture.Get(), nullptr, &s.target));
        return s;
    }
    Surface input(UINT side, DXGI_FORMAT format=DXGI_FORMAT_R32_FLOAT, UINT mips=1) {
        std::vector<std::vector<uint32_t>> data;
        std::vector<D3D11_SUBRESOURCE_DATA> init;
        for (UINT i=0; i<mips; ++i) {
            UINT n = side >> i;
            auto& pixels = data.emplace_back(n*n);
            read(pixels.data(), pixels.size());
            init.push_back({pixels.data(), 4*n, 0});
        }
        return surface(side,format,init.data(),mips);
    }
    void viewport(UINT side) {
        D3D11_VIEWPORT view{0,0,float(side),float(side),0,1};
        ctx->RSSetViewports(1,&view);
    }
    ComPtr<ID3D11PixelShader> pixel(const char* name) {
        auto code = compile(name, "ps_5_0");
        ComPtr<ID3D11PixelShader> shader;
        check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &shader));
        return shader;
    }
    void vertex(const char* name, bool geometry) {
        auto code = compile(name, "vs_5_0");
        ComPtr<ID3D11VertexShader> shader;
        check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &shader));
        ctx->VSSetShader(shader.Get(), nullptr, 0);
        if (!geometry) return;
        D3D11_INPUT_ELEMENT_DESC element{"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0,
                                        D3D11_INPUT_PER_VERTEX_DATA, 0};
        ComPtr<ID3D11InputLayout> layout;
        check(dev->CreateInputLayout(&element,1,code->GetBufferPointer(),code->GetBufferSize(),&layout));
        ctx->IASetInputLayout(layout.Get());
    }
    Surface pass(const char* name, Surface input, UINT side, DXGI_FORMAT fmt=DXGI_FORMAT_R32_FLOAT) {
        auto shader = pixel(name);
        auto out = surface(side, fmt);
        viewport(side);
        ctx->OMSetRenderTargets(1, out.target.GetAddressOf(), nullptr);
        ctx->PSSetShaderResources(0, 1, input.view.GetAddressOf());
        ctx->PSSetShader(shader.Get(), nullptr, 0);
        ctx->Draw(3, 0);
        return out;
    }
    Group group() {
        UINT count[2];
        read(count, 2);
        if (!count[0] || count[0]%3 || count[0]>4000000 || !count[1] || count[1]>32)
            throw std::runtime_error("Bad geometry");
        Group result;
        result.count = count[0];
        std::vector<float> points(3*count[0]);
        read(points.data(), points.size());
        D3D11_BUFFER_DESC desc{};
        desc.ByteWidth = 12*count[0];
        desc.BindFlags = D3D11_BIND_VERTEX_BUFFER;
        D3D11_SUBRESOURCE_DATA init{points.data(),0,0};
        check(dev->CreateBuffer(&desc,&init,&result.vertices));
        result.brushes.resize(count[1]);
        read(result.brushes.data(),count[1]);
        return result;
    }
    ComPtr<ID3D11BlendState> blend(bool add) {
        D3D11_BLEND_DESC blend{};
        auto& target = blend.RenderTarget[0];
        target.BlendEnable = TRUE;
        target.SrcBlend = target.SrcBlendAlpha = add ? D3D11_BLEND_ONE : D3D11_BLEND_ZERO;
        target.DestBlend = add ? D3D11_BLEND_ONE : D3D11_BLEND_INV_SRC_COLOR;
        target.DestBlendAlpha = add ? D3D11_BLEND_ONE : D3D11_BLEND_INV_SRC_ALPHA;
        target.BlendOp = target.BlendOpAlpha = D3D11_BLEND_OP_ADD;
        target.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
        ComPtr<ID3D11BlendState> state;
        check(dev->CreateBlendState(&blend, &state));
        return state;
    }
    void write(Surface s) {
        D3D11_TEXTURE2D_DESC desc{};
        s.texture->GetDesc(&desc);
        desc.Usage = D3D11_USAGE_STAGING;
        desc.BindFlags = 0;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ComPtr<ID3D11Texture2D> cpu;
        check(dev->CreateTexture2D(&desc, nullptr, &cpu));
        ctx->CopyResource(cpu.Get(), s.texture.Get());
        D3D11_MAPPED_SUBRESOURCE map{};
        check(ctx->Map(cpu.Get(), 0, D3D11_MAP_READ, 0, &map));
        for (UINT y=0; y<desc.Height; ++y) {
            auto row = static_cast<const uint8_t*>(map.pData)+size_t(map.RowPitch)*y;
            if (std::fwrite(row, 4, desc.Width, stdout) != desc.Width)
                throw std::runtime_error("Short output");
        }
        ctx->Unmap(cpu.Get(), 0);
    }
    void run() {
        UINT count;
        read(&count,1);
        if (count>64) throw std::runtime_error("Too many zones");
        auto ground = input(4096);
        auto routes = input(4096);
        auto noise = input(256, DXGI_FORMAT_R8G8B8A8_UNORM, 9);
        vertex("screen",false);
        auto height0 = pass("down",ground,2048);
        // terrain_generator_properties generates each subsequent mip from
        // the previous filtered output. Zone 68 requests mip 3 for slopes.
        auto nextHeight = [&](Surface sourceHeight, UINT side) {
            auto down = pass("down",sourceHeight,side);
            return pass("blurY",pass("blurX",down,side),side);
        };
        auto height1 = nextHeight(height0,1024);
        auto height2 = nextHeight(height1,512);
        auto height3 = nextHeight(height2,256);
        auto property0 = pass("peaks",height0,2048,DXGI_FORMAT_R16_FLOAT);
        auto property1 = pass("peaks",height1,1024,DXGI_FORMAT_R16_FLOAT);
        // +F52CC0. Each quadrant has its own local viewport. Rendering directly
        // into a full texture changes interpolation precision near the edges.
        Surface maps[8], tiles[8];
        ID3D11RenderTargetView* targets[8];
        float zero[4]{};
        for (UINT i=0; i<8; ++i) {
            maps[i] = surface(4096, DXGI_FORMAT_R8G8B8A8_UNORM);
            tiles[i] = surface(2048, DXGI_FORMAT_R8G8B8A8_UNORM);
            targets[i] = tiles[i].target.Get();
        }
        viewport(2048);
        ctx->OMSetRenderTargets(8,targets,nullptr);
        ID3D11ShaderResourceView* srvs[] = {ground.view.Get(), height0.view.Get(), height1.view.Get(),
            property0.view.Get(),property1.view.Get(), routes.view.Get(), noise.view.Get(),
            height2.view.Get(), height3.view.Get()};
        ctx->PSSetShaderResources(0,9,srvs);
        vertex("project",true);
        auto erase = pixel("erase"), paint = pixel("addBrush");
        auto multiply = blend(false), add = blend(true);
        D3D11_BUFFER_DESC params{};
        params.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        params.ByteWidth = 48;
        ComPtr<ID3D11Buffer> cb;
        check(dev->CreateBuffer(&params,nullptr,&cb));
        ctx->VSSetConstantBuffers(0,1,cb.GetAddressOf());
        ctx->PSSetConstantBuffers(0,1,cb.GetAddressOf());
        std::vector<Group> groups;
        for (UINT i=0; i<count; ++i) groups.push_back(group());
        for (UINT tile=0; tile<4; ++tile) {
            UINT x = tile%2, y = tile/2;
            for (auto target : targets) ctx->ClearRenderTargetView(target,zero);
            for (auto& batch : groups) {
                UINT stride=12, offset=0;
                ctx->IASetVertexBuffers(0,1,batch.vertices.GetAddressOf(),&stride,&offset);
                for (auto& layer : batch.brushes) {
                    float data[12]{};
                    for (UINT i=0; i<9; ++i) data[i]=layer.params[i];
                    data[10] = 1-2*float(x);
                    data[11] = 2*float(y)-1;
                    ctx->UpdateSubresource(cb.Get(),0,nullptr,data,0,0);
                    if (layer.params[0] != 0) {
                        ctx->PSSetShader(erase.Get(),nullptr,0);
                        ctx->OMSetBlendState(multiply.Get(),nullptr,0xffffffff);
                        ctx->Draw(batch.count,0);
                    }
                    ctx->PSSetShader(paint.Get(),nullptr,0);
                    ctx->OMSetBlendState(add.Get(),nullptr,0xffffffff);
                    ctx->Draw(batch.count,0);
                }
            }
            for (UINT k=0; k<8; ++k)
                ctx->CopySubresourceRegion(maps[k].texture.Get(),0,x*2048,y*2048,0,
                                           tiles[k].texture.Get(),0,nullptr);
        }
        for (auto& map : maps) write(map);
    }
};
}

int main() try {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    Renderer{}.run();
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n",e.what());
    return 1;
}
