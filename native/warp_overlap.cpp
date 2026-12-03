// SPDX-License-Identifier: MIT
// Functional Direct3D 12 check of two byte ranges in one diagnostic heap buffer.
#include <windows.h>
#include <dxgi1_4.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <optional>
#include <stdexcept>

using Microsoft::WRL::ComPtr;

static void check(HRESULT hr, const char* operation)
{
    if (FAILED(hr)) {
        std::fprintf(stderr, "%s: 0x%08lx\n", operation, static_cast<unsigned long>(hr));
        throw std::runtime_error(operation);
    }
}

[[noreturn]] static void stop_inflight(const char* operation, unsigned long status)
{
    // Do not unwind the imported memory and command objects while the device
    // may still use them. The standalone process owns every submitted object.
    std::fprintf(stderr, "%s: 0x%08lx (work may still be in flight)\n", operation, status);
    std::fflush(nullptr);
    std::_Exit(1);
}

static void check_inflight(HRESULT hr, const char* operation)
{
    if (FAILED(hr)) stop_inflight(operation, static_cast<unsigned long>(hr));
}

static D3D12_RESOURCE_DESC buffer(UINT64 size)
{
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = size;
    desc.Height = 1;
    desc.DepthOrArraySize = 1;
    desc.MipLevels = 1;
    desc.SampleDesc.Count = 1;
    desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return desc;
}

static ComPtr<ID3D12Resource> staging(ID3D12Device* device, D3D12_HEAP_TYPE type,
                                    D3D12_RESOURCE_STATES state)
{
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    heap.CreationNodeMask = heap.VisibleNodeMask = 1;
    auto desc = buffer(32);
    ComPtr<ID3D12Resource> result;
    check(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr,
          IID_PPV_ARGS(&result)), "CreateCommittedResource");
    return result;
}

