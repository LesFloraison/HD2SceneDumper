// Independent D3D11 tessellated height patch pass. Only locally decoded textures,
// placements and the full resolution float height field are accepted.
#include <d3d11.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <io.h>
#include <stdexcept>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "d3dcompiler.lib")
using Microsoft::WRL::ComPtr;

namespace {
constexpr char shader[] = R"(
cbuffer Placement : register(b0) {
    float4 axisX;
    float4 axisY;
    float width;
    float inverseResolution;
    float chunk;
    float count;
};
struct Vertex {
    float4 position : SV_POSITION;
    float2 uv : TEXCOORD;
};
Vertex project(float2 input : POSITION, uint id : SV_InstanceID) {
    uint chunks = uint(count);
    uint2 cell = uint2(id % chunks, id / chunks);
    precise float2 center = 0.25;
    for (uint bit = chunks >> 1; bit != 0; bit >>= 1) {
        center += (float2((cell & bit) != 0) - 0.5) * (chunk * bit);
    }
    float2 local = (input-0.5)*chunk + center;
    local -= 0.5 * ((1+inverseResolution)*width*inverseResolution);
    float2 normal = local / (width * 0.5) * 0.5 + 0.5;
    float2 uv = normal * (1-inverseResolution) + inverseResolution * 0.5;
    float4 localPos = float4(local, 0, 1);
    float2 world = float2(dot(localPos,axisX),dot(localPos,axisY));
    Vertex v = {float4(world*(1.0/1024), 0.5, 1), float2(uv.x, 1-uv.y)};
    return v;
}
Texture2D<float> heights : register(t0);
SamplerState linearClamp : register(s0);
float add_height(Vertex v) : SV_Target {
    precise float z = heights.Sample(linearClamp, v.uv) * 1000;
    precise float result = z - 500;
    return result;
}
Vertex fullscreen(uint id : SV_VertexID) {
    float2 uv = float2((id << 1) & 2, id & 2);
    Vertex v = {float4(uv * float2(2,-2) + float2(-1,1), 0, 1), uv};
    return v;
}
float encode(Vertex v) : SV_Target {
    return saturate(mad(heights.Sample(linearClamp,v.uv), .001, .5));
}
float lookup(float x, float y) {
    return heights.SampleLevel(linearClamp, float2(x,y) / 2048, 0);
}
float4 vista(Vertex v) : SV_Target {
    // The centre two Catmull-Rom taps share one hardware linear sample.
    float2 pixel = mad(v.uv - 0.5, 2048.0 / 40000, 0.5) * 2048;
    float2 mid = floor(pixel - 0.5) + 0.5;
    float2 t = pixel - mid;
    float2 t2 = t*t;
    float2 left = t * mad(t, mad(t,-0.5,1), -0.5);
    float2 right = t2 * mad(t,0.5,-0.5);
    float2 w = mad(t2, mad(t,1.5,-2.5),1);
    float2 p = mad(t, mad(t,-1.5,2),0.5);
    w = mad(t,p,w);
    float2 center = mid + t*p / w;
    float2 a = mid - 1, b = mid + 2;
    float h = (left.x * lookup(a.x,a.y)) * left.y;
    h = mad(w.x * lookup(center.x,a.y), left.y, h);
    h = mad(right.x * lookup(b.x,a.y), left.y, h);
    h = mad(left.x * lookup(a.x,center.y), w.y, h);
    h = mad(w.x * lookup(center.x,center.y), w.y, h);
    h = mad(right.x * lookup(b.x,center.y), w.y, h);
    h = mad(left.x * lookup(a.x,b.y), right.y, h);
    h = mad(w.x * lookup(center.x,b.y), right.y, h);
    h = mad(right.x * lookup(b.x,b.y), right.y, h);
    float r = length(mad(v.uv, float2(2048,-2048),float2(-1024,1024)));
    float f = saturate((r-axisX.x) / axisX.y);
    return float4(mad(h-0.5,20000,-5).xxx, f*f*(3-2*f));
}
)";

