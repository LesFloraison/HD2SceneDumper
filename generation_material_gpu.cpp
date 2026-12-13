// Independent D3D11 rasterizer for ops 60, 63, 64, 76 and 92. No game libraries or bytecode.
// Input stream: uint32 side, uint32 vertex count, followed by Vertex records.
// Output: side^2 uint32 zone pixels, float32 heights for "height", or
// (side/4)^2 float32 filtered heights for "smooth", all top row first.
// The separate "quarter" mode reads the full float32 height surface directly.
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
struct Vertex {
    float x, y;                 // already in clip space
    float zone0, zone1, zone2;  // palette indices
    float u, v;
};

constexpr char source[] = R"(
struct Point {
    float4 position : SV_POSITION;
    float3 labels : TEXCOORD0;
    float2 uv : TEXCOORD1;
};
Point project(float2 position : POSITION, float3 labels : TEXCOORD0, float2 uv : TEXCOORD1) {
    Point p = {float4(position, 0.5, 1), labels, uv};
    return p;
}
float4 height(Point p) : SV_Target {
    return float4(p.labels.xxx, 1);
}
struct Screen {
    float4 pos : SV_Position;
    float2 uv : TEXCOORD;
};
Screen cover(uint i : SV_VertexID) {
    float2 uv = float2((i << 1) & 2, i & 2);
    Screen p = {float4(uv * float2(2,-2) + float2(-1,1), .5, 1), uv};
    return p;
}
Texture2D<float> plane : register(t0);
Texture2D<float> reduced : register(t1);
SamplerState linearClamp : register(s0);
float2 stepSize() {
    uint w, h;
    plane.GetDimensions(w, h);
    return 1.0 / float2(w,h);
}
float blur(float2 uv, bool vertical) {
    static const float2 taps[] = {float2(-4.30908, .055028), float2(-2.37532, .244038),
                                  float2(-.5, .40187), float2(1.37532, .244038),
                                  float2(3.30908, .055028)};
    float value = 0;
    [loop] for (int i=0; i < 5; ++i) {
        float2 delta = vertical ? float2(.5, taps[i].x) : float2(taps[i].x, .5);
        value += taps[i].y * plane.SampleLevel(linearClamp, uv + delta * stepSize(), 0);
    }
    return value;
}
float horizontal(Screen p) : SV_Target { return blur(p.uv, false); }
float vertical(Screen p) : SV_Target { return blur(p.uv, true); }
float reduce(Screen p) : SV_Target { return plane.SampleLevel(linearClamp, p.uv, 0); }
float combine(Screen p) : SV_Target {
    float a = plane.SampleLevel(linearClamp, p.uv, 0);
    float b = reduced.SampleLevel(linearClamp, p.uv, 0);
    return lerp(b, a, .5);
}
float quarter(Screen p) : SV_Target {
    float2 d = stepSize();
    float v = plane.SampleLevel(linearClamp, p.uv - d, 0);
    v += plane.SampleLevel(linearClamp, p.uv + d*float2(1,-1), 0);
    v += plane.SampleLevel(linearClamp, p.uv + d*float2(-1,1), 0);
    v += plane.SampleLevel(linearClamp, p.uv + d, 0);
    return v * .25;
}
// Independent analytic stamp shader. Shape buffers use 3 float4 records per
// stamp primitive. All positions, radii and distances here are in texels.
Buffer<float4> patches : register(t2);
Buffer<uint> neighbors : register(t3);
Texture2D<float> referenceHeight : register(t4);
Texture2D<float> flatten : register(t5);
Texture2D<float> stampNoise : register(t6);
SamplerState linearWrap : register(s1);