static void transition(ID3D12GraphicsCommandList* list, ID3D12Resource* resource,
                       D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after)
{
    D3D12_RESOURCE_BARRIER barrier{};
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier.Transition = {resource, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
    list->ResourceBarrier(1, &barrier);
}

static bool verify(const char* label, const void* data, const std::array<unsigned char, 12>& expected)
{
    const auto* bytes = static_cast<const unsigned char*>(data);
    const bool match = std::memcmp(data, expected.data(), expected.size()) == 0;
    std::printf("%s=", label);
    for (size_t i = 0; i < expected.size(); ++i)
        std::printf("%02x", static_cast<unsigned int>(bytes[i]));
    std::printf(" %s\n", match ? "PASS" : "FAIL");
    return match;
}

struct Commands {
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;

    Commands(ID3D12Device* device, D3D12_COMMAND_LIST_TYPE type)
    {
        check(device->CreateCommandAllocator(type, IID_PPV_ARGS(&allocator)), "CreateCommandAllocator");
        check(device->CreateCommandList(0, type, allocator.Get(), nullptr,
              IID_PPV_ARGS(&list)), "CreateCommandList");
    }

    void execute(ID3D12CommandQueue* queue) const
    {
        ID3D12CommandList* batch[]{list.Get()};
        queue->ExecuteCommandLists(1, batch);
    }
};

static ComPtr<ID3D12CommandQueue> make_queue(ID3D12Device* device, D3D12_COMMAND_LIST_TYPE type)
{
    D3D12_COMMAND_QUEUE_DESC desc{};
    desc.Type = type;
    ComPtr<ID3D12CommandQueue> queue;
    check(device->CreateCommandQueue(&desc, IID_PPV_ARGS(&queue)), "CreateCommandQueue");
    return queue;
}

enum class Variant { baseline, shift_write, omit_cross_adapter };

struct Options {
    Variant variant = Variant::baseline;
    std::optional<UINT> adapter;
    bool list = false;
    bool probe = false;
    bool twoQueues = false;
    bool reuseAddress = false;
    bool inFlightRebind = false;
    bool firstFenceControl = false;
    bool reverseCompletion = false;
};

static void list_adapters(IDXGIFactory4* factory)
{
    for (UINT index = 0;; ++index) {
        ComPtr<IDXGIAdapter1> adapter;
        const auto hr = factory->EnumAdapters1(index, &adapter);
        if (hr == DXGI_ERROR_NOT_FOUND) return;
        check(hr, "EnumAdapters1");
        DXGI_ADAPTER_DESC1 desc{};
        check(adapter->GetDesc1(&desc), "GetDesc1");
        if (!(desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE))
            std::printf("adapter_index=%u adapter=%ls vendor=0x%04x device=0x%04x\n",
                        index, desc.Description, desc.VendorId, desc.DeviceId);
    }
}

static constexpr SIZE_T heapSize = 65536;

using Region = std::unique_ptr<void, decltype([](void* pointer) { VirtualFree(pointer, 0, MEM_RELEASE); })>;
using Event = std::unique_ptr<void, decltype([](void* handle) { CloseHandle(handle); })>;

static ComPtr<ID3D12Heap> import_heap(ID3D12Device3* device, const void* address)
{
    ComPtr<ID3D12Heap> heap;
    check(device->OpenExistingHeapFromAddress(address, IID_PPV_ARGS(&heap)),
          "OpenExistingHeapFromAddress");
    return heap;
}

static ComPtr<ID3D12Resource> place_buffer(ID3D12Device3* device, ID3D12Heap* heap, bool omitFlag = false)
{
    auto desc = buffer(heapSize);
    const auto heapInfo = heap->GetDesc();
    if ((heapInfo.Flags & D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER) && !omitFlag)
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER;
    const auto allocation = device->GetResourceAllocationInfo(0, 1, &desc);
    std::printf("heap size=%llu flags=0x%x type=%d cpu=%d pool=%d alloc=%llu alignment=%llu\n",
                heapInfo.SizeInBytes, heapInfo.Flags, heapInfo.Properties.Type,
                heapInfo.Properties.CPUPageProperty, heapInfo.Properties.MemoryPoolPreference,
                allocation.SizeInBytes, allocation.Alignment);
    ComPtr<ID3D12Resource> resource;
    check(device->CreatePlacedResource(heap, 0, &desc, D3D12_RESOURCE_STATE_COMMON,
          nullptr, IID_PPV_ARGS(&resource)), "CreatePlacedResource");
    return resource;
}

using Bytes = std::array<unsigned char, 12>;

struct Generation {
    const unsigned int number;
    Region address;
    ComPtr<ID3D12Heap> heap;
    ComPtr<ID3D12Resource> buffer;

    Generation(ID3D12Device3* device, unsigned int id, const Bytes& initial)
        : number(id), address(VirtualAlloc(nullptr, heapSize, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE))
    {
        if (!address) throw std::runtime_error("VirtualAlloc");
        std::memcpy(address.get(), initial.data(), initial.size());
        heap = import_heap(device, address.get());
        buffer = place_buffer(device, heap.Get());
    }
};

struct BoundRead {
    unsigned int generation;
    ID3D12Resource* resource;
};

static BoundRead record_read(Commands& commands, const Generation& owner,
                             ID3D12Resource* readback, D3D12_RESOURCE_STATES before)
{
    const BoundRead capture{owner.number, owner.buffer.Get()};
    transition(commands.list.Get(), capture.resource, before, D3D12_RESOURCE_STATE_COPY_SOURCE);
    commands.list->CopyBufferRegion(readback, 0, capture.resource, 0, Bytes{}.size());
    transition(commands.list.Get(), capture.resource, D3D12_RESOURCE_STATE_COPY_SOURCE,
               D3D12_RESOURCE_STATE_COMMON);
    check(commands.list->Close(), "Close lifetime list");
    return capture;
}

static ComPtr<ID3D12Fence> make_fence(ID3D12Device* device)
{
    ComPtr<ID3D12Fence> fence;
    check(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)), "Create lifetime fence");
    return fence;
}

struct Completion {
    ComPtr<ID3D12Fence> fence;
    Event event;

    explicit Completion(ID3D12Device* device)
        : fence(make_fence(device)), event(CreateEventW(nullptr, FALSE, FALSE, nullptr))
    {
        if (!event) throw std::runtime_error("CreateEventW");
        check(fence->SetEventOnCompletion(1, event.get()), "Register lifetime completion");
    }