void require(bool condition, const char* reason) {
    if (!condition) throw std::runtime_error(reason);
}
void check(HRESULT code) {
    if (FAILED(code)) {
        std::fprintf(stderr, "D3D11 error %lx\n", code);
        throw std::runtime_error("GPU operation failed");
    }
}
template<typename T> void read(T* destination, size_t n) {
    require(std::fread(destination, sizeof(T), n, stdin) == n, "Short height patch stream");
}
ComPtr<ID3DBlob> compile(const char* entry, const char* profile) {
    ComPtr<ID3DBlob> result, messages;
    auto status = D3DCompile(shader, sizeof(shader)-1, nullptr, nullptr, nullptr, entry,
                             profile, 0, 0, &result, &messages);
    if (messages) std::fwrite(messages->GetBufferPointer(), 1, messages->GetBufferSize(), stderr);
    check(status);
    return result;
}
struct Grid {
    ComPtr<ID3D11Buffer> vb, ib;
    UINT n = 0;
    void init(ID3D11Device* device, UINT cells) {
        std::vector<float> vertices;
        std::vector<uint16_t> indices;
        float step = 1.0f / cells, y = 0;
        for (UINT row = 0; row <= cells; ++row, y += step) {
            float x = 0;
            for (UINT col = 0; col <= cells; ++col, x += step) {
                vertices.insert(vertices.end(), {x, y});
                if (col == cells || row == cells) continue;
                UINT a = row*(cells+1)+col, b = a+cells+1;
                for (UINT v : {a, b, a+1, a+1, b, b+1}) indices.push_back(uint16_t(v));
            }
        }
        D3D11_BUFFER_DESC desc{};
        desc.Usage = D3D11_USAGE_IMMUTABLE;
        desc.BindFlags = D3D11_BIND_VERTEX_BUFFER;
        desc.ByteWidth = UINT(sizeof(float)*vertices.size());
        D3D11_SUBRESOURCE_DATA init{vertices.data()};
        check(device->CreateBuffer(&desc, &init, &vb));
        n = UINT(indices.size());
        desc.BindFlags = D3D11_BIND_INDEX_BUFFER;
        desc.ByteWidth = UINT(sizeof(uint16_t)*n);
        init.pSysMem = indices.data();
        check(device->CreateBuffer(&desc, &init, &ib));
    }
};
struct Tile {
    UINT cells, count;
    ComPtr<ID3D11ShaderResourceView> view;
    float args[4];
    void load(ID3D11Device* dev) {
        UINT size;
        read(&size, 1);
        require(size >= 2 && size <= 4096, "Invalid tile dimensions");
        count = 1;
        cells = size;
        while (cells > 32 && !(cells & 1)) {
            cells /= 2;
            count *= 2;
        }
        require(cells <= 64, "Unsupported height patch subdivision");
        std::vector<std::vector<uint16_t>> pixels;
        std::vector<D3D11_SUBRESOURCE_DATA> levels;
        for (UINT n = size; n; n /= 2) {
            auto& level = pixels.emplace_back(n*n);
            read(level.data(), n*n);
            levels.push_back({level.data(), 2*n, 0});
        }
        D3D11_TEXTURE2D_DESC t{};
        t.Width = t.Height = size;
        t.MipLevels = UINT(levels.size());
        t.ArraySize = t.SampleDesc.Count = 1;
        t.Format = DXGI_FORMAT_R16_UNORM;
        t.Usage = D3D11_USAGE_IMMUTABLE;
        t.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        ComPtr<ID3D11Texture2D> asset;
        check(dev->CreateTexture2D(&t, levels.data(), &asset));
        check(dev->CreateShaderResourceView(asset.Get(), nullptr, &view));
        args[0] = (size-1)*0.5f;
        args[1] = 1.f/size;
        args[2] = (float(size)/float(size-1))*args[0]/count;
        args[3] = float(count);
    }
};
void process(bool encode, bool vista) {
    uint32_t header[3];
    read(header, 3);
    UINT side = header[0];
    require(side == 4096 && header[1] <= 4096 && header[2] <= 32768, "Invalid patch dimensions");
    std::vector<float> base(side*side);
    read(base.data(), base.size());
    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &dev, nullptr, &ctx));
    D3D11_TEXTURE2D_DESC out{};
    out.Width = out.Height = side;
    out.MipLevels = out.ArraySize = out.SampleDesc.Count = 1;
    out.Format = DXGI_FORMAT_R32_FLOAT;
    out.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    D3D11_SUBRESOURCE_DATA init{base.data(), side*4};
    ComPtr<ID3D11Texture2D> surface;
    check(dev->CreateTexture2D(&out, &init, &surface));
    ComPtr<ID3D11RenderTargetView> target;
    check(dev->CreateRenderTargetView(surface.Get(), nullptr, &target));
    ctx->OMSetRenderTargets(1, target.GetAddressOf(), nullptr);
    auto code = compile("project", "vs_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    ComPtr<ID3D11PixelShader> pixel;
    check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &vertex));
    const D3D11_INPUT_ELEMENT_DESC attr = {"POSITION", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 0,
                                          D3D11_INPUT_PER_VERTEX_DATA, 0};
    ComPtr<ID3D11InputLayout> layout;
    check(dev->CreateInputLayout(&attr, 1, code->GetBufferPointer(), code->GetBufferSize(), &layout));
    code = compile("add_height", "ps_5_0");
    check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &pixel));
    ctx->IASetInputLayout(layout.Get());
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(vertex.Get(), nullptr, 0);
    ctx->PSSetShader(pixel.Get(), nullptr, 0);
    D3D11_SAMPLER_DESC sampling{};
    sampling.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    sampling.AddressU = sampling.AddressV = sampling.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sampling.MaxLOD = D3D11_FLOAT32_MAX;
    sampling.ComparisonFunc = D3D11_COMPARISON_NEVER;
    ComPtr<ID3D11SamplerState> sampler;
    check(dev->CreateSamplerState(&sampling, &sampler));
    ctx->PSSetSamplers(0, 1, sampler.GetAddressOf());
    D3D11_RASTERIZER_DESC raster{};
    raster.FillMode = D3D11_FILL_SOLID;
    raster.CullMode = D3D11_CULL_NONE;
    raster.DepthClipEnable = TRUE;
    ComPtr<ID3D11RasterizerState> rs;
    check(dev->CreateRasterizerState(&raster, &rs));
    ctx->RSSetState(rs.Get());
    D3D11_VIEWPORT vp{0, 0, float(side), float(side), 0, 1};
    ctx->RSSetViewports(1, &vp);
    D3D11_BLEND_DESC add{};
    auto& channel = add.RenderTarget[0];
    channel.BlendEnable = TRUE;
    channel.SrcBlend = channel.DestBlend = channel.SrcBlendAlpha = channel.DestBlendAlpha = D3D11_BLEND_ONE;
    channel.BlendOp = channel.BlendOpAlpha = D3D11_BLEND_OP_ADD;
    channel.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_RED;
    ComPtr<ID3D11BlendState> blend;
    check(dev->CreateBlendState(&add, &blend));
    ctx->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
    D3D11_BUFFER_DESC desc{};
    desc.ByteWidth = 12*sizeof(float);
    desc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    ComPtr<ID3D11Buffer> constants;
    check(dev->CreateBuffer(&desc, nullptr, &constants));
    ctx->VSSetConstantBuffers(0, 1, constants.GetAddressOf());
    Grid grids[65]{};
    std::vector<Tile> tiles(header[1]);
    for (auto& tile : tiles) tile.load(dev.Get());
    for (UINT index = 0; index < header[2]; ++index) {
        uint32_t id;
        float args[12];
        read(&id, 1);
        require(id < tiles.size(), "Invalid height patch texture");
        read(args, 8);
        auto& tile = tiles[id];
        std::copy_n(tile.args, 4, args+8);
        ctx->UpdateSubresource(constants.Get(), 0, nullptr, args, 0, 0);
        auto& mesh = grids[tile.cells];
        if (!mesh.n) mesh.init(dev.Get(), tile.cells);
        UINT stride = 8, offset = 0;
        ctx->IASetVertexBuffers(0, 1, mesh.vb.GetAddressOf(), &stride, &offset);
        ctx->IASetIndexBuffer(mesh.ib.Get(), DXGI_FORMAT_R16_UINT, 0);
        ctx->PSSetShaderResources(0, 1, tile.view.GetAddressOf());
        ctx->DrawIndexedInstanced(mesh.n, tile.count*tile.count, 0, 0, 0);
    }
    if (encode || vista) {
        code = compile("fullscreen", "vs_5_0");
        check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, vertex.ReleaseAndGetAddressOf()));
        ctx->IASetInputLayout(nullptr);
        ctx->VSSetShader(vertex.Get(), nullptr, 0);
    }
    if (vista) {
        float args[12]{};
        uint16_t z;
        read(args, 2);
        read(&z, 1);
        require(args[0] >= 0 && args[1] > 0, "Invalid vista blend radii");
        ctx->UpdateSubresource(constants.Get(), 0, nullptr, args, 0, 0);
        ctx->PSSetConstantBuffers(0, 1, constants.GetAddressOf());
        auto local = out;
        local.Width = local.Height = 2048;
        local.Format = DXGI_FORMAT_R16_UNORM;
        local.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        local.Usage = D3D11_USAGE_IMMUTABLE;
        std::vector<uint16_t> plane(local.Width*local.Height, z);
        D3D11_SUBRESOURCE_DATA pixels{plane.data(), local.Width*2};
        ComPtr<ID3D11Texture2D> tex;
        ComPtr<ID3D11ShaderResourceView> view;
        check(dev->CreateTexture2D(&local, &pixels, &tex));
        check(dev->CreateShaderResourceView(tex.Get(), nullptr, &view));
        code = compile("vista", "ps_5_0");
        check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, pixel.ReleaseAndGetAddressOf()));
        ctx->PSSetShader(pixel.Get(), nullptr, 0);
        ctx->PSSetShaderResources(0, 1, view.GetAddressOf());
        channel.SrcBlend = D3D11_BLEND_SRC_ALPHA;
        channel.DestBlend = D3D11_BLEND_INV_SRC_ALPHA;
        check(dev->CreateBlendState(&add, blend.ReleaseAndGetAddressOf()));
        ctx->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
        ctx->Draw(3, 0);
    }
    if (encode) {
        code = compile("encode", "ps_5_0");
        check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, pixel.ReleaseAndGetAddressOf()));
        ctx->PSSetShader(pixel.Get(), nullptr, 0);
        ctx->OMSetBlendState(nullptr, nullptr, 0xffffffff);
        ComPtr<ID3D11ShaderResourceView> source;
        check(dev->CreateShaderResourceView(surface.Get(), nullptr, &source));
        out.Format = DXGI_FORMAT_R16_UNORM;
        check(dev->CreateTexture2D(&out, nullptr, surface.ReleaseAndGetAddressOf()));
        check(dev->CreateRenderTargetView(surface.Get(), nullptr, target.ReleaseAndGetAddressOf()));
        ctx->OMSetRenderTargets(1, target.GetAddressOf(), nullptr);
        ctx->PSSetShaderResources(0,1,source.GetAddressOf());
        ctx->Draw(3,0);
    }
    out.BindFlags = 0;
    out.Usage = D3D11_USAGE_STAGING;
    out.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ComPtr<ID3D11Texture2D> staging;
    check(dev->CreateTexture2D(&out, nullptr, &staging));
    ctx->CopyResource(staging.Get(), surface.Get());
    D3D11_MAPPED_SUBRESOURCE result{};
    check(ctx->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &result));
    for (UINT row = 0; row < side; ++row) {
        auto data = static_cast<const uint8_t*>(result.pData) + row*result.RowPitch;
        require(std::fwrite(data, encode ? 2 : 4, side, stdout) == side, "Short output");
    }
    ctx->Unmap(staging.Get(), 0);
}
}

int main(int argc, char** argv) try {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    bool encode = false, vista = false;
    for (int i = 1; i < argc; i++) {
        if (!std::strcmp(argv[i], "--encode")) encode = true;
        else if (!std::strcmp(argv[i], "--vista")) vista = true;
        else throw std::runtime_error("Invalid argument");
    }
    process(encode, vista);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
