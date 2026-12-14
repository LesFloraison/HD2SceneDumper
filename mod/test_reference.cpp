// No game, live window or desktop image is needed for these tests.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include "reference.h"
#include <cassert>
#include <iostream>
#include <iterator>
#include <future>
#if defined(HD2_WINDOW_CAPTURE)
#include <DispatcherQueue.h>
#include <winrt/Windows.System.h>
#include <winrt/Windows.UI.Composition.h>
#pragma comment(lib, "CoreMessaging.lib")
#endif

using namespace hd2_reference;

static void check_publication(const fs::path& dir) {
    const auto report = dir / "reference.json";
    const auto image = dir / "Game.png";
    const auto temp = dir / "Game.png.tmp";
    auto stage = [&](Capture& capture) {
        capture.pending = temp;
        capture.result.status = "ok";
        capture.result.display_hdr = "true";
        capture.result.frame_offset_ms = 1250.;
        std::ofstream(temp) << "mock";
    };
    // A failed sidecar must not let a late HDR frame look like a manual PNG.
    assert(fs::create_directory(report));
    {
        Capture capture;
        stage(capture);
        try {
            capture.publish(dir);
            assert(false);
        } catch (const std::ios_base::failure&) {}
    }
    assert(!fs::exists(temp) && !fs::exists(image));
    fs::remove(report);
    {
        Capture capture;
        stage(capture);
        capture.publish(dir);
        assert(fs::exists(image) && !fs::exists(temp));
        std::ifstream file(report);
        const std::string body{std::istreambuf_iterator<char>(file), {}};
        assert(body.find("\"display_hdr\":true") != std::string::npos);
        assert(body.find("\"frame_offset_ms\":1250") != std::string::npos);
    }
    // Never overwrite an existing image, and never report it as our capture.
    std::ofstream(image) << "existing";
    {
        Capture capture;
        stage(capture);
        capture.publish(dir);
        std::ifstream file(report);
        const std::string body{std::istreambuf_iterator<char>(file), {}};
        assert(body.find("\"status\":\"write_error\"") != std::string::npos);
        assert(FAILED(capture.result.error));
    }
    assert(fs::file_size(image) == 8 && !fs::exists(temp));
    fs::remove(image);
    fs::remove(report);
}

#if defined(HD2_WINDOW_CAPTURE)
// Optional GPU integration check. CreateFromVisual accepts this off-screen
// solid-color sprite directly, with no window handle, picker or display.
static void check_gpu() {
    winrt::Windows::System::DispatcherQueueController queue{nullptr};
    check_hresult(CreateDispatcherQueueController(
        {sizeof(DispatcherQueueOptions), DQTYPE_THREAD_CURRENT, DQTAT_COM_NONE},
        reinterpret_cast<PDISPATCHERQUEUECONTROLLER*>(winrt::put_abi(queue))));
    winrt::Windows::UI::Composition::Compositor compositor;
    auto sprite = compositor.CreateSpriteVisual();
    sprite.Size({640, 360});
    sprite.Brush(compositor.CreateColorBrush({255, 17, 123, 241}));
    auto item = wgc::GraphicsCaptureItem::CreateFromVisual(sprite);
    LARGE_INTEGER trigger{};
    QueryPerformanceCounter(&trigger);
    Result result;
    std::vector<BYTE> bgr;
    auto work = std::async(std::launch::async, [&]() {
        winrt::init_apartment();
        auto issue = read_frame(item, item.Size(), RECT{40, 16, 361, 196}, trigger, result, bgr);
        winrt::uninit_apartment();
        return issue;
    });
    while (work.wait_for(std::chrono::milliseconds(5)) != std::future_status::ready) {
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&msg);
    }
    const auto issue = work.get();
    if (issue) std::cerr << issue << '\n';
    assert(!issue && result.width == 321 && result.height == 180);
    assert(bgr.size() == 321 * 180 * 3);
    for (size_t i = 0; i < bgr.size(); i += 3)
        assert(bgr[i] == 241 && bgr[i+1] == 123 && bgr[i+2] == 17);
    std::cout << "WGC synthetic GPU reference passed, " << result.frame_offset_ms << " ms.\n";
}