    UINT64 value() const
    {
        const auto result = fence->GetCompletedValue();
        if (result == static_cast<UINT64>(-1)) stop_inflight("Lifetime device removed", 0xffffffffUL);
        return result;
    }

    void signal(ID3D12CommandQueue* queue) const
    {
        check_inflight(queue->Signal(fence.Get(), 1), "Signal lifetime completion");
    }

    void await(const char* operation) const
    {
        const auto wait = WaitForSingleObject(event.get(), 5000);
        if (wait != WAIT_OBJECT_0) stop_inflight(operation, wait);
        if (value() != 1) stop_inflight(operation, 0);
    }
};

static bool read_bytes(ID3D12Resource* readback, const char* label, const Bytes& expected)
{
    void* bytes = nullptr;
    D3D12_RANGE read{0, expected.size()};
    check(readback->Map(0, &read, &bytes), "Lifetime readback Map");
    const auto result = verify(label, bytes, expected);
    D3D12_RANGE noWrite{0, 0};
    readback->Unmap(0, &noWrite);
    return result;
}

static int check_lifetime(ID3D12Device3* device, const Options& options)
{
    constexpr auto direct = D3D12_COMMAND_LIST_TYPE_DIRECT;
    constexpr auto copy = D3D12_COMMAND_LIST_TYPE_COPY;
    const Bytes oldInitial{0x10,0x11,0x12,0x13,0x14,0x15,0x16,0x17,0x18,0x19,0x1a,0x1b};
    const Bytes newInitial{0x40,0x41,0x42,0x43,0x44,0x45,0x46,0x47,0x48,0x49,0x4a,0x4b};
    const Bytes newExpected{0x40,0x41,0x42,0x43,0xa0,0xa1,0xa2,0xa3,0xa4,0xa5,0xa6,0xa7};
    auto slot = std::make_unique<Generation>(device, 1, oldInitial);
    std::unique_ptr<Generation> retired;

    const auto upload = staging(device, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    const auto oldARead = staging(device, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    const auto oldBRead = staging(device, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    const auto newRead = staging(device, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    void* bytes = nullptr;
    D3D12_RANGE noRead{0, 0};
    check(upload->Map(0, &noRead, &bytes), "Lifetime upload Map");
    std::memcpy(bytes, newExpected.data() + 4, 8);
    D3D12_RANGE written{0, 8};
    upload->Unmap(0, &written);

    const auto oldAQueue = make_queue(device, copy);
    const auto oldBQueue = make_queue(device, copy);
    const auto newQueue = make_queue(device, direct);
    const auto gateA = make_fence(device);
    const auto gateB = make_fence(device);
    const Completion oldA(device), oldB(device), fresh(device);
    Commands oldACommands(device, copy), oldBCommands(device, copy), newCommands(device, direct);
    const BoundRead captureA = record_read(oldACommands, *slot, oldARead.Get(), D3D12_RESOURCE_STATE_COMMON);
    const BoundRead captureB = record_read(oldBCommands, *slot, oldBRead.Get(), D3D12_RESOURCE_STATE_COMMON);

    const auto phase = [&](const char* label, UINT64 wantA, UINT64 wantB) {
        const auto a = oldA.value(), b = oldB.value(), n = fresh.value();
        // Only this candidate predicate is mutated. It never frees a resource.
        const bool candidateRelease = options.firstFenceControl
            ? (options.reverseCompletion ? b : a) == 1 : a == 1 && b == 1;
        std::printf("phase=%s old_a=%llu old_b=%llu new=%llu release=%s\n",
                    label, a, b, n, candidateRelease ? "allow" : "deny");
        return a == wantA && b == wantB && n == 1 && candidateRelease == (wantA == 1 && wantB == 1);
    };

    // All owners visible to submitted work live outside this try block.
    try {
        check_inflight(oldAQueue->Wait(gateA.Get(), 1), "Gate old A");
        oldACommands.execute(oldAQueue.Get());
        oldA.signal(oldAQueue.Get());
        check_inflight(oldBQueue->Wait(gateB.Get(), 1), "Gate old B");
        oldBCommands.execute(oldBQueue.Get());
        oldB.signal(oldBQueue.Get());

        // The one logical slot changes generation while both users are in flight.
        retired = std::move(slot);
        slot = std::make_unique<Generation>(device, 2, newInitial);
        transition(newCommands.list.Get(), slot->buffer.Get(), D3D12_RESOURCE_STATE_COMMON,
                   D3D12_RESOURCE_STATE_COPY_DEST);
        newCommands.list->CopyBufferRegion(slot->buffer.Get(), 4, upload.Get(), 0, 8);
        const BoundRead newCapture = record_read(newCommands, *slot, newRead.Get(), D3D12_RESOURCE_STATE_COPY_DEST);
        const bool aMatches = captureA.resource == retired->buffer.Get();
        const bool bMatches = captureB.resource == retired->buffer.Get();
        const bool nativeDistinct = newCapture.resource != captureA.resource
                                    && newCapture.resource != captureB.resource;
        const bool cpuDistinct = slot->address.get() != retired->address.get();
        const auto oldGpu = captureA.resource->GetGPUVirtualAddress();
        const auto newGpu = newCapture.resource->GetGPUVirtualAddress();
        const bool gpuDistinct = oldGpu != 0 && newGpu != 0 && oldGpu != newGpu;
        std::printf("capture current=%u old_a=%u old_b=%u old_a_matches=%d old_b_matches=%d "
                    "native_distinct=%d cpu_va_distinct=%d gpu_va_distinct=%d\n",
                    newCapture.generation, captureA.generation, captureB.generation,
                    aMatches, bMatches, nativeDistinct, cpuDistinct, gpuDistinct);
        bool pass = aMatches && bMatches && nativeDistinct && cpuDistinct && gpuDistinct
                    && captureA.generation == 1 && captureB.generation == 1 && newCapture.generation == 2;

        newCommands.execute(newQueue.Get());
        fresh.signal(newQueue.Get());
        fresh.await("Wait for new generation with both old gates closed");
        pass &= phase("new_done", 0, 0);
        pass &= read_bytes(newRead.Get(), "new_before", newExpected);

        // A CPU wait before opening the other gate orders the explicit
        // transitions on the shared old resource in either completion order.
        if (options.reverseCompletion) {
            check_inflight(gateB->Signal(1), "Open old B gate");
            oldB.await("Wait for old B");
            pass &= phase("old_b_done", 0, 1);
            check_inflight(gateA->Signal(1), "Open old A gate");
            oldA.await("Wait for old A");
        } else {
            check_inflight(gateA->Signal(1), "Open old A gate");
            oldA.await("Wait for old A");
            pass &= phase("old_a_done", 1, 0);
            check_inflight(gateB->Signal(1), "Open old B gate");
            oldB.await("Wait for old B");
        }
        pass &= phase("all_done", 1, 1);
        pass &= read_bytes(oldARead.Get(), "old_a_bytes", oldInitial);
        pass &= read_bytes(oldBRead.Get(), "old_b_bytes", oldInitial);
        pass &= verify("old_cpu_final", retired->address.get(), oldInitial);
        pass &= verify("new_cpu_final", slot->address.get(), newExpected);

        // Physical release consults the real fences, never the control predicate.
        if (oldA.value() != 1 || oldB.value() != 1) stop_inflight("Unsafe retire fence", 0);
        retired->buffer.Reset();
        retired->heap.Reset();
        if (!VirtualFree(retired->address.get(), 0, MEM_RELEASE))
            stop_inflight("Release old virtual reservation", GetLastError());
        (void)retired->address.release();
        retired.reset();
        std::puts("old_released=1");
        return pass ? 0 : 2;
    } catch (const std::exception& error) {
        stop_inflight(error.what(), static_cast<unsigned long>(E_FAIL));
    }
}

static int check_ranges(ID3D12Device3* device, void* address, const Options& options,
                        bool software, bool reuse)
{
    const Variant variant = options.variant;
    const bool shift = variant == Variant::shift_write && (!options.reuseAddress || reuse);
    constexpr UINT64 left = 20;
    constexpr UINT64 right = 24;
    std::array<unsigned char, 12> before{0x10,0x11,0x12,0x13,0x14,0x15,0x16,0x17,0,0,0,0};
    std::array<unsigned char, 12> after{0x10,0x11,0x12,0x13,0xa0,0xa1,0xa2,0xa3,0xa4,0xa5,0xa6,0xa7};
    if (reuse) {
        for (size_t i = 0; i < 8; ++i) before[i] ^= 0x40;
        for (auto& byte : after) byte ^= 0x40;
    }
    std::printf("generation=%d shift=%d\n", reuse ? 2 : 1, shift);
    const auto heap = import_heap(device, address);
    const bool omit = variant == Variant::omit_cross_adapter;
    if (omit && !(heap->GetDesc().Flags & D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER)) {
        std::puts("skip=heap_has_no_cross_adapter_flag");
        return 77;
    }
    const auto shared = place_buffer(device, heap.Get(), omit);
    const auto cpuBytes = static_cast<unsigned char*>(address);
    std::memcpy(cpuBytes + left, before.data(), before.size());

    const auto upload = staging(device, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    const auto readback = staging(device, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    void* u = nullptr;
    D3D12_RANGE noRead{0, 0};
    check(upload->Map(0, &noRead, &u), "upload Map");
    std::memcpy(u, after.data() + 4, 8);
    D3D12_RANGE uploadWritten{0, 8};
    upload->Unmap(0, &uploadWritten);

    const auto queue = make_queue(device, D3D12_COMMAND_LIST_TYPE_DIRECT);
    Commands first(device, D3D12_COMMAND_LIST_TYPE_DIRECT);
    transition(first.list.Get(), shared.Get(), D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_SOURCE);
    first.list->CopyBufferRegion(readback.Get(), 0, shared.Get(), left, before.size());

    ComPtr<ID3D12CommandQueue> writer;
    std::optional<Commands> copy, last;
    ComPtr<ID3D12Fence> writerFence;
    auto* writeList = first.list.Get();
    auto* finalList = first.list.Get();
    auto writeStart = D3D12_RESOURCE_STATE_COPY_SOURCE;
    auto readStart = D3D12_RESOURCE_STATE_COPY_DEST;
    if (options.twoQueues) {
        transition(first.list.Get(), shared.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COMMON);
        writer = make_queue(device, D3D12_COMMAND_LIST_TYPE_COPY);
        copy.emplace(device, D3D12_COMMAND_LIST_TYPE_COPY);
        last.emplace(device, D3D12_COMMAND_LIST_TYPE_DIRECT);
        check(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&writerFence)), "Create writer fence");
        writeList = copy->list.Get();
        finalList = last->list.Get();
        writeStart = readStart = D3D12_RESOURCE_STATE_COMMON;
    }
    transition(writeList, shared.Get(), writeStart, D3D12_RESOURCE_STATE_COPY_DEST);
    writeList->CopyBufferRegion(shared.Get(), right + (shift ? 1 : 0), upload.Get(), 0, 8);
    if (options.twoQueues)
        transition(writeList, shared.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COMMON);
    transition(finalList, shared.Get(), readStart, D3D12_RESOURCE_STATE_COPY_SOURCE);
    finalList->CopyBufferRegion(readback.Get(), 16, shared.Get(), left, after.size());
    transition(finalList, shared.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COMMON);
    check(first.list->Close(), "Close direct list");
    if (options.twoQueues) {
        check(copy->list->Close(), "Close copy list");
        check(last->list->Close(), "Close final direct list");
    }

    ComPtr<ID3D12Fence> fence;
    check(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)), "CreateFence");
    Event done(CreateEventW(nullptr, FALSE, FALSE, nullptr));
    if (!done) throw std::runtime_error("CreateEventW");
    check(fence->SetEventOnCompletion(2, done.get()), "SetEventOnCompletion");
    std::printf("queues=%d\n", options.twoQueues ? 2 : 1);
    first.execute(queue.Get());
    if (options.twoQueues) {
        check_inflight(queue->Signal(fence.Get(), 1), "Signal initial read");
        check_inflight(queue->Wait(writerFence.Get(), 1), "Wait for writer");
        check_inflight(writer->Wait(fence.Get(), 1), "Wait for initial read");
        copy->execute(writer.Get());
        check_inflight(writer->Signal(writerFence.Get(), 1), "Signal writer");
        last->execute(queue.Get());
    }
    check_inflight(queue->Signal(fence.Get(), 2), "Signal final read");
    const auto wait = WaitForSingleObject(done.get(), 5000);
    if (wait != WAIT_OBJECT_0) stop_inflight("WaitForSingleObject", wait);
    check(device->GetDeviceRemovedReason(), "Device execution");

    void* downloaded = nullptr;
    D3D12_RANGE readbackRead{0, 28};
    check(readback->Map(0, &readbackRead, &downloaded), "readback Map");
    const bool beforeOK = verify(software ? "cpu_to_warp" : "cpu_to_gpu", downloaded, before);
    const bool queueOK = verify(software ? "warp_readback" : "gpu_readback", static_cast<unsigned char*>(downloaded) + 16, after);
    readback->Unmap(0, &noRead);
    const bool afterOK = verify(software ? "warp_to_cpu" : "gpu_to_cpu", cpuBytes + left, after);
    return beforeOK && queueOK && afterOK ? 0 : 2;
}

static int replay(const Options& options)
{
    const Variant variant = options.variant;
    ComPtr<IDXGIFactory4> factory;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "CreateDXGIFactory1");
    if (options.list) {
        list_adapters(factory.Get());
        return 0;
    }

    ComPtr<IDXGIAdapter1> adapter;
    if (options.adapter)
        check(factory->EnumAdapters1(*options.adapter, &adapter), "EnumAdapters1");
    else
        check(factory->EnumWarpAdapter(IID_PPV_ARGS(&adapter)), "EnumWarpAdapter");
    DXGI_ADAPTER_DESC1 adapterInfo{};
    check(adapter->GetDesc1(&adapterInfo), "GetDesc1");
    const bool software = (adapterInfo.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0;
    if (software == options.adapter.has_value())
        throw std::runtime_error("Adapter type does not match the requested mode");
    std::printf("adapter=%s description=%ls vendor=0x%04x device=0x%04x\n",
                software ? "WARP" : "hardware", adapterInfo.Description,
                adapterInfo.VendorId, adapterInfo.DeviceId);

    Region cpu;
    ComPtr<ID3D12Debug> debug;
    const bool debugging = SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(&debug)));
    if (debugging) debug->EnableDebugLayer();
    ComPtr<ID3D12Device3> device;
    const auto deviceStatus = D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device));
    if (deviceStatus == DXGI_ERROR_UNSUPPORTED || deviceStatus == E_NOINTERFACE) {
        std::printf("skip=D3D12_device_unavailable hr=0x%08lx\n", static_cast<unsigned long>(deviceStatus));
        return 77;
    }
    check(deviceStatus, "D3D12CreateDevice");

    const D3D_FEATURE_LEVEL requested[]{D3D_FEATURE_LEVEL_12_2, D3D_FEATURE_LEVEL_12_1,
                                        D3D_FEATURE_LEVEL_12_0, D3D_FEATURE_LEVEL_11_1,
                                        D3D_FEATURE_LEVEL_11_0};
    D3D12_FEATURE_DATA_FEATURE_LEVELS levels{static_cast<UINT>(std::size(requested)), requested, {}};
    const auto levelStatus = device->CheckFeatureSupport(D3D12_FEATURE_FEATURE_LEVELS, &levels, sizeof(levels));
    D3D12_FEATURE_DATA_ARCHITECTURE1 arch{};
    const auto archStatus = device->CheckFeatureSupport(D3D12_FEATURE_ARCHITECTURE1, &arch, sizeof(arch));
    std::printf("feature_level=0x%x feature_level_hr=0x%08lx uma=%d cache_coherent_uma=%d architecture_hr=0x%08lx\n",
                levels.MaxSupportedFeatureLevel, static_cast<unsigned long>(levelStatus),
                arch.UMA, arch.CacheCoherentUMA, static_cast<unsigned long>(archStatus));
    D3D12_FEATURE_DATA_EXISTING_HEAPS caps{};
    const auto capability = device->CheckFeatureSupport(D3D12_FEATURE_EXISTING_HEAPS, &caps, sizeof(caps));
    std::printf("debug=%d existing_heaps=%d feature_hr=0x%08lx omit_flag=%d\n",
                debugging, caps.Supported, static_cast<unsigned long>(capability),
                variant == Variant::omit_cross_adapter);
    check(capability, "CheckFeatureSupport(EXISTING_HEAPS)");
    if (!caps.Supported) {
        std::puts("skip=existing_heaps_unsupported");
        return 77;
    }
    if (options.probe) return 0;
    if (options.inFlightRebind) return check_lifetime(device.Get(), options);

    cpu.reset(VirtualAlloc(nullptr, heapSize, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE));
    if (!cpu) throw std::runtime_error("VirtualAlloc");
    const int first = check_ranges(device.Get(), cpu.get(), options, software, false);
    if (first != 0 || !options.reuseAddress) return first;

    // The first fence completed and all views into the allocation were released.
    if (!VirtualFree(cpu.get(), heapSize, MEM_DECOMMIT))
        throw std::runtime_error("VirtualFree(MEM_DECOMMIT)");
    if (VirtualAlloc(cpu.get(), heapSize, MEM_COMMIT, PAGE_READWRITE) != cpu.get())
        throw std::runtime_error("VirtualAlloc recommit");
    const auto* begin = static_cast<const unsigned char*>(cpu.get());
    if (!std::all_of(begin, begin + heapSize, [](unsigned char byte) { return byte == 0; })) {
        std::puts("recommitted_bytes_zero=FAIL");
        return 2;
    }
    std::puts("recommitted_bytes_zero=PASS");
    return check_ranges(device.Get(), cpu.get(), options, software, true);
}