float2 lengthFactors(float2 v) {
    float d2 = dot(v, v);
    float inv = asfloat(0x5f375a86 - (asint(d2) >> 1));
    return float2(d2, inv * (1.5 - .5*d2*(inv*inv)));
}
float approxLength(float2 v) {
    float2 factors = lengthFactors(v);
    return factors.x * factors.y;
}
float2 direction(float2 v) { return v * (1 / approxLength(v)); }
float2 turn(float2 p, float angle) {
    float s, c;
    sincos(angle, s, c);
    return float2(c*p.x-s*p.y, c*p.y+s*p.x);
}
float2 boxDistance(float2 p, float4 box, float angle, out bool inside) {
    float2 q = turn(p-box.xy, angle);
    inside = all(abs(q) <= box.zw);
    float2 a = clamp(q, -box.zw, box.zw);
    return lengthFactors(p - (box.xy + turn(a, -angle)));
}
float signedAngle(float2 axis, float2 ray) {
    return atan2(axis.x*ray.x-axis.y*ray.y, dot(axis.yx, ray));
}
float occlusion(float2 center, float2 ray, float2 gap, float2 p, uint index) {
    float4 body = patches[3*index];
    float4 props = patches[3*index+1];
    bool inside;
    // Keep rectangle distances in factored form for the final fused sum.
    float span;
    if (props.w == 0) {
        float d = approxLength(body.xy-p);
        span = mad(gap.x, gap.y, d-body.z);
        inside = d <= body.z;
    } else {
        float2 other = boxDistance(p, body, props.y, inside);
        span = mad(other.x, other.y, gap.x*gap.y);
    }
    if (inside) return 0;
    float ratio = 1-(1-saturate((gap.x*gap.y)/span));
    float limit = 1-ratio*ratio;
    float2 axis = direction(body.xy-center);
    float2 tangent = float2(-axis.x, axis.y) - 4.371139e-8*axis.yx;
    float2 edge = direction(body.yx + tangent*max(body.z,body.w) - center.yx);
    float arc = signedAngle(axis, edge);
    if (dot(tangent, ray) < 0)
        ray = turn(ray, 2*signedAngle(axis, ray));
    float t = 1-saturate((arc-signedAngle(axis,ray))/(arc+1.570796326795));
    return lerp(limit, 1, 1-t*t);
}
float fade(float t) {
    t = saturate(t);
    return 1-(t*t)*(3-2*t);
}
float4 stamp(Point input) : SV_Target {
    uint index = uint(input.labels.x);
    float2 p = input.uv;
    float4 body = patches[3*index];
    float4 props = patches[3*index+1];
    float4 skirt = patches[3*index+2];
    float2 delta = p-body.xy;
    float2 gap;
    float w;
    bool blend;
    if (props.w == 0) {
        // The falloff uses XY order. Occlusion measures the same distance in
        // YX order. Holding both is significant with fused multiply-add.
        float edge = approxLength(body.xy-p) - body.z;
        w = props.z * fade(edge/(skirt.x-body.z));
        blend = edge > 0;
        gap = float2(approxLength(delta.yx) - body.z, 1);
    } else {
        float2 local = turn(delta, props.y);
        float2 t = (abs(local)-body.zw)/skirt.xy;
        w = props.z * (fade(t.x)*fade(t.y));
        bool inside;
        gap = boxDistance(p, body, props.y, inside);
        blend = dot(p-local, p-local) >= .01;
    }
    if (blend) {
        float2 ray = direction(delta.yx);
        float least = 1;
        [loop] for (uint j = uint(skirt.z); j < uint(skirt.w); ++j)
            least = min(least, occlusion(body.xy, ray, gap, p, neighbors[j]));
        float inverse = 1-least;
        float t = 1-inverse;
        float a = inverse*t;
        float k = t+a*(1+.5213624835*a);
        w *= k*k;
    }
    float2 uv = p * float2(1./4096,-1./4096) + float2(0,1);
    float m = 1-flatten.SampleLevel(linearClamp, uv, 0);
    w = lerp(w * (m*m*(3-2*m)), w, pow(saturate(w),16));
    float dz = max(.001, abs(props.x-referenceHeight.SampleLevel(linearClamp, uv, 0)));
    float3 weights = min(1, float3(1,5,10)/dz);
    float sum = max(.001, weights.x+weights.y);
    float n = stampNoise.SampleLevel(linearWrap, p*.005, 0);
    n = lerp(n, stampNoise.SampleLevel(linearWrap, p*.0025, 0), weights.y/sum);
    n = lerp(n, stampNoise.SampleLevel(linearWrap, p*.00125, 0), weights.z/(sum+weights.z));
    return float4(props.xxx, w*lerp(n, 1, w*w));
}

