#pragma once
// A single SDR reference of the game's own client area. Never read the
// desktop, even as a fallback. Windows Graphics Capture (WGC) runs on a
// short-lived worker, without accessing the SDK or the game's D3D device.
#include <windows.h>
#include <filesystem>
#include <fstream>
#include <locale>
#include <stdexcept>
#include <string_view>
#include <thread>
#include <vector>

#if defined(NTDDI_WIN10_VB) && __has_include(<windows.graphics.capture.interop.h>) && \
    __has_include(<winrt/Windows.Graphics.Capture.h>)
#define HD2_WINDOW_CAPTURE 1
#include <d3d11.h>
#include <dwmapi.h>
#include <dxgi1_6.h>
#include <roapi.h>
#include <wincodec.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "windowscodecs.lib")
#pragma comment(lib, "windowsapp.lib")
#pragma comment(lib, "ole32.lib")
#endif

namespace hd2_reference {
namespace fs = std::filesystem;

struct Result {
    const char* status = "unavailable";
    UINT width{}, height{};
    double frame_offset_ms{};
    const char* display_hdr = "null";
    HRESULT error{};

    void write(const fs::path& dir) const {
        std::ofstream out;
        out.exceptions(std::ios::badbit | std::ios::failbit);
        out.imbue(std::locale::classic());
        out.open(dir / "reference.json", std::ios::binary);
        out << "{\"version\":1,\"source\":\"windows_graphics_capture\","
               "\"format\":\"sdr_bgra8\",\"same_frame_verified\":false,\"status\":\"" << status
            << "\",\"width\":" << width << ",\"height\":" << height
            << ",\"frame_offset_ms\":" << frame_offset_ms << ",\"display_hdr\":" << display_hdr
            << ",\"hresult\":" << error << "}\n";
        out.close();
    }
};

inline bool game_window(HWND window) {
    DWORD pid{};
    return window && GetForegroundWindow() == window &&
           GetWindowThreadProcessId(window, &pid) && pid == GetCurrentProcessId() &&
           IsWindowVisible(window) && !IsIconic(window) && !GetWindow(window, GW_OWNER) &&
           !(GetWindowLongPtrW(window, GWL_EXSTYLE) & WS_EX_TOOLWINDOW);
}

inline bool valid_size(LONG w, LONG h) {
    return w >= 320 && h >= 180 && w <= 16384 && h <= 8192 && w * h <= 36 * 1024 * 1024;
}

// Coordinates are physical pixels. A borderless window may have a shadow
// outside the capture. Do not guess the origin of a scaled or resized frame.
inline bool crop(RECT bounds, RECT client, LONG width, LONG height, RECT& region) {
    if (!valid_size(width, height)) return false;
    const LONG w = client.right - client.left, h = client.bottom - client.top;
    if (!valid_size(w, h)) return false;
    if (width == w && height == h) {
        region = {0, 0, w, h};
        return true;
    }
    if (width != bounds.right - bounds.left || height != bounds.bottom - bounds.top ||
        client.left < bounds.left || client.top < bounds.top ||
        client.right > bounds.right || client.bottom > bounds.bottom) return false;
    region = client;
    OffsetRect(&region, -bounds.left, -bounds.top);
    return true;
}

#if defined(HD2_WINDOW_CAPTURE)
using winrt::check_hresult;
using winrt::com_ptr;
namespace wgc = winrt::Windows::Graphics::Capture;
namespace dx = winrt::Windows::Graphics::DirectX;

// A BGRA8 frame can clip on an HDR output. Do not infer the transfer
// function from the image. A different display adapter may own the monitor.
inline const char* display_hdr(const com_ptr<ID3D11Device>& device, HMONITOR monitor) {
    com_ptr<IDXGIAdapter> adapter;
    if (monitor && SUCCEEDED(device.as<IDXGIDevice>()->GetAdapter(adapter.put()))) {
        for (UINT i = 0; ; ++i) {
            com_ptr<IDXGIOutput> output;
            if (FAILED(adapter->EnumOutputs(i, output.put()))) break;
            DXGI_OUTPUT_DESC1 desc{};
            auto details = output.try_as<IDXGIOutput6>();
            if (!details || FAILED(details->GetDesc1(&desc)) || desc.Monitor != monitor) continue;
            if (desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020) return "true";
            if (desc.ColorSpace == DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709) return "false";
        }
    }
    return "null";
}

inline bool client_region(HWND window, LONG width, LONG height, RECT& region) {
    RECT client{}, bounds{};
    if (!game_window(window) || !GetClientRect(window, &client) ||
        !ClientToScreen(window, reinterpret_cast<POINT*>(&client.left)) ||
        !ClientToScreen(window, reinterpret_cast<POINT*>(&client.right)) ||
        FAILED(DwmGetWindowAttribute(window, DWMWA_EXTENDED_FRAME_BOUNDS, &bounds, sizeof(bounds))))
        return false;
    return crop(bounds, client, width, height, region);
}

// Store opaque BGR. The alpha channel of a swap chain can be undefined.
inline void png(const fs::path& path, UINT width, UINT height, std::vector<BYTE>& bgr) {
    if (!valid_size(width, height) || bgr.size() != width * height * 3u)
        throw std::runtime_error("Invalid reference image dimensions");
    com_ptr<IWICImagingFactory> wic;
    check_hresult(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_PPV_ARGS(wic.put())));
    com_ptr<IWICStream> stream;
    check_hresult(wic->CreateStream(stream.put()));
    check_hresult(stream->InitializeFromFilename(path.c_str(), GENERIC_WRITE));
    com_ptr<IWICBitmapEncoder> encoder;
    check_hresult(wic->CreateEncoder(GUID_ContainerFormatPng, nullptr, encoder.put()));
    check_hresult(encoder->Initialize(stream.get(), WICBitmapEncoderNoCache));
    com_ptr<IWICBitmapFrameEncode> frame;
    check_hresult(encoder->CreateNewFrame(frame.put(), nullptr));
    check_hresult(frame->Initialize(nullptr));
    check_hresult(frame->SetSize(width, height));
    auto format = GUID_WICPixelFormat24bppBGR;
    check_hresult(frame->SetPixelFormat(&format));
    if (format != GUID_WICPixelFormat24bppBGR) throw std::runtime_error("Unexpected WIC format");
    check_hresult(frame->WritePixels(height, width * 3, static_cast<UINT>(bgr.size()), bgr.data()));
    check_hresult(frame->Commit());
    check_hresult(encoder->Commit());
}

