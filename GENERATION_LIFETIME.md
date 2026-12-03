# Native lifetime across a logical rebind

The fixture submits two reads of generation 1 to separate COPY queues while
keeping two CPU-signaled gates closed. The submitted command lists capture
the old native buffer. The same application slot then moves to an independently
allocated generation 2. A third, DIRECT queue writes and reads generation 2
to completion while both old completion fences remain at zero. The CPU then
opens each old gate in turn and waits for that user's completion. The
reverse run finishes B first. Each old batch uses explicit
`COMMON → COPY_SOURCE → COMMON` transitions, ordered by the gate and CPU
wait between batches.

The retirement decision uses the two real GPU completion fences. The fixture
drops the old resource and heap owners after both users complete and records
a successful `VirtualFree`. Queued work, command objects and backing
remain alive through the waits. On a submission failure or timeout the
standalone process exits without unwinding owners that may still be in use.
No intentional undefined GPU work is submitted.

The test recycles **one logical slot**. It verifies distinct native resource
objects and distinct CPU and GPU virtual addresses for concurrently live
generations. It does not remap an old virtual address or test physical page
reuse. The [older address-reuse fixture](ADAPTER_VALIDATION.md) handles
same-VA recommit after completed work.

## Reproduce

From an x64 Visual Studio developer command prompt, with the Windows SDK:

```bat
cl /W4 /WX /EHsc /std:c++20 /O2 /MT native\warp_overlap.cpp /Fo"%TEMP%\gpumemorylab_warp.obj" /link d3d12.lib dxgi.lib /OUT:"%TEMP%\gpumemorylab_warp.exe"
"%TEMP%\gpumemorylab_warp.exe" --in-flight-rebind
"%TEMP%\gpumemorylab_warp.exe" --in-flight-rebind --reverse-completion
"%TEMP%\gpumemorylab_warp.exe" --in-flight-rebind --first-fence-control
"%TEMP%\gpumemorylab_warp.exe" --in-flight-rebind --reverse-completion --first-fence-control
```

The default adapter is WARP. For an authorized physical run use
`--list-adapters`, verify the chosen current decimal index with
`--adapter <index> --probe`, then prefix the lifetime flags with that
selector. The fixture checks existing heap support. Exit 77 represents a
capability skip, exit 1 an API or setup failure, and exit 2 a failed
observation. The two control commands should exit 2. They check a deliberately
incomplete first-fence predicate only. The actual release path still requires
both fences and verifies successful virtual release.

The independent CPU oracle builds the byte expectations and lifetime
checkpoints from constants and sets of completed users. It parses the
native log and checks the capture identities, ordered phases, byte strings
and release marker. It uses no simulator, D3D12 calls or native fixture code.

```text
python -B -m unittest -v test_native_lifetime
python -B native_lifetime_oracle.py <log-of-one-run>
```

Pass `--reverse-completion` and/or `--negative-control` to the oracle for
the corresponding captures. Inspect the executable exit separately.

## Observed

| Check | A first | B first |
|---|---|---|
| New GPU readback completes | Old A=0, old B=0, release denied | Old A=0, old B=0, release denied |
| One old user finishes | A=1, B=0, release denied | A=0, B=1, release denied |
| Both old users finish | A=1, B=1, release allowed | A=1, B=1, release allowed |
| Mutated first-fence decision with one user finished | Detects a false permit, exit 2 | Detects a false permit, exit 2 |

WARP and the GTX 970M each passed both positive orders and failed both
negative controls as expected. The old GPU readbacks and final CPU view
contained `101112131415161718191a1b`. The new GPU readback before
the old gates opened and the final CPU view both contained
`40414243a0a1a2a3a4a5a6a7`. The release marker followed successful completion
of both old fences and `VirtualFree`.

Compilation and observed native runtime evidence are recorded separately
in [the raw matrix](results/generation-lifetime/native.txt). The run used
Windows 11 build 26100, SDK 10.0.26100.0, MSVC 19.44.35228, system WARP
10.0.26100.9818 and NVIDIA GTX 970M driver 32.0.15.8253. The debug layer
was unavailable. The raw report binds the result to the original
`e39f441d5f39d49e538a1643d41ebb16b79e3f41` baseline and exact source and
executable digests.

## Scope and precedents

Published Xbox2Windows fixtures already cover fence-delayed reuse,
multi-queue texture retirement, and progress on one queue while another is
gated. This fixture combines two orders of independent old-buffer completion
with early GPU progress after logical rebinding, outside the stand-in.
vkd3d-proton's sync tests cover fence behavior and multiple-fence completion.
[Lease case](https://github.com/R0Y00/Xbox2Windows/pull/2280) ·
[Texture retirement](https://github.com/R0Y00/Xbox2Windows/pull/2443) ·
[Queue progress](https://github.com/R0Y00/Xbox2Windows/pull/2218) ·
[Multiple queue retirement](https://github.com/R0Y00/Xbox2Windows/pull/3509) ·
[vkd3d-proton fence tests](https://github.com/HansKristian-Work/vkd3d-proton/blob/55efc5324aec1c94387540d77df352a4f0435be3/tests/d3d12_sync.c#L1511)

The API contract relies on application-owned resources while commands are
submitted, GPU-side queue waits, and actual completion fence values.
A removed device does not count as completion. The portable expectations
are binding identity, byte isolation, independent progress and retire after
all uses. A Vulkan counterpart would supply its own buffer lifetime,
queue-family and synchronization rules. This matrix provides no evidence
for Windows 10 LTSC, NVIDIA Ada, physical-memory recycling, queue throughput
or other backends.
[Microsoft command-list lifetime](https://learn.microsoft.com/en-us/windows/win32/direct3d12/recording-command-lists-and-bundles) ·
[Microsoft queue waits](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12commandqueue-wait) ·
[Microsoft fence values](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12fence-getcompletedvalue) ·
[Microsoft multi-engine synchronization](https://learn.microsoft.com/en-us/windows/win32/direct3d12/user-mode-heap-synchronization) ·
[Vulkan buffer destruction](https://docs.vulkan.org/refpages/latest/refpages/source/vkDestroyBuffer.html)
