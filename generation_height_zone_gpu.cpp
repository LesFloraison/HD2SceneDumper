// Zone brushes (op 61), water correction (op 12), city surfaces (ops 169/170/168).
#include <d3d11.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <io.h>
#include <stdexcept>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "d3dcompiler.lib")
using Microsoft::WRL::ComPtr;

namespace {
constexpr char source[] = R"(
cbuffer Layer : register(b0) {
    float scale, power, amplitude, low;
};
Texture2D<float> elevation : register(t0);
SamplerState wrapNoise : register(s0);
struct Vertex {
    float4 position : SV_POSITION;
    float weight : TEXCOORD0;
    float2 uv : TEXCOORD1;
};
Vertex project(float3 samplePoint : POSITION) {
    float2 uv = samplePoint.xy;
    Vertex result = {float4(uv * float2(2,-2) + float2(-1,1), 0, 1),
                     samplePoint.z, uv * (2048.0 / scale)};
    return result;
}
float4 paint(Vertex v) : SV_TARGET {
    float value = elevation.Sample(wrapNoise, v.uv);
    float z = (pow(abs(value), power) * (1.0-low) + low) * amplitude;
    return float4(z.xxx, v.weight);
}
// 0x671080f3766141af, VS +4384 / PS +6776. Smooth the vertex mask
// before interpolation. Height and opacity vary independently.
struct CityVertex {
    float4 position : SV_POSITION;
    float2 data : TEXCOORD0;
};
CityVertex cityProject(float4 samplePoint : POSITION) {
    float w = saturate(samplePoint.w);
    CityVertex result = {float4(samplePoint.xy, .5, 1), float2(samplePoint.z, w*w*(3-2*w))};
    return result;
}
float4 cityPaint(CityVertex v) : SV_TARGET {
    return float4(v.data.xxx, v.data.y);
}
struct Screen {
    float4 position : SV_POSITION;
    float2 uv : TEXCOORD0;
};
Screen full(uint id : SV_VertexID) {
    float2 uv = float2((id << 1) & 2, id & 2);
    Screen result = {float4(uv * float2(2,-2) + float2(-1,1), 0, 1), uv};
    return result;
}
Texture2D<float2> water : register(t0);
Texture2D<float> ground : register(t1);
SamplerState pointClamp : register(s0);
SamplerState linearClamp : register(s1);
float2 delta() {
    uint x, y;
    water.GetDimensions(x, y);
    return 1.0 / float2(x,y);
}
float2 edges(Screen p) : SV_Target {
    float lo = 1, hi = 0;
    [loop] for (int y=-1; y<=1; ++y) {
        [loop] for (int x=-1; x<=1; ++x) {
            float h = water.SampleLevel(pointClamp, p.uv + float2(x,y) * delta(), 0).x;
            lo = min(lo, h);
            hi = max(hi, h);
        }
    }
    return float2(hi, lo != hi);
}
// The first channel carries the opacity-weighted water level. The second
// carries opacity itself. Fully opaque samples receive twice the weight.
float2 filterWater(float2 uv, bool resample, bool vertical, bool keep) {
    static const float2 corners[5] = {
        float2(-.5,-.5), float2(-.5,.5), float2(.5,-.5), float2(.5,.5), float2(0,0)};
    static const float taps[5] = {.055028,.244038,.401870,.244038,.055028};
    float2 sum = 0, weight = 0, solid = 0;
    [loop] for (int i=0; i<(resample ? 4 : 5); ++i) {
        float2 disp = resample ? corners[i] : vertical ? float2(0,i-2) : float2(i-2,0);
        float2 sample = water.SampleLevel(pointClamp, uv + disp * delta(), 0);
        float w = (resample ? 1 : taps[i]) * (sample.y == 1 ? 2 : 1);
        float2 f = float2(sample.y*w,w);
        sum += sample*f;
        weight += f;
        if (keep && (resample || i == 2) && sample.y == 1)
            solid += float2(sample.x,1);
    }
    if (solid.y > 0 && solid.x > 0) return float2(solid.x / solid.y, 1);
    return float2(weight.x > 0 ? sum.x / weight.x : sum.x, sum.y / weight.y);
}
float2 shrink(Screen p) : SV_Target { return filterWater(p.uv, true, false, true); }
float2 keepX(Screen p) : SV_Target { return filterWater(p.uv, false, false, true); }
float2 keepY(Screen p) : SV_Target { return filterWater(p.uv, false, true, true); }
float2 grow(Screen p) : SV_Target { return filterWater(p.uv, true, false, false); }
float2 blurX(Screen p) : SV_Target { return filterWater(p.uv, false, false, false); }
float2 blurY(Screen p) : SV_Target { return filterWater(p.uv, false, true, false); }
float raiseShore(Screen p) : SV_Target {
    float2 sample = water.SampleLevel(linearClamp, p.uv, 0);
    float h = ground.SampleLevel(pointClamp, p.uv, 0);
    return lerp(h, max(h, sample.x * 1000 - 499.5), sample.y);
}
)";

