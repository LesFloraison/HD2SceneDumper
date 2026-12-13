// Independent D3D11 rasterizer for ops 60 and 76. No game libraries or bytecode.
// Input stream: uint32 side, uint32 vertex count, followed by Vertex records.
// Output stream: side*side little-endian uint32 pixels, top row first.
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

void render(UINT side, const std::vector<Vertex>& vertices, bool height) {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &device, nullptr, &context));
    auto vs = compile("project", "vs_5_0");
    auto ps = compile(height ? "height" : "pack", "ps_5_0");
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
    context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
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

    D3D11_TEXTURE2D_DESC tex{};
    tex.Width = tex.Height = side;
    tex.MipLevels = tex.ArraySize = tex.SampleDesc.Count = 1;
    tex.Format = height ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R32_UINT;
    tex.BindFlags = D3D11_BIND_RENDER_TARGET;
    ComPtr<ID3D11Texture2D> target, staging;
    check(device->CreateTexture2D(&tex, nullptr, &target));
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
        rt.BlendOp = rt.BlendOpAlpha = D3D11_BLEND_OP_ADD;
        rt.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
        check(device->CreateBlendState(&settings, &blend));
        context->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
    }
    const float clear[] = {height ? 0.0f : float(0x1f07f), 0, 0, 0};
    context->ClearRenderTargetView(rtv.Get(), clear);
    context->Draw(static_cast<UINT>(vertices.size()), 0);
    tex.BindFlags = 0;
    tex.Usage = D3D11_USAGE_STAGING;
    tex.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    check(device->CreateTexture2D(&tex, nullptr, &staging));
    context->CopyResource(staging.Get(), target.Get());
    D3D11_MAPPED_SUBRESOURCE read{};
    check(context->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &read));
    for (UINT row = 0; row < side; ++row) {
        const auto* data = static_cast<const uint8_t*>(read.pData) + row * read.RowPitch;
        if (std::fwrite(data, sizeof(uint32_t), side, stdout) != side)
            throw std::runtime_error("Short pixel write");
    }
    context->Unmap(staging.Get(), 0);
}
}

int main(int argc, char** argv) try {
    bool height = argc == 2 && std::strcmp(argv[1], "height") == 0;
    if (argc != 1 && !height) throw std::runtime_error("Expected zero arguments or height");
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    uint32_t header[2]{};
    if (std::fread(header, sizeof(uint32_t), 2, stdin) != 2 ||
        header[0] == 0 || header[0] > 8192 || header[1] == 0 || header[1] > 3000000 || header[1] % 3)
        throw std::runtime_error("Invalid zone geometry header");
    std::vector<Vertex> vertices(header[1]);
    if (std::fread(vertices.data(), sizeof(Vertex), vertices.size(), stdin) != vertices.size())
        throw std::runtime_error("Missing zone geometry");
    render(header[0], vertices, height);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