void exchange(inout uint a, inout uint b, inout float wa, inout float wb) {
    if (a >= b) {
        uint id = a;
        a = b;
        b = id;
        float x = wa;
        wa = wb;
        wb = x;
    }
}
uint pack(Point p) : SV_Target {
    float2 uv = saturate(p.uv);
    float t = uv.x + uv.y;
    float3 w = t > 1 ? float3(0, uv / t) : float3(1 - t, uv);
    uint3 id = uint3(p.labels + 0.5);
    if (id.x == id.y) { w.x += w.y; w.y = 0; id.y = 0; }
    if (id.x == id.z) { w.x += w.z; w.z = 0; id.z = 0; }
    if (id.y == id.z) { w.y += w.z; w.z = 0; id.z = 0; }
    exchange(id.z, id.y, w.z, w.y);
    exchange(id.y, id.x, w.y, w.x);
    exchange(id.z, id.y, w.z, w.y);
    uint2 weights = uint2(31 * saturate(w.zy));
    return id.z << 27 | id.y << 22 | id.x << 17 | weights.x << 12 | weights.y << 7 | 127;
}
)";

void check(HRESULT result) {
    if (FAILED(result)) {
        std::fprintf(stderr, "HRESULT 0x%08lx\n", static_cast<unsigned long>(result));
        throw std::runtime_error("D3D11 call failed");
    }
}

ComPtr<ID3DBlob> compile(const char* entry, const char* profile) {
    ComPtr<ID3DBlob> code, messages;
    HRESULT hr = D3DCompile(source, sizeof(source)-1, nullptr, nullptr, nullptr, entry, profile,
                            0, 0, &code, &messages);
    if (messages) std::fwrite(messages->GetBufferPointer(), 1, messages->GetBufferSize(), stderr);
    check(hr);
    return code;
}

using Surface = ComPtr<ID3D11Texture2D>;

Surface smooth(ID3D11Device* dev, ID3D11DeviceContext* ctx, Surface full, UINT side,
               bool quarter, bool blur = true) {
    auto code = compile("cover", "vs_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &vertex));
    ctx->VSSetShader(vertex.Get(), nullptr, 0);
    ctx->IASetInputLayout(nullptr);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffff);
    D3D11_SAMPLER_DESC desc{};
    desc.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    desc.AddressU = desc.AddressV = desc.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    desc.ComparisonFunc = D3D11_COMPARISON_NEVER;
    desc.MaxLOD = D3D11_FLOAT32_MAX;
    ComPtr<ID3D11SamplerState> linear;
    check(dev->CreateSamplerState(&desc, &linear));
    ctx->PSSetSamplers(0, 1, linear.GetAddressOf());
    auto pass = [&](const char* entry, UINT size, Surface input, Surface other = nullptr) {
        D3D11_TEXTURE2D_DESC tex;
        input->GetDesc(&tex);
        tex.Width = tex.Height = size;
        Surface output;
        check(dev->CreateTexture2D(&tex, nullptr, &output));
        ComPtr<ID3D11RenderTargetView> rtv;
        check(dev->CreateRenderTargetView(output.Get(), nullptr, &rtv));
        ctx->OMSetRenderTargets(1, rtv.GetAddressOf(), nullptr);
        ComPtr<ID3D11ShaderResourceView> a, b;
        check(dev->CreateShaderResourceView(input.Get(), nullptr, &a));
        if (other) check(dev->CreateShaderResourceView(other.Get(), nullptr, &b));
        ID3D11ShaderResourceView* views[] = {a.Get(), b.Get()};
        ctx->PSSetShaderResources(0, 2, views);
        D3D11_VIEWPORT viewport{0, 0, float(size), float(size), 0, 1};
        ctx->RSSetViewports(1, &viewport);
        auto shader = compile(entry, "ps_5_0");
        ComPtr<ID3D11PixelShader> pixel;
        check(dev->CreatePixelShader(shader->GetBufferPointer(), shader->GetBufferSize(), nullptr, &pixel));
        ctx->PSSetShader(pixel.Get(), nullptr, 0);
        ctx->Draw(3, 0);
        return output;
    };
    if (!blur) return pass("quarter", side/4, full);
    full = pass("vertical", side, pass("horizontal", side, full));
    Surface half = pass("reduce", side/2, full);
    half = pass("vertical", side/2, pass("horizontal", side/2, half));
    Surface fourth = pass("reduce", side/4, half);
    fourth = pass("vertical", side/4, pass("horizontal", side/4, fourth));
    Surface eighth = pass("reduce", side/8, fourth);
    eighth = pass("vertical", side/8, pass("horizontal", side/8, eighth));
    // height_blend binds input_texture2 and input_texture3 to t0 and t1.
    Surface combined = pass("combine", side, fourth, eighth);
    return quarter ? pass("quarter", side/4, combined) : combined;
}

