# Physical adapter validation

This test uses two overlapping logical byte ranges in one placed D3D12 buffer
over a 64 KiB existing heap. Its observations concern those subranges and
their backing. Runtime placement wrappers and shader binding are outside the
fixture.

## Run

Build from an x64 Visual Studio developer command prompt, using the Windows SDK.

```bat
cl /W4 /WX /EHsc /std:c++20 /O2 /MT native\warp_overlap.cpp /Fo"%TEMP%\gpumemorylab_warp.obj" /link d3d12.lib dxgi.lib /OUT:"%TEMP%\gpumemorylab_warp.exe"
"%TEMP%\gpumemorylab_warp.exe" --list-adapters
"%TEMP%\gpumemorylab_warp.exe" --probe
"%TEMP%\gpumemorylab_warp.exe" --adapter 1 --probe
"%TEMP%\gpumemorylab_warp.exe" --adapter 1
"%TEMP%\gpumemorylab_warp.exe" --adapter 1 --two-queues --reuse-address
"%TEMP%\gpumemorylab_warp.exe" --adapter 1 --two-queues --reuse-address --shift-write
```

WARP is the default. Choose a physical adapter explicitly using its decimal
index from the current enumeration. Index 1 is an example from the recorded
machine. The list excludes software adapters and does not create devices.
`--probe` queries the selected device and returns before allocation or command
submission. Each test independently checks existing-heap support before GPU
submission. The fixture enables the D3D12 debug layer when it can acquire it.

Exit 0 means the selected checks passed. Exit 77 means a capability was absent,
or the cross-adapter negative control did not apply to the returned heap.
Exit 2 means a byte check failed. Exit 1 means invalid input or an API/setup
failure. With `--omit-cross-adapter`, the recorded expected rejection is
`CreatePlacedResource: 0x80070057`. Inspect the failing operation as well as
the exit status.

## Observed results

Windows 11 build 26100, in-box D3D12 and WARP 10.0.26100.9818, Windows SDK
10.0.26100.0, MSVC 19.44.35228. The debug layer was unavailable. All runs were
sequential and used the same synthetic byte patterns.

| Adapter | Feature level | UMA / coherent UMA | Existing heaps | Result |
|---|---|---|---|---|
| System WARP | 12.1 | yes / yes | yes | Pass on one and two queues. Reuse passes after the final fence. |
| NVIDIA GeForce GTX 970M, driver 32.0.15.8253 | 12.1 | no / no | yes | Same functional results as WARP on this fixture. |
| Intel HD Graphics 530, driver 31.0.101.2115 | 12.1 | yes / yes | no | Exit 77 before allocation or submission. |

On WARP and the GTX 970M, the GPU readback and CPU view both returned
`10111213a0a1a2a3a4a5a6a7` in the positive run. A one-byte offset shift
made both observations fail with `1011121314a0a1a2a3a4a5a6`. The two
adapters returned a shared cross-adapter heap and rejected placement with
`E_INVALIDARG` when the resource flag was deliberately omitted.

With `--two-queues`, the direct queue reads the initial bytes, the copy queue
writes the overlap, and the direct queue reads the final bytes. Explicit fences
order the handoffs and the resource returns to `COMMON` at each handoff.
The direct wait for the writer is queued before the writer signal. The test
keeps command objects, resources and backing alive until the final fence.
If completion cannot be confirmed after submission, the standalone process
exits without first unwinding those owners.

With `--reuse-address`, the first generation completes and releases its views
before the test decommits and recommits the same reserved virtual address.
The test checks the entire 64 KiB region for zeros before writing a distinct
pattern. Both adapters returned `50515253e0e1e2e3e4e5e6e7` after the second
fence. Combining reuse, two queues and the offset negative control left the
first generation clean and failed both second-generation reads as expected.
This is reuse after completed work. See the [native logical-rebind fixture](GENERATION_LIFETIME.md) for a separate in-flight lifetime test and the [CPU regression suite](TRACE_VALIDATION.md) for the trace model.

The results establish byte visibility for the tested heap, adapters and
execution order. They do not measure throughput or validate Windows 10 LTSC,
other drivers or runtime placement integration.
[Raw adapter matrix and source digest](results/windows-warp/adapter-matrix.txt)

[DXGI enumeration](https://learn.microsoft.com/en-us/windows/win32/api/dxgi/nf-dxgi-idxgifactory1-enumadapters1) Â· [D3D12 resource-state synchronization](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12)