static void check_png(const fs::path& dir) {
    const auto path = dir / "Game.png";
    constexpr UINT width = 321, height = 180;
    std::vector<BYTE> bytes(width * height * 3);
    for (size_t i = 0; i < bytes.size(); ++i) bytes[i] = static_cast<BYTE>(i);
    png(path, width, height, bytes);
    com_ptr<IWICImagingFactory> factory;
    check_hresult(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_PPV_ARGS(factory.put())));
    com_ptr<IWICBitmapDecoder> decoder;
    check_hresult(factory->CreateDecoderFromFilename(path.c_str(), nullptr, GENERIC_READ,
                                                    WICDecodeMetadataCacheOnDemand, decoder.put()));
    com_ptr<IWICBitmapFrameDecode> frame;
    check_hresult(decoder->GetFrame(0, frame.put()));
    UINT w{}, h{};
    check_hresult(frame->GetSize(&w, &h));
    assert(w == width && h == height);
    WICPixelFormatGUID format{};
    check_hresult(frame->GetPixelFormat(&format));
    assert(format == GUID_WICPixelFormat24bppBGR);
    std::vector<BYTE> decoded(bytes.size());
    check_hresult(frame->CopyPixels(nullptr, w * 3, UINT(decoded.size()), decoded.data()));
    assert(decoded == bytes);
    bytes.pop_back();
    try {
        png(dir / "bad.png", width, height, bytes);
        assert(false);
    } catch (const std::runtime_error&) {}
    assert(!fs::exists(dir / "bad.png"));
}
#endif

int main(int argc, char** argv) {
    const auto dir = fs::current_path() / ("test-reference-" + std::to_string(GetCurrentProcessId()));
    if (!fs::create_directory(dir)) return 1;
    check_publication(dir);
    RECT region{};
    const RECT bounds{-2048, 0, -112, 1118}, client{-2040, 30, -120, 1110};
    assert(crop(bounds, client, 1936, 1118, region));
    assert(region.left == 8 && region.top == 30 && region.right == 1928 && region.bottom == 1110);
    assert(crop(bounds, client, 1920, 1080, region));
    assert(!region.left && !region.top && region.right == 1920 && region.bottom == 1080);
    assert(!crop(bounds, client, 1280, 720, region));
    assert(!crop(bounds, RECT{-2050, 30, -120, 1110}, 1936, 1118, region));
    assert(!crop(bounds, RECT{}, 1936, 1118, region));
    assert(!valid_size(16384, 8192) && !valid_size(0, 1080) && valid_size(7680, 4320));
    assert(!game_window(nullptr) && !game_window(GetDesktopWindow()));
    SetEnvironmentVariableW(L"HD2_SCENE_SKIP_REFERENCE", L"1");
    Capture disabled;
    disabled.start(dir, nullptr, {});
    assert(!disabled.worker.joinable() && std::string(disabled.result.status) == "disabled");
    SetEnvironmentVariableW(L"HD2_SCENE_SKIP_REFERENCE", nullptr);
    Capture capture;
    capture.start(dir, nullptr, {});
    capture.publish(dir);
    assert(!capture.worker.joinable() && !fs::exists(dir / "Game.png"));
    {
        std::ifstream file(dir / "reference.json");
        const std::string body{std::istreambuf_iterator<char>(file), {}};
        assert(body.find("\"same_frame_verified\":false") != std::string::npos);
#if defined(HD2_WINDOW_CAPTURE)
        assert(body.find("\"status\":\"not_game_window\"") != std::string::npos);
#else
        assert(body.find("\"status\":\"sdk_unavailable\"") != std::string::npos);
#endif
    }
#if defined(HD2_WINDOW_CAPTURE)
    check_hresult(RoInitialize(RO_INIT_MULTITHREADED));
    check_png(dir);
    if (argc == 2 && std::string(argv[1]) == "--gpu") check_gpu();
    RoUninitialize();
    fs::remove(dir / "Game.png");
#else
    (void)argc; (void)argv;
#endif
    fs::remove(dir / "reference.json");
    fs::remove(dir);
    std::cout << "Window reference fixture passed.\n";
}