void stampInputs(ID3D11Device* dev, ID3D11DeviceContext* ctx, Surface target, UINT count) {
    auto read = [](size_t size) {
        std::vector<uint8_t> data(size);
        if (size && std::fread(data.data(), 1, size, stdin) != size)
            throw std::runtime_error("Missing stamp data");
        return data;
    };
    auto buffer = [&](UINT elements, DXGI_FORMAT format, UINT stride, std::vector<uint8_t> data) {
        D3D11_BUFFER_DESC desc{};
        desc.ByteWidth = elements * stride;
        desc.Usage = D3D11_USAGE_IMMUTABLE;
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        D3D11_SUBRESOURCE_DATA initial{data.data(), 0, 0};
        ComPtr<ID3D11Buffer> buf;
        check(dev->CreateBuffer(&desc, &initial, &buf));
        D3D11_SHADER_RESOURCE_VIEW_DESC info{};
        info.ViewDimension = D3D11_SRV_DIMENSION_BUFFER;
        info.Format = format;
        info.Buffer.NumElements = elements;
        ComPtr<ID3D11ShaderResourceView> view;
        check(dev->CreateShaderResourceView(buf.Get(), &info, &view));
        return view;
    };
    auto load = [&](UINT width, DXGI_FORMAT format, UINT step) {
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = desc.Height = width;
        desc.Format = format;
        desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        desc.Usage = D3D11_USAGE_IMMUTABLE;
        auto data = read(width*width*step);
        D3D11_SUBRESOURCE_DATA initial{data.data(), width*step, 0};
        Surface texture;
        check(dev->CreateTexture2D(&desc, &initial, &texture));
        ComPtr<ID3D11ShaderResourceView> view;
        check(dev->CreateShaderResourceView(texture.Get(), nullptr, &view));
        return view;
    };
    auto shapes = buffer(count*3, DXGI_FORMAT_R32G32B32A32_FLOAT, 16, read(count*48));
    uint32_t links;
    if (std::fread(&links, 4, 1, stdin) != 1 || links > count*count)
        throw std::runtime_error("Invalid stamp link count");
    auto indices = buffer(links ? links : 1, DXGI_FORMAT_R32_UINT, 4,
                           links ? read(links*4) : std::vector<uint8_t>(4));
    ctx->UpdateSubresource(target.Get(), 0, nullptr, read(4096u*4096*4).data(), 4096*4, 0);
    auto height = load(1024, DXGI_FORMAT_R32_FLOAT, 4);
    auto lookup = load(512, DXGI_FORMAT_R8_UNORM, 1);
    auto noise = load(128, DXGI_FORMAT_R8_UNORM, 1);
    ID3D11ShaderResourceView* views[] = {shapes.Get(), indices.Get(), height.Get(), lookup.Get(), noise.Get()};
    ctx->PSSetShaderResources(2, 5, views);
    D3D11_SAMPLER_DESC desc{};
    desc.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    desc.ComparisonFunc = D3D11_COMPARISON_NEVER;
    desc.MaxLOD = D3D11_FLOAT32_MAX;
    for (UINT i = 0; i < 2; ++i) {
        desc.AddressU = desc.AddressV = desc.AddressW = i ? D3D11_TEXTURE_ADDRESS_WRAP : D3D11_TEXTURE_ADDRESS_CLAMP;
        ComPtr<ID3D11SamplerState> state;
        check(dev->CreateSamplerState(&desc, &state));
        ctx->PSSetSamplers(i, 1, state.GetAddressOf());
    }
}