void check(HRESULT result) {
    if (FAILED(result)) {
        std::fprintf(stderr, "HRESULT 0x%08lx\n", result);
        throw std::runtime_error("Failed D3D11 operation");
    }
}

void read_exact(void* dst, size_t bytes) {
    if (std::fread(dst, 1, bytes, stdin) != bytes) throw std::runtime_error("Short input");
}

ComPtr<ID3DBlob> compile(const char* entry, const char* profile) {
    ComPtr<ID3DBlob> code, messages;
    HRESULT result = D3DCompile(source, sizeof(source)-1, nullptr, nullptr, nullptr, entry, profile,
                                0, 0, &code, &messages);
    if (messages) std::fwrite(messages->GetBufferPointer(), 1, messages->GetBufferSize(), stderr);
    check(result);
    return code;
}

using Texture = ComPtr<ID3D11Texture2D>;

Texture waterFix(ID3D11Device *dev, ID3D11DeviceContext *ctx, Texture ground, UINT side) {
    auto vs = compile("full", "vs_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    check(dev->CreateVertexShader(vs->GetBufferPointer(), vs->GetBufferSize(), nullptr, &vertex));
    ctx->VSSetShader(vertex.Get(), nullptr, 0);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    D3D11_SAMPLER_DESC sampler{};
    sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sampler.ComparisonFunc = D3D11_COMPARISON_NEVER;
    sampler.MaxLOD = D3D11_FLOAT32_MAX;
    sampler.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    ComPtr<ID3D11SamplerState> point, linear;
    check(dev->CreateSamplerState(&sampler, &point));
    sampler.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    check(dev->CreateSamplerState(&sampler, &linear));
    ctx->PSSetSamplers(0, 1, point.GetAddressOf());
    ctx->PSSetSamplers(1, 1, linear.GetAddressOf());
    std::vector<uint16_t> atlas(1024*1024);
    read_exact(atlas.data(), atlas.size()*sizeof(uint16_t));
    D3D11_SUBRESOURCE_DATA first{atlas.data(), 2048, 0};
    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = desc.Height = 1024;
    desc.ArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
    desc.Format = DXGI_FORMAT_R16_UNORM;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
    Texture input;
    check(dev->CreateTexture2D(&desc, &first, &input));
    ComPtr<ID3D11ShaderResourceView> surface;
    check(dev->CreateShaderResourceView(ground.Get(), nullptr, &surface));
    ctx->PSSetShaderResources(1, 1, surface.GetAddressOf());
    auto pass = [&](const char* name, UINT size, DXGI_FORMAT format=DXGI_FORMAT_R16G16_UNORM) {
        auto shader = compile(name, "ps_5_0");
        ComPtr<ID3D11PixelShader> pixel;
        check(dev->CreatePixelShader(shader->GetBufferPointer(), shader->GetBufferSize(), nullptr, &pixel));
        ctx->PSSetShader(pixel.Get(), nullptr, 0);
        desc.Width = desc.Height = size;
        desc.Format = format;
        Texture target;
        check(dev->CreateTexture2D(&desc, nullptr, &target));
        ComPtr<ID3D11RenderTargetView> rtv;
        check(dev->CreateRenderTargetView(target.Get(), nullptr, &rtv));
        ctx->OMSetRenderTargets(1, rtv.GetAddressOf(), nullptr);
        ComPtr<ID3D11ShaderResourceView> srv;
        check(dev->CreateShaderResourceView(input.Get(), nullptr, &srv));
        ctx->PSSetShaderResources(0, 1, srv.GetAddressOf());
        D3D11_VIEWPORT view{0,0,float(size),float(size),0,1};
        ctx->RSSetViewports(1, &view);
        ctx->Draw(3, 0);
        input = target;
    };
    pass("edges", 1024);
    pass("shrink", 512);
    pass("keepX", 512);
    pass("keepY", 512);
    pass("grow", 1024);
    pass("blurX", 1024);
    pass("blurY", 1024);
    pass("raiseShore", side, DXGI_FORMAT_R32_FLOAT);
    return input;
}

void bindNoise(ID3D11Device *dev, ID3D11DeviceContext *ctx) {
    Texture noise;
    D3D11_TEXTURE2D_DESC tex{};
    tex.ArraySize = tex.MipLevels = tex.SampleDesc.Count = 1;
    tex.Width = tex.Height = 2048;
    tex.Format = DXGI_FORMAT_R16_UNORM;
    tex.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    std::vector<uint16_t> samples(2048*2048);
    read_exact(samples.data(), samples.size()*sizeof(uint16_t));
    D3D11_SUBRESOURCE_DATA data{samples.data(), 4096, 0};
    check(dev->CreateTexture2D(&tex, &data, &noise));
    ComPtr<ID3D11ShaderResourceView> srv;
    check(dev->CreateShaderResourceView(noise.Get(), nullptr, &srv));
    ctx->PSSetShaderResources(0, 1, srv.GetAddressOf());
    D3D11_SAMPLER_DESC sampler{};
    sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    sampler.Filter = D3D11_FILTER_ANISOTROPIC;
    sampler.MaxAnisotropy = 16;
    sampler.MinLOD = -D3D11_FLOAT32_MAX;
    sampler.MaxLOD = D3D11_FLOAT32_MAX;
    sampler.ComparisonFunc = D3D11_COMPARISON_NEVER;
    ComPtr<ID3D11SamplerState> state;
    check(dev->CreateSamplerState(&sampler, &state));
    ctx->PSSetSamplers(0, 1, state.GetAddressOf());
}

void paintLayers(ID3D11Device *dev, ID3D11DeviceContext *ctx, Texture out,
                 UINT side, UINT layers, bool city) {
    auto vs = compile(city ? "cityProject" : "project", "vs_5_0");
    auto ps = compile(city ? "cityPaint" : "paint", "ps_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    ComPtr<ID3D11PixelShader> pixel;
    check(dev->CreateVertexShader(vs->GetBufferPointer(), vs->GetBufferSize(), nullptr, &vertex));
    check(dev->CreatePixelShader(ps->GetBufferPointer(), ps->GetBufferSize(), nullptr, &pixel));
    auto format = city ? DXGI_FORMAT_R32G32B32A32_FLOAT : DXGI_FORMAT_R32G32B32_FLOAT;
    D3D11_INPUT_ELEMENT_DESC layout = {"POSITION", 0, format, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0};
    ComPtr<ID3D11InputLayout> input;
    check(dev->CreateInputLayout(&layout, 1, vs->GetBufferPointer(), vs->GetBufferSize(), &input));
    ctx->IASetInputLayout(input.Get());
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(vertex.Get(), nullptr, 0);
    ctx->PSSetShader(pixel.Get(), nullptr, 0);

    ComPtr<ID3D11RenderTargetView> rtv;
    check(dev->CreateRenderTargetView(out.Get(), nullptr, &rtv));
    ctx->OMSetRenderTargets(1, rtv.GetAddressOf(), nullptr);
    if (!city) bindNoise(dev, ctx);
    D3D11_RASTERIZER_DESC raster{};
    raster.FillMode = D3D11_FILL_SOLID;
    raster.CullMode = D3D11_CULL_NONE;
    raster.DepthClipEnable = TRUE;
    ComPtr<ID3D11RasterizerState> rs;
    check(dev->CreateRasterizerState(&raster, &rs));
    ctx->RSSetState(rs.Get());
    D3D11_VIEWPORT view{0, 0, float(side), float(side), 0, 1};
    ctx->RSSetViewports(1, &view);
    D3D11_BLEND_DESC blend{};
    auto& rt = blend.RenderTarget[0];
    rt.BlendEnable = TRUE;
    rt.SrcBlend = rt.SrcBlendAlpha = D3D11_BLEND_SRC_ALPHA;
    rt.DestBlend = rt.DestBlendAlpha = city ? D3D11_BLEND_INV_SRC_ALPHA : D3D11_BLEND_ONE;
    rt.BlendOp = rt.BlendOpAlpha = D3D11_BLEND_OP_ADD;
    rt.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    ComPtr<ID3D11BlendState> add;
    check(dev->CreateBlendState(&blend, &add));
    ctx->OMSetBlendState(add.Get(), nullptr, 0xffffffff);
    ComPtr<ID3D11Buffer> cb;
    if (!city) {
        D3D11_BUFFER_DESC constant{};
        constant.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        constant.ByteWidth = 16;
        check(dev->CreateBuffer(&constant, nullptr, &cb));
        ctx->VSSetConstantBuffers(0, 1, cb.GetAddressOf());
        ctx->PSSetConstantBuffers(0, 1, cb.GetAddressOf());
    }
    UINT stride = city ? 16 : 12, offset = 0;
    for (UINT i = 0; i < layers; ++i) {
        UINT count;
        read_exact(&count, sizeof(count));
        if (!count || count % 3 || count > 4'000'000) throw std::runtime_error("Bad triangle count");
        if (!city) {
            float params[4];
            read_exact(params, sizeof(params));
            ctx->UpdateSubresource(cb.Get(), 0, nullptr, params, 0, 0);
        }
        std::vector<float> points(count * stride / sizeof(float));
        read_exact(points.data(), points.size()*sizeof(float));
        D3D11_BUFFER_DESC desc{};
        desc.BindFlags = D3D11_BIND_VERTEX_BUFFER;
        desc.ByteWidth = count*stride;
        D3D11_SUBRESOURCE_DATA vertices{points.data(), 0, 0};
        ComPtr<ID3D11Buffer> vb;
        check(dev->CreateBuffer(&desc, &vertices, &vb));
        ctx->IASetVertexBuffers(0, 1, vb.GetAddressOf(), &stride, &offset);
        ctx->Draw(count, 0);
    }
}

void render(UINT side, UINT layers, bool fixWater, bool city) {
    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &dev, nullptr, &ctx));
    D3D11_TEXTURE2D_DESC target{};
    target.Width = target.Height = side;
    target.ArraySize = target.MipLevels = target.SampleDesc.Count = 1;
    target.Format = DXGI_FORMAT_R32_FLOAT;
    target.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    ComPtr<ID3D11Texture2D> out, cpu;
    std::vector<float> base(side*side);
    read_exact(base.data(), base.size()*sizeof(float));
    D3D11_SUBRESOURCE_DATA first{base.data(), side*4, 0};
    check(dev->CreateTexture2D(&target, &first, &out));
    if (fixWater)
        out = waterFix(dev.Get(), ctx.Get(), out, side);
    else
        paintLayers(dev.Get(), ctx.Get(), out, side, layers, city);
    target.Usage = D3D11_USAGE_STAGING;
    target.BindFlags = 0;
    target.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    check(dev->CreateTexture2D(&target, nullptr, &cpu));
    ctx->CopyResource(cpu.Get(), out.Get());
    D3D11_MAPPED_SUBRESOURCE mapped{};
    check(ctx->Map(cpu.Get(), 0, D3D11_MAP_READ, 0, &mapped));
    for (UINT y = 0; y < side; ++y) {
        auto row = static_cast<const uint8_t*>(mapped.pData) + size_t(y)*mapped.RowPitch;
        if (std::fwrite(row, 4, side, stdout) != side) throw std::runtime_error("Short output");
    }
    ctx->Unmap(cpu.Get(), 0);
}
}

int main(int argc, char** argv) {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    try {
        UINT header[2];
        read_exact(header, sizeof(header));
        if (header[0] == 0 || header[0] > 4096 || header[1] > 256)
            throw std::runtime_error("Unexpected dimensions");
        const bool water = argc == 2 && !std::strcmp(argv[1], "water");
        const bool city = argc == 2 && !std::strcmp(argv[1], "city");
        if (argc > 1 && !water && !city) throw std::runtime_error("Unknown mode");
        render(header[0], header[1], water, city);
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
    return 0;
}