static Options parse(int argc, char** argv)
{
    Options options;
    for (int i = 1; i < argc; ++i) {
        const auto* arg = argv[i];
        if (std::strcmp(arg, "--list-adapters") == 0 && argc == 2) {
            options.list = true;
        } else if (std::strcmp(arg, "--adapter") == 0 && !options.adapter && i + 1 < argc) {
            const auto* start = argv[++i];
            const auto* end = start + std::strlen(start);
            UINT index = 0;
            const auto number = std::from_chars(start, end, index);
            if (number.ec != std::errc{} || number.ptr != end)
                throw std::runtime_error("Expected a decimal adapter index");
            options.adapter = index;
        } else if (std::strcmp(arg, "--probe") == 0 && !options.probe) {
            options.probe = true;
        } else if (std::strcmp(arg, "--two-queues") == 0 && !options.twoQueues) {
            options.twoQueues = true;
        } else if (std::strcmp(arg, "--reuse-address") == 0 && !options.reuseAddress) {
            options.reuseAddress = true;
        } else if (std::strcmp(arg, "--in-flight-rebind") == 0 && !options.inFlightRebind) {
            options.inFlightRebind = true;
        } else if (std::strcmp(arg, "--first-fence-control") == 0 && !options.firstFenceControl) {
            options.firstFenceControl = true;
        } else if (std::strcmp(arg, "--reverse-completion") == 0 && !options.reverseCompletion) {
            options.reverseCompletion = true;
        } else if (options.variant == Variant::baseline && std::strcmp(arg, "--shift-write") == 0) {
            options.variant = Variant::shift_write;
        } else if (options.variant == Variant::baseline && std::strcmp(arg, "--omit-cross-adapter") == 0) {
            options.variant = Variant::omit_cross_adapter;
        } else {
            throw std::runtime_error("Invalid arguments");
        }
    }
    if (options.probe && (options.variant != Variant::baseline || options.twoQueues
                          || options.reuseAddress || options.inFlightRebind))
        throw std::runtime_error("Probe mode does not execute a test variant");
    if (options.reuseAddress && options.variant == Variant::omit_cross_adapter)
        throw std::runtime_error("Flag omission fails before address reuse");
    if (options.inFlightRebind && (options.twoQueues || options.reuseAddress
                                   || options.variant != Variant::baseline))
        throw std::runtime_error("In-flight rebind is a separate test mode");
    if ((options.firstFenceControl || options.reverseCompletion) && !options.inFlightRebind)
        throw std::runtime_error("Lifetime controls require in-flight rebind");
    return options;
}

int main(int argc, char** argv)
{
    try {
        return replay(parse(argc, argv));
    } catch (const std::exception& error) {
        std::fprintf(stderr, "Check failed at %s\n", error.what());
        return 1;
    }
}
