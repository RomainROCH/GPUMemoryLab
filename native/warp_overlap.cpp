// SPDX-License-Identifier: MIT
// Functional WARP check of two byte ranges in one diagnostic heap buffer.
#include <windows.h>
#include <dxgi1_4.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <array>
#include <cstdio>
#include <cstring>
#include <memory>
#include <stdexcept>

using Microsoft::WRL::ComPtr;

static void check(HRESULT hr, const char* operation)
{
    if (FAILED(hr)) {
        std::fprintf(stderr, "%s: 0x%08lx\n", operation, static_cast<unsigned long>(hr));
        throw std::runtime_error(operation);
    }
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

enum class Variant { baseline, shift_write, omit_cross_adapter };

static int replay(Variant variant)
{
    const bool shift = variant == Variant::shift_write;
    constexpr UINT64 heapSize = 65536;
    constexpr UINT64 left = 20;
    constexpr UINT64 right = 24;
    const std::array<unsigned char, 12> before{0x10,0x11,0x12,0x13,0x14,0x15,0x16,0x17,0,0,0,0};
    const std::array<unsigned char, 12> after{0x10,0x11,0x12,0x13,0xa0,0xa1,0xa2,0xa3,0xa4,0xa5,0xa6,0xa7};
    using Region = std::unique_ptr<void, decltype([](void* pointer) { VirtualFree(pointer, 0, MEM_RELEASE); })>;
    Region cpu(VirtualAlloc(nullptr, heapSize, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE));
    if (!cpu) throw std::runtime_error("VirtualAlloc");

    ComPtr<ID3D12Debug> debug;
    const bool debugging = SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(&debug)));
    if (debugging) debug->EnableDebugLayer();
    ComPtr<IDXGIFactory4> factory;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "CreateDXGIFactory1");
    ComPtr<IDXGIAdapter1> adapter;
    check(factory->EnumWarpAdapter(IID_PPV_ARGS(&adapter)), "EnumWarpAdapter");
    DXGI_ADAPTER_DESC1 adapterInfo{};
    check(adapter->GetDesc1(&adapterInfo), "GetDesc1");
    if (!(adapterInfo.Flags & DXGI_ADAPTER_FLAG_SOFTWARE))
        throw std::runtime_error("Expected a software adapter");
    ComPtr<ID3D12Device3> device;
    check(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)),
          "D3D12CreateDevice");
    D3D12_FEATURE_DATA_EXISTING_HEAPS caps{};
    const auto capability = device->CheckFeatureSupport(D3D12_FEATURE_EXISTING_HEAPS, &caps, sizeof(caps));
    std::printf("adapter=WARP debug=%d existing_heaps=%d feature_hr=0x%08lx shift=%d omit_flag=%d\n",
                debugging, caps.Supported, static_cast<unsigned long>(capability), shift,
                variant == Variant::omit_cross_adapter);
    if (FAILED(capability) || !caps.Supported) return 77;

    ComPtr<ID3D12Heap> heap;
    check(device->OpenExistingHeapFromAddress(cpu.get(), IID_PPV_ARGS(&heap)),
          "OpenExistingHeapFromAddress");
    auto desc = buffer(heapSize);
    const auto heapInfo = heap->GetDesc();
    if ((heapInfo.Flags & D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER) && variant != Variant::omit_cross_adapter)
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER;
    const auto allocation = device->GetResourceAllocationInfo(0, 1, &desc);
    std::printf("heap size=%llu flags=0x%x type=%d cpu=%d pool=%d alloc=%llu alignment=%llu\n",
                heapInfo.SizeInBytes, heapInfo.Flags, heapInfo.Properties.Type,
                heapInfo.Properties.CPUPageProperty, heapInfo.Properties.MemoryPoolPreference,
                allocation.SizeInBytes, allocation.Alignment);
    ComPtr<ID3D12Resource> shared;
    check(device->CreatePlacedResource(heap.Get(), 0, &desc, D3D12_RESOURCE_STATE_COMMON,
          nullptr, IID_PPV_ARGS(&shared)), "CreatePlacedResource");
    const auto cpuBytes = static_cast<unsigned char*>(cpu.get());
    std::memcpy(cpuBytes + left, before.data(), before.size());

    const auto upload = staging(device.Get(), D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    const auto readback = staging(device.Get(), D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    void* u = nullptr;
    D3D12_RANGE noRead{0, 0};
    check(upload->Map(0, &noRead, &u), "upload Map");
    std::memcpy(u, after.data() + 4, 8);
    D3D12_RANGE uploadWritten{0, 8};
    upload->Unmap(0, &uploadWritten);

    D3D12_COMMAND_QUEUE_DESC queueDesc{};
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    check(device->CreateCommandQueue(&queueDesc, IID_PPV_ARGS(&queue)), "CreateCommandQueue");
    check(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&allocator)),
          "CreateCommandAllocator");
    check(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator.Get(), nullptr,
          IID_PPV_ARGS(&list)), "CreateCommandList");
    transition(list.Get(), shared.Get(), D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_SOURCE);
    list->CopyBufferRegion(readback.Get(), 0, shared.Get(), left, before.size());
    transition(list.Get(), shared.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COPY_DEST);
    list->CopyBufferRegion(shared.Get(), right + (shift ? 1 : 0), upload.Get(), 0, 8);
    transition(list.Get(), shared.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE);
    list->CopyBufferRegion(readback.Get(), 16, shared.Get(), left, after.size());
    check(list->Close(), "Close");
    ComPtr<ID3D12Fence> fence;
    check(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)), "CreateFence");
    using Event = std::unique_ptr<void, decltype([](void* handle) { CloseHandle(handle); })>;
    Event done(CreateEventW(nullptr, FALSE, FALSE, nullptr));
    if (!done) throw std::runtime_error("CreateEventW");
    ID3D12CommandList* work[]{list.Get()};
    queue->ExecuteCommandLists(1, work);
    check(queue->Signal(fence.Get(), 1), "Signal");
    check(fence->SetEventOnCompletion(1, done.get()), "SetEventOnCompletion");
    if (WaitForSingleObject(done.get(), 5000) != WAIT_OBJECT_0)
        throw std::runtime_error("Fence did not complete");
    check(device->GetDeviceRemovedReason(), "Device execution");

    void* downloaded = nullptr;
    D3D12_RANGE readbackRead{0, 28};
    check(readback->Map(0, &readbackRead, &downloaded), "readback Map");
    const bool beforeOK = verify("cpu_to_warp", downloaded, before);
    const bool queueOK = verify("warp_readback", static_cast<unsigned char*>(downloaded) + 16, after);
    readback->Unmap(0, &noRead);
    const bool afterOK = verify("warp_to_cpu", cpuBytes + left, after);
    return beforeOK && queueOK && afterOK ? 0 : 2;
}

int main(int argc, char** argv)
{
    Variant variant = Variant::baseline;
    if (argc == 2 && std::strcmp(argv[1], "--shift-write") == 0)
        variant = Variant::shift_write;
    else if (argc == 2 && std::strcmp(argv[1], "--omit-cross-adapter") == 0)
        variant = Variant::omit_cross_adapter;
    else if (argc != 1) {
        std::fprintf(stderr, "Usage: warp_overlap [--shift-write | --omit-cross-adapter]\n");
        return 1;
    }
    try {
        return replay(variant);
    } catch (const std::exception& error) {
        std::fprintf(stderr, "WARP check failed at %s\n", error.what());
        return 1;
    }
}
