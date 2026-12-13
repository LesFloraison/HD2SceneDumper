// Independent D3D11 tessellated height and material patch passes.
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
    float verticalOffset;
    float divisions;
    float2 origin;
};
struct Vertex {
    float4 position : SV_POSITION;
    float2 uv : TEXCOORD;
};
// On a distant parent-cell boundary the material mesh joins every other
// edge vertex. Only the material pass carries this terrain LOD adjustment.
float2 stitch(float2 input, float2 center) {
    float span = 2*chunk;
    float parents = ceil(width / span);
    float2 parent = (floor(center / span) + .5)*span + width*.5*inverseResolution;
    float2 toward = sign(center - parent);
    bool2 edge = abs(input - (.5 + .5*toward)) < .001;
    if (parents <= 1 || !any(edge)) return input;
    float2 neighbor = parent;
    float2 snapped = input;
    float halfCells = .5 * round(1 / (inverseResolution * count));
    float2 lower = floor(input * halfCells + .1) / halfCells;
    float2 upper = ceil(input * halfCells - .1) / halfCells;
    if (edge.x) {
        neighbor.x += toward.x * span;
        snapped.y = toward.x < 0 ? lower.y : upper.y;
    } else {
        neighbor.y += toward.y * span;
        snapped.x = toward.y < 0 ? lower.x : upper.x;
    }
    float2 camera = axisX.xy*(origin.x-axisX.w) + axisY.xy*(origin.y-axisY.w);
    float gap = length(camera-neighbor) - length(float2(span,span))*.5;
    return gap >= width/parents ? snapped : input;
}
Vertex terrainVertex(float2 input, uint id, bool material) {
    uint chunks = uint(count);
    uint2 cell = uint2(id % chunks, id / chunks);
    precise float2 center = 0.25;
    for (uint bit = chunks >> 1; bit != 0; bit >>= 1) {
        center += (float2((cell & bit) != 0) - 0.5) * (chunk * bit);
    }
    if (material) input = stitch(input, center);
    float2 local = (input-0.5)*chunk + center;
    if (material) local = min(local, width*.5);
    else local -= 0.5 * ((1+inverseResolution)*width*inverseResolution);
    float2 normal = local / (width * 0.5) * 0.5 + 0.5;
    float2 uv = normal * (1-inverseResolution) + inverseResolution * 0.5;
    float4 localPos = float4(local, 0, 1);
    float2 world = float2(dot(localPos,axisX),dot(localPos,axisY));
    Vertex v = {float4(world*(1.0/1024), 0.5, 1), float2(uv.x, 1-uv.y)};
    if (material) v.position.xy = (world-origin)*(divisions/1024.0);
    return v;
}
Vertex project(float2 input : POSITION, uint id : SV_InstanceID) {
    return terrainVertex(input, id, false);
}
Vertex materialProject(float2 input : POSITION, uint id : SV_InstanceID) {
    return terrainVertex(input, id, true);
}
Texture2D<float> heights : register(t0);
SamplerState linearClamp : register(s0);
float density_mask(Vertex v) : SV_Target {
    return heights.SampleLevel(linearClamp, v.uv, 0);
}
float add_height(Vertex v) : SV_Target {
    precise float z = heights.Sample(linearClamp, v.uv) * 1000;
    precise float result = z + verticalOffset;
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
float4 vistaVertex(float3 p : POSITION) : SV_POSITION {
    return float4(p.xy / 20000, mad(p.z, .00005, .5), 1);
}
float vistaDepth(float4 position : SV_POSITION) : SV_Target {
    return position.z;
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

// Material coverage and mass accumulation share the terrain patch geometry.
// The eight outputs are 32 channels of R8 UNORM, with channel zero reserved
// for a separate flag and slot 31 transparent in a local patch.
Texture2D<uint> localMaterial : register(t1);
Texture2D<float4> fields[8] : register(t2);
struct Layers {
    float4 value[8] : SV_Target;
};
void decode(Vertex v, out uint3 ids, out float3 weights, out bool flag) {
    uint w, h;
    localMaterial.GetDimensions(w,h);
    int2 uv = min(int2(v.uv * uint2(w,h)), int2(w,h)-1);
    uint word = localMaterial.Load(int3(uv,0));
    ids = (word >> uint3(26,21,16)) & 31;
    weights.yz = float2((word>>8)&255, word&255)*(1./255);
    weights.x = 1-weights.y-weights.z;
    flag = (word >> 31) != 0;
}
Layers mask_material(Vertex v) {
    uint3 ids;
    float3 wt;
    bool flag;
    decode(v, ids, wt, flag);
    float coverage = 1;
    [unroll] for (int k=0; k<3; ++k)
        if (ids[k] == 31) coverage -= wt[k];
    Layers output;
    [unroll] for (int i=0; i<8; ++i)
        output.value[i] = flag ? 1 : saturate(coverage);
    return output;
}
Layers add_material(Vertex v) {
    uint3 ids;
    float3 wt;
    bool flag;
    decode(v, ids, wt, flag);
    Layers output;
    [unroll] for (int i=0; i<8; ++i) {
        uint4 slots = 4*i+uint4(0,1,2,3);
        float4 value = 0;
        [unroll] for (int k=0; k<3; ++k)
            value += (slots == ids[k]) ? wt[k] : 0;
        output.value[i] = value;
    }
    if (flag) output.value[0].x = 1;
    output.value[7].w = 0;
    return output;
}
struct Entry { float weight; uint id; };
void exchange(inout Entry a, inout Entry b, bool flip) {
    if (flip) {
        Entry t = a;
        a = b;
        b = t;
    }
}
uint merge_weights(Vertex v) : SV_Target {
    Entry slots[32];
    [unroll] for (uint i=0; i<8; ++i) {
        float4 sample = fields[i].SampleLevel(linearClamp,v.uv,0);
        [unroll] for (uint j=0; j<4; ++j) {
            uint id = 4*i+j;
            uint ix = reversebits(id) >> 27;
            slots[ix].id = id;
            slots[ix].weight = sample[j];
        }
    }
    uint flag = slots[0].weight == 1 ? 0x80000000 : 0;
    slots[0].weight = 0;
    // Batcher's odd-even merge with bit-reversed inputs. The inner
    // compare order alternates every 2*step lanes. It matters on ties.
    [unroll] for (uint block=1; block<32; block*=2) {
        [unroll] for (uint step=block; step; step/=2) {
            [unroll] for (uint group=step % block; group<32-step; group+=2*step) {
                [unroll] for (uint k=0; k<step; ++k) {
                    uint a = group+k, b = a+step;
                    if (a/(block*2) == b/(block*2)) {
                        bool strict = step == block || (a & (2*step)) != 0;
                        exchange(slots[a], slots[b], strict ? slots[b].weight < slots[a].weight :
                                                              slots[b].weight <= slots[a].weight);
                    }
                }
            }
        }
    }
    Entry top[3];
    [unroll] for (int n=0; n<3; ++n) {
        top[n] = slots[29+n];
        if (!top[n].id || top[n].weight < .001) {
            top[n].id = 0;
            top[n].weight = 0;
        }
    }
    // Sort IDs ascending. Unsigned (id-1) moves empty lanes to the end.
    exchange(top[0], top[2], top[0].id-1 >= top[2].id-1);
    exchange(top[1], top[2], top[1].id-1 >= top[2].id-1);
    exchange(top[0], top[1], top[0].id-1 >= top[1].id-1);
    if (top[0].id == 0) return flag | (1u << 26);
    float sum = top[0].weight+top[1].weight+top[2].weight;
    uint2 weights = uint2(float2(top[1].weight,top[2].weight) / sum * 255);
    return flag | top[0].id << 26 | top[1].id << 21 | top[2].id << 16 | weights.x << 8 | weights.y;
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
    void load(ID3D11Device* dev, bool material, bool density) {
        UINT size;
        read(&size, 1);
        require(size >= 2 && size <= 4096, "Invalid tile dimensions");
        count = 1;
        cells = size;
        while (cells > 32 && !(cells & 1)) {
            cells /= 2;
            count *= 2;
        }
        // A 600-square hive terrain has 85 quadtree nodes, i.e. 8x8
        // leaves of 75 cells. The true limit is the 16-bit grid index.
        require(cells <= 255, "Unsupported height patch subdivision");
        std::vector<std::vector<uint8_t>> pixels;
        std::vector<D3D11_SUBRESOURCE_DATA> levels;
        UINT bytes = density ? 1 : material ? 4 : 2;
        for (UINT n = size; n; n /= 2) {
            auto& level = pixels.emplace_back(n*n*bytes);
            read(level.data(), level.size());
            levels.push_back({level.data(), n*bytes, 0});
            if (material || density) break;
        }
        D3D11_TEXTURE2D_DESC t{};
        t.Width = t.Height = size;
        t.MipLevels = UINT(levels.size());
        t.ArraySize = t.SampleDesc.Count = 1;
        t.Format = density ? DXGI_FORMAT_R8_UNORM : material ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R16_UNORM;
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
void projectVista(ID3D11Device* dev, ID3D11DeviceContext* ctx, ID3D11Texture2D* texture,
                  D3D11_BLEND_DESC maximum) {
    // A top-down depth pass over the 40 km square. Retain the higher of
    // the water clear value and all rasterized opaque triangles.
    UINT count;
    read(&count, 1);
    require(count && count <= 2000000, "Invalid vista triangle count");
    std::vector<float> vertices(9*count);
    read(vertices.data(), vertices.size());
    D3D11_BUFFER_DESC desc{};
    desc.Usage = D3D11_USAGE_IMMUTABLE;
    desc.BindFlags = D3D11_BIND_VERTEX_BUFFER;
    desc.ByteWidth = UINT(vertices.size()*sizeof(float));
    D3D11_SUBRESOURCE_DATA data{vertices.data()};
    ComPtr<ID3D11Buffer> buffer;
    check(dev->CreateBuffer(&desc, &data, &buffer));
    UINT stride = 12, offset = 0;
    ctx->IASetVertexBuffers(0, 1, buffer.GetAddressOf(), &stride, &offset);
    auto code = compile("vistaVertex", "vs_5_0");
    const D3D11_INPUT_ELEMENT_DESC attr = {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0,
                                          D3D11_INPUT_PER_VERTEX_DATA, 0};
    ComPtr<ID3D11InputLayout> layout;
    check(dev->CreateInputLayout(&attr, 1, code->GetBufferPointer(), code->GetBufferSize(), &layout));
    ctx->IASetInputLayout(layout.Get());
    ComPtr<ID3D11VertexShader> vertex;
    check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &vertex));
    ctx->VSSetShader(vertex.Get(), nullptr, 0);
    code = compile("vistaDepth", "ps_5_0");
    ComPtr<ID3D11PixelShader> pixel;
    check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &pixel));
    ctx->PSSetShader(pixel.Get(), nullptr, 0);
    ComPtr<ID3D11BlendState> blend;
    maximum.RenderTarget[0].BlendOp = D3D11_BLEND_OP_MAX;
    check(dev->CreateBlendState(&maximum, &blend));
    ctx->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
    ComPtr<ID3D11RenderTargetView> target;
    check(dev->CreateRenderTargetView(texture, nullptr, &target));
    ctx->OMSetRenderTargets(1, target.GetAddressOf(), nullptr);
    D3D11_VIEWPORT vp{0, 0, 2048, 2048, 0, 1};
    ctx->RSSetViewports(1, &vp);
    ctx->Draw(3*count, 0);
}
void process(bool encode, bool vista, bool material, bool mesh, bool density) {
    uint32_t header[3];
    read(header, 3);
    UINT side = 4096;
    require((header[0] == side || (material && header[0] == side/2)) &&
            header[1] <= 4096 && header[2] <= 32768, "Invalid patch dimensions");
    ComPtr<ID3D11Device> dev;
    ComPtr<ID3D11DeviceContext> ctx;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &dev, nullptr, &ctx));
    D3D11_TEXTURE2D_DESC out{};
    out.Width = out.Height = header[0];
    out.MipLevels = out.ArraySize = out.SampleDesc.Count = 1;
    out.Format = density ? DXGI_FORMAT_R8_UNORM : material ? DXGI_FORMAT_R8G8B8A8_UNORM : DXGI_FORMAT_R32_FLOAT;
    out.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    ComPtr<ID3D11Texture2D> surface, full[8], quadrants[8];
    ComPtr<ID3D11RenderTargetView> target;
    ComPtr<ID3D11ShaderResourceView> layers[8];
    ComPtr<ID3D11RenderTargetView> views[8];
    ID3D11RenderTargetView* targets[8]{};
    const bool tiled = material && header[0] == side;
    for (UINT i = 0; i < (material ? 8u : 1u); ++i) {
        UINT pitch = out.Width*(density ? 1 : 4);
        std::vector<uint8_t> base(pitch*out.Height, 255);
        if (!density) read(base.data(), base.size());
        D3D11_SUBRESOURCE_DATA init{base.data(), pitch};
        check(dev->CreateTexture2D(&out, &init, surface.ReleaseAndGetAddressOf()));
        if (material) check(dev->CreateShaderResourceView(surface.Get(), nullptr, &layers[i]));
        if (tiled) {
            full[i] = surface;
            auto part = out;
            part.Width = part.Height = side/2;
            check(dev->CreateTexture2D(&part, nullptr, &quadrants[i]));
        }
        auto destination = tiled ? quadrants[i].Get() : surface.Get();
        check(dev->CreateRenderTargetView(destination, nullptr, &views[i]));
        targets[i] = views[i].Get();
    }
    ctx->OMSetRenderTargets(material ? 8 : 1, targets, nullptr);
    auto code = compile(material || density ? "materialProject" : "project", "vs_5_0");
    ComPtr<ID3D11VertexShader> vertex;
    ComPtr<ID3D11PixelShader> pixel;
    check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &vertex));
    const D3D11_INPUT_ELEMENT_DESC attr = {"POSITION", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 0,
                                          D3D11_INPUT_PER_VERTEX_DATA, 0};
    ComPtr<ID3D11InputLayout> layout;
    check(dev->CreateInputLayout(&attr, 1, code->GetBufferPointer(), code->GetBufferSize(), &layout));
    code = compile(density ? "density_mask" : material ? "add_material" : "add_height", "ps_5_0");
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
    // The final two material vertex rows coincide at the clamped positive
    // edge. LOD stitching can give a thin backface one pixel of coverage
    // after the rasterizer snaps those positions to 1/256 pixel precision.
    raster.CullMode = material ? D3D11_CULL_BACK : D3D11_CULL_NONE;
    raster.DepthClipEnable = TRUE;
    ComPtr<ID3D11RasterizerState> rs;
    check(dev->CreateRasterizerState(&raster, &rs));
    ctx->RSSetState(rs.Get());
    UINT tileSize = tiled ? side/2 : out.Width;
    D3D11_VIEWPORT vp{0, 0, float(tileSize), float(tileSize), 0, 1};
    ctx->RSSetViewports(1, &vp);
    D3D11_BLEND_DESC add{};
    auto& channel = add.RenderTarget[0];
    channel.BlendEnable = TRUE;
    channel.SrcBlend = channel.DestBlend = channel.SrcBlendAlpha = channel.DestBlendAlpha = D3D11_BLEND_ONE;
    channel.BlendOp = channel.BlendOpAlpha = density ? D3D11_BLEND_OP_MIN : D3D11_BLEND_OP_ADD;
    channel.RenderTargetWriteMask = UINT8(material ? D3D11_COLOR_WRITE_ENABLE_ALL : D3D11_COLOR_WRITE_ENABLE_RED);
    ComPtr<ID3D11BlendState> blend;
    check(dev->CreateBlendState(&add, &blend));
    ctx->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
    ComPtr<ID3D11PixelShader> maskPixel;
    ComPtr<ID3D11BlendState> maskBlend;
    if (material) {
        code = compile("mask_material", "ps_5_0");
        check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, &maskPixel));
        auto mask = add;
        auto& rt = mask.RenderTarget[0];
        rt.SrcBlend = rt.SrcBlendAlpha = D3D11_BLEND_ZERO;
        rt.DestBlend = D3D11_BLEND_INV_SRC_COLOR;
        rt.DestBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA;
        check(dev->CreateBlendState(&mask, &maskBlend));
    }
    D3D11_BUFFER_DESC desc{};
    desc.ByteWidth = 16*sizeof(float);
    desc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    ComPtr<ID3D11Buffer> constants;
    check(dev->CreateBuffer(&desc, nullptr, &constants));
    ctx->VSSetConstantBuffers(0, 1, constants.GetAddressOf());
    ctx->PSSetConstantBuffers(0, 1, constants.GetAddressOf());
    Grid grids[256]{};
    std::vector<Tile> tiles(header[1]);
    for (auto& tile : tiles) tile.load(dev.Get(), material, density);
    struct Placement { uint32_t id; float args[16]{}; };
    std::vector<Placement> placements(header[2]);
    for (auto& place : placements) {
        read(&place.id, 1);
        require(place.id < tiles.size(), "Invalid patch texture");
        read(place.args, 8);
        if (!material && !density) read(place.args+12, 1);
        std::copy_n(tiles[place.id].args, 4, place.args+8);
    }
    auto draw = [&](Placement& place, float x, float y) {
        auto& tile = tiles[place.id];
        place.args[13] = tiled ? 2.f : 1.f;
        place.args[14] = x;
        place.args[15] = y;
        ctx->UpdateSubresource(constants.Get(), 0, nullptr, place.args, 0, 0);
        auto& mesh = grids[tile.cells];
        if (!mesh.n) mesh.init(dev.Get(), tile.cells);
        UINT stride = 8, offset = 0;
        ctx->IASetVertexBuffers(0, 1, mesh.vb.GetAddressOf(), &stride, &offset);
        ctx->IASetIndexBuffer(mesh.ib.Get(), DXGI_FORMAT_R16_UINT, 0);
        ctx->PSSetShaderResources(material ? 1 : 0, 1, tile.view.GetAddressOf());
        if (material) {
            ctx->PSSetShader(maskPixel.Get(), nullptr, 0);
            ctx->OMSetBlendState(maskBlend.Get(), nullptr, 0xffffffff);
            ctx->DrawIndexedInstanced(mesh.n, tile.count*tile.count, 0, 0, 0);
            ctx->PSSetShader(pixel.Get(), nullptr, 0);
            ctx->OMSetBlendState(blend.Get(), nullptr, 0xffffffff);
        }
        ctx->DrawIndexedInstanced(mesh.n, tile.count*tile.count, 0, 0, 0);
    };
    // Material rendering uses four local 2048-square viewports. The local
    // origin affects both mesh LOD and raster interpolation at texel seams.
    for (UINT q = 0; q < (tiled ? 4u : 1u); ++q) {
        UINT x = q%2, y = q/2;
        if (tiled) {
            D3D11_BOX region{x*tileSize, y*tileSize, 0, (x+1)*tileSize, (y+1)*tileSize, 1};
            for (UINT k=0; k<8; ++k)
                ctx->CopySubresourceRegion(quadrants[k].Get(),0,0,0,0,full[k].Get(),0,&region);
        }
        for (auto& place : placements)
            draw(place, tiled ? float(x)*1024-512 : 0, tiled ? 512-float(y)*1024 : 0);
        if (tiled) {
            for (UINT k=0; k<8; ++k)
                ctx->CopySubresourceRegion(full[k].Get(),0,x*tileSize,y*tileSize,0,
                                           quadrants[k].Get(),0,nullptr);
        }
    }
    if (encode || vista || material) {
        code = compile("fullscreen", "vs_5_0");
        check(dev->CreateVertexShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr, vertex.ReleaseAndGetAddressOf()));
        ctx->IASetInputLayout(nullptr);
        ctx->VSSetShader(vertex.Get(), nullptr, 0);
    }
    if (material) {
        out.Width = out.Height = side;
        out.Format = DXGI_FORMAT_R32_UINT;
        vp.Width = vp.Height = float(side);
        ctx->RSSetViewports(1, &vp);
        check(dev->CreateTexture2D(&out, nullptr, surface.ReleaseAndGetAddressOf()));
        check(dev->CreateRenderTargetView(surface.Get(), nullptr, &target));
        ctx->OMSetRenderTargets(1, target.GetAddressOf(), nullptr);
        ctx->OMSetBlendState(nullptr, nullptr, 0xffffffff);
        code = compile("merge_weights", "ps_5_0");
        check(dev->CreatePixelShader(code->GetBufferPointer(), code->GetBufferSize(), nullptr,
                                     pixel.ReleaseAndGetAddressOf()));
        ctx->PSSetShader(pixel.Get(), nullptr, 0);
        for (UINT i=0; i<8; ++i) ctx->PSSetShaderResources(2+i, 1, layers[i].GetAddressOf());
        ctx->Draw(3, 0);
    }
    if (vista) {
        float args[16]{};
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
        if (mesh) {
            local.BindFlags |= D3D11_BIND_RENDER_TARGET;
            local.Usage = D3D11_USAGE_DEFAULT;
        }
        std::vector<uint16_t> plane(local.Width*local.Height, z);
        D3D11_SUBRESOURCE_DATA pixels{plane.data(), local.Width*2};
        ComPtr<ID3D11Texture2D> tex;
        ComPtr<ID3D11ShaderResourceView> view;
        check(dev->CreateTexture2D(&local, &pixels, &tex));
        check(dev->CreateShaderResourceView(tex.Get(), nullptr, &view));
        if (mesh) {
            projectVista(dev.Get(), ctx.Get(), tex.Get(), add);
            ctx->OMSetRenderTargets(1, targets, nullptr);
            ctx->RSSetViewports(1, &vp);
            ctx->IASetInputLayout(nullptr);
            ctx->VSSetShader(vertex.Get(), nullptr, 0);
        }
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
        require(std::fwrite(data, density ? 1 : encode ? 2 : 4, side, stdout) == side, "Short output");
    }
    ctx->Unmap(staging.Get(), 0);
}
}

int main(int argc, char** argv) try {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    bool encode = false, vista = false, material = false, mesh = false, density = false;
    for (int i = 1; i < argc; i++) {
        if (!std::strcmp(argv[i], "--encode")) encode = true;
        else if (!std::strcmp(argv[i], "--vista")) vista = true;
        else if (!std::strcmp(argv[i], "--vista-mesh")) mesh = true;
        else if (!std::strcmp(argv[i], "--materials")) material = true;
        else if (!std::strcmp(argv[i], "--density")) density = true;
        else throw std::runtime_error("Invalid argument");
    }
    require(!material || !(encode || vista), "Invalid material pass arguments");
    require(!density || !(material || encode || vista), "Invalid density pass arguments");
    require(!mesh || vista, "Vista meshes require --vista");
    process(encode, vista, material, mesh, density);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