void writePixels(ID3D11Device* device, ID3D11DeviceContext* context, Surface target) {
    Surface staging;
    D3D11_TEXTURE2D_DESC tex;
    target->GetDesc(&tex);
    tex.BindFlags = 0;
    tex.Usage = D3D11_USAGE_STAGING;
    tex.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    check(device->CreateTexture2D(&tex, nullptr, &staging));
    context->CopyResource(staging.Get(), target.Get());
    D3D11_MAPPED_SUBRESOURCE read{};
    check(context->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &read));
    for (UINT row = 0; row < tex.Height; ++row) {
        const auto* data = static_cast<const uint8_t*>(read.pData) + row * read.RowPitch;
        if (std::fwrite(data, sizeof(uint32_t), tex.Width, stdout) != tex.Width)
            throw std::runtime_error("Short pixel write");
    }
    context->Unmap(staging.Get(), 0);
}

void render(UINT side, const std::vector<Vertex>& vertices, bool height, bool filtered, bool quarter, bool stamp) {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &device, nullptr, &context));
    context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    D3D11_TEXTURE2D_DESC tex{};
    tex.Width = tex.Height = side;
    tex.MipLevels = tex.ArraySize = tex.SampleDesc.Count = 1;
    tex.Format = height ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R32_UINT;
    tex.BindFlags = D3D11_BIND_RENDER_TARGET;
    if (filtered) tex.BindFlags |= D3D11_BIND_SHADER_RESOURCE;
    Surface target;
    if (vertices.empty()) {
        std::vector<float> data(side*side);
        if (std::fread(data.data(), sizeof(float), data.size(), stdin) != data.size())
            throw std::runtime_error("Incomplete full-size heightmap");
        D3D11_SUBRESOURCE_DATA initial{data.data(), side*4, 0};
        check(device->CreateTexture2D(&tex, &initial, &target));
        target = smooth(device.Get(), context.Get(), target, side, true, false);
        return writePixels(device.Get(), context.Get(), target);
    }
    auto vs = compile("project", "vs_5_0");
    auto ps = compile(stamp ? "stamp" : height ? "height" : "pack", "ps_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    ComPtr<ID3D11PixelShader> pixel;
    check(device->CreateVertexShader(vs->GetBufferPointer(), vs->GetBufferSize(), nullptr, &vertex));
    check(device->CreatePixelShader(ps->GetBufferPointer(), ps->GetBufferSize(), nullptr, &pixel));
    context->VSSetShader(vertex.Get(), nullptr, 0);
    context->PSSetShader(pixel.Get(), nullptr, 0);
    D3D11_INPUT_ELEMENT_DESC desc[] = {
        {"POSITION", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
        {"TEXCOORD", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 8, D3D11_INPUT_PER_VERTEX_DATA, 0},
        {"TEXCOORD", 1, DXGI_FORMAT_R32G32_FLOAT, 0, 20, D3D11_INPUT_PER_VERTEX_DATA, 0},
    };
    ComPtr<ID3D11InputLayout> layout;
    check(device->CreateInputLayout(desc, 3, vs->GetBufferPointer(), vs->GetBufferSize(), &layout));
    context->IASetInputLayout(layout.Get());
    D3D11_BUFFER_DESC vb{};
    vb.ByteWidth = static_cast<UINT>(vertices.size() * sizeof(Vertex));
    vb.Usage = D3D11_USAGE_IMMUTABLE;
    vb.BindFlags = D3D11_BIND_VERTEX_BUFFER;
    D3D11_SUBRESOURCE_DATA initial{vertices.data(), 0, 0};
    ComPtr<ID3D11Buffer> buffer;
    check(device->CreateBuffer(&vb, &initial, &buffer));
    UINT stride = sizeof(Vertex), offset = 0;
    context->IASetVertexBuffers(0, 1, buffer.GetAddressOf(), &stride, &offset);
    D3D11_RASTERIZER_DESC rs{};
    rs.FillMode = D3D11_FILL_SOLID;
    rs.CullMode = D3D11_CULL_NONE;
    rs.DepthClipEnable = TRUE;
    ComPtr<ID3D11RasterizerState> raster;
    check(device->CreateRasterizerState(&rs, &raster));
    context->RSSetState(raster.Get());
    D3D11_VIEWPORT viewport{0, 0, static_cast<float>(side), static_cast<float>(side), 0, 1};
    context->RSSetViewports(1, &viewport);

    check(device->CreateTexture2D(&tex, nullptr, &target));
    if (stamp) stampInputs(device.Get(), context.Get(), target, static_cast<UINT>(vertices.size()/6));
    ComPtr<ID3D11RenderTargetView> rtv;
    check(device->CreateRenderTargetView(target.Get(), nullptr, &rtv));
    context->OMSetRenderTargets(1, rtv.GetAddressOf(), nullptr);
    ComPtr<ID3D11BlendState> blend;
    if (height) {
        D3D11_BLEND_DESC settings{};
        auto& rt = settings.RenderTarget[0];
        rt.BlendEnable = TRUE;
        rt.SrcBlend = D3D11_BLEND_SRC_ALPHA;
        rt.SrcBlendAlpha = rt.DestBlendAlpha = rt.DestBlend = D3D11_BLEND_ONE;
        if (stamp) rt.DestBlend = D3D11_BLEND_INV_SRC_ALPHA;
        rt.BlendOp = rt.BlendOpAlpha = D3D11_BLEND_OP_ADD;
        rt.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
        check(device->CreateBlendState(&settings, &blend));
        context->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
    }
    const float clear[] = {height ? 0.0f : float(0x1f07f), 0, 0, 0};
    if (!stamp) context->ClearRenderTargetView(rtv.Get(), clear);
    context->Draw(static_cast<UINT>(vertices.size()), 0);
    if (filtered) target = smooth(device.Get(), context.Get(), target, side, quarter);
    writePixels(device.Get(), context.Get(), target);
}
}