// Release the capture session and GPU resources before starting PNG encoding.
inline const char* read_frame(const wgc::GraphicsCaptureItem& item, winrt::Windows::Graphics::SizeInt32 size,
                              RECT region, LARGE_INTEGER trigger, Result& result, std::vector<BYTE>& bgr,
                              HMONITOR monitor = nullptr) {
    if (!valid_size(size.Width, size.Height) || region.left < 0 || region.top < 0 ||
        region.right > size.Width || region.bottom > size.Height ||
        !valid_size(region.right - region.left, region.bottom - region.top)) return "invalid_client";
    com_ptr<ID3D11Device> device;
    com_ptr<ID3D11DeviceContext> context;
    check_hresult(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
                                    D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
                                    device.put(), nullptr, context.put()));
    result.display_hdr = display_hdr(device, monitor);
    com_ptr<IInspectable> object;
    check_hresult(CreateDirect3D11DeviceFromDXGIDevice(device.as<IDXGIDevice>().get(), object.put()));
    auto pool = wgc::Direct3D11CaptureFramePool::CreateFreeThreaded(
        object.as<dx::Direct3D11::IDirect3DDevice>(), dx::DirectXPixelFormat::B8G8R8A8UIntNormalized, 1, size);
    auto session = pool.CreateCaptureSession(item);
    session.IsCursorCaptureEnabled(false);
    session.StartCapture();
    const auto deadline = GetTickCount64() + 500;
    wgc::Direct3D11CaptureFrame frame{nullptr};
    while (!(frame = pool.TryGetNextFrame()) && GetTickCount64() < deadline) Sleep(3);
    session.Close();
    if (!frame) return "frame_timeout";
    if (frame.ContentSize().Width != size.Width || frame.ContentSize().Height != size.Height)
        return "window_changed";
    LARGE_INTEGER frequency{};
    QueryPerformanceFrequency(&frequency);
    result.frame_offset_ms = frame.SystemRelativeTime().count() / 1e4 -
                             (trigger.QuadPart * 1000. / frequency.QuadPart);
    using Access = ::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess;
    com_ptr<ID3D11Texture2D> source;
    check_hresult(frame.Surface().as<Access>()->GetInterface(IID_PPV_ARGS(source.put())));
    D3D11_TEXTURE2D_DESC desc{};
    source->GetDesc(&desc);
    if (desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM || desc.Width != UINT(size.Width) ||
        desc.Height != UINT(size.Height) || desc.SampleDesc.Count != 1) return "unexpected_surface";
    const D3D11_BOX box{UINT(region.left), UINT(region.top), 0, UINT(region.right), UINT(region.bottom), 1};
    desc.Width = result.width = box.right - box.left;
    desc.Height = result.height = box.bottom - box.top;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = desc.MiscFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    com_ptr<ID3D11Texture2D> staging;
    check_hresult(device->CreateTexture2D(&desc, nullptr, staging.put()));
    context->CopySubresourceRegion(staging.get(), 0, 0, 0, 0, source.get(), 0, &box);
    context->Flush();
    bgr.resize(desc.Width * desc.Height * 3u);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    const auto limit = GetTickCount64() + 500;
    HRESULT hr{};
    while ((hr = context->Map(staging.get(), 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &mapped))
           == DXGI_ERROR_WAS_STILL_DRAWING) {
        if (GetTickCount64() >= limit) return "readback_timeout";
        Sleep(2);
    }
    check_hresult(hr);
    auto* dst = bgr.data();
    bool nonblack = false;
    for (UINT y = 0; y < desc.Height; ++y) {
        const BYTE* src = static_cast<const BYTE*>(mapped.pData) + y * mapped.RowPitch;
        for (UINT x = 0; x < desc.Width; ++x, src += 4) {
            *dst++ = src[0];
            *dst++ = src[1];
            *dst++ = src[2];
            nonblack |= (src[0] | src[1] | src[2]) > 2;
        }
    }
    context->Unmap(staging.get(), 0);
    frame.Close();
    pool.Close();
    return nonblack ? nullptr : "black_frame";
}

inline const char* read_window(HWND window, LARGE_INTEGER trigger, Result& result, std::vector<BYTE>& bgr) {
    if (!game_window(window)) return "not_game_window";
    if (!wgc::GraphicsCaptureSession::IsSupported()) return "unsupported";
    auto interop = winrt::get_activation_factory<wgc::GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
    wgc::GraphicsCaptureItem item{nullptr};
    check_hresult(interop->CreateForWindow(window, winrt::guid_of<wgc::GraphicsCaptureItem>(),
                                          winrt::put_abi(item)));
    const auto size = item.Size();
    RECT region{}, observed{};
    if (!client_region(window, size.Width, size.Height, region)) return "invalid_client";
    const auto monitor = MonitorFromWindow(window, MONITOR_DEFAULTTONULL);
    if (const auto issue = read_frame(item, size, region, trigger, result, bgr, monitor)) return issue;
    if (!client_region(window, size.Width, size.Height, observed) || !EqualRect(&observed, &region))
        return "window_changed";
    return nullptr;
}
#endif

struct Capture {
    Result result;
    std::thread worker;
    fs::path pending;

    void start(const fs::path& dir, HWND window, LARGE_INTEGER trigger) noexcept {
        wchar_t skip[2]{};
        if (GetEnvironmentVariableW(L"HD2_SCENE_SKIP_REFERENCE", skip, 2) == 1 && skip[0] == L'1') {
            result.status = "disabled";
            return;
        }
#if defined(HD2_WINDOW_CAPTURE)
        if (!game_window(window)) { result.status = "not_game_window"; return; }
        try {
            worker = std::thread([this, dir, window, trigger]() noexcept {
                const HRESULT hr = RoInitialize(RO_INIT_MULTITHREADED);
                if (FAILED(hr)) { result.status = "winrt_unavailable"; result.error = hr; return; }
                SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
                try {
                    std::vector<BYTE> bgr;
                    const auto issue = read_window(window, trigger, result, bgr);
                    if (issue) result.status = issue;
                    else {
                        pending = dir / "Game.png.tmp";
                        png(pending, result.width, result.height, bgr);
                        result.status = "ok";
                    }
                } catch (const winrt::hresult_error& e) {
                    result.status = "capture_error";
                    result.error = e.code();
                } catch (...) { result.status = "write_error"; }
                RoUninitialize();
            });
        } catch (...) { result.status = "worker_unavailable"; }
#else
        (void)dir; (void)window; (void)trigger;
        result.status = "sdk_unavailable";
#endif
    }

    void join() { if (worker.joinable()) worker.join(); }

    // Without reference.json the importer treats Game.png as a manually
    // supplied frame. Publish the HDR and timing evidence first. scene.json
    // is the readiness marker and is written only after this call returns.
    void publish(const fs::path& dir) {
        join();
        result.write(dir);
        if (std::string_view(result.status) != "ok") return;
        if (MoveFileExW(pending.c_str(), (dir / "Game.png").c_str(), MOVEFILE_WRITE_THROUGH)) {
            pending.clear();
        } else {
            result.error = HRESULT_FROM_WIN32(GetLastError());
            result.status = "write_error";
            result.write(dir);
        }
    }

    ~Capture() {
        join();
        if (!pending.empty()) DeleteFileW(pending.c_str());
    }
};
} // namespace hd2_reference