int main(int argc, char** argv) try {
    bool quarter = argc == 2 && std::strcmp(argv[1], "smooth") == 0;
    bool filtered = quarter || (argc == 2 && std::strcmp(argv[1], "smooth-full") == 0);
    bool stamp = argc == 2 && std::strcmp(argv[1], "stamp") == 0;
    bool height = filtered || stamp || (argc == 2 && std::strcmp(argv[1], "height") == 0);
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    if (argc == 2 && std::strcmp(argv[1], "quarter") == 0) {
        render(4096, {}, true, true, true, false);
        return 0;
    }
    if (argc != 1 && !height)
        throw std::runtime_error("Expected height, stamp, smooth, smooth-full, quarter, or no arguments");
    uint32_t header[2]{};
    if (std::fread(header, sizeof(uint32_t), 2, stdin) != 2 ||
        header[0] == 0 || header[0] > 8192 || header[1] == 0 || header[1] > 3000000 || header[1] % 3)
        throw std::runtime_error("Invalid zone geometry header");
    std::vector<Vertex> vertices(header[1]);
    if (std::fread(vertices.data(), sizeof(Vertex), vertices.size(), stdin) != vertices.size())
        throw std::runtime_error("Missing zone geometry");
    if (filtered && header[0] % 8) throw std::runtime_error("Smooth requires a multiple of eight");
    if (stamp && (header[0] != 4096 || header[1] % 6 || header[1] > 4096*6))
        throw std::runtime_error("Invalid stamp geometry header");
    render(header[0], vertices, height, filtered, quarter, stamp);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
