# Reduce and validate a failing trace

The reducer keeps the first byte mismatch reported by a deterministic replay.
Run it with Python 3.12 from the repository root. Supply a trace that already
reports an expected-byte mismatch. For an independent runtime observation,
encode the operations in the trace and put the contract's required bytes in
`expect`.
A custom Python replay can instead call `reduce_trace(..., replay=callback)`
with a deterministic simulator that raises `ObservationMismatch`.

```text
python -B -m unittest -v
python -B gpumemorylab.py examples/overlapping-placements.json --explain
python -B -m reduce_trace failing.json --out reduced.json --keep 6 --max-checks 256
python -B measure_reduction.py --out reduction-run
```

The check at the selected read retains its original event, expected and actual
bytes, absolute backing range, allocation and generation, and mapping event.
An eager replay checks the candidate through the end, with only the target
assertion removed. It verifies the same trusted byte value, writer ranges and
writer binding events, including any rebinding of the captured view while
its write is pending. The writer context comes from the trusted replay.
Missing prerequisites and malformed traces are
rejected. Pass `--keep` for fixture assertions whose presence is part of the
contract, such as a blocked attempt before a producer retires. The report maps
retained events back to one-based event numbers in the input.

The search removes chunks of events, then attempts single deletions. A
completed search is one-event minimal under the probe and the retained
constraints. The result can still admit simultaneous deletions. The predicate
assumes a deterministic replay and the shared simulator contract. The search
does not edit operands, reorder events or reduce final-image/queue-only
differences. Budget exhaustion returns the last verified trace with
`one_minimal: false`.

## Overlapping placements

The fixture uses two views at byte ranges `[20,28)` and `[24,32)` of one
synthetic backing. A CPU write through the first view seeds the overlap. A GPU
write through the second overwrites it after an explicit producer ticket. A
later partial CPU write can change one of those bytes. The fixed example keeps
the old backing live when the second view is remapped.

The suite enumerates every order of a GPU step attempt, a later producer
submission, producer retirement and a disjoint CPU read, fixing producer
submission before retirement. The remap case adds a fifth event. Crossing the
orders with presence or absence of the partial CPU overwrite gives
`2 × (4!/2 + 5!/2) = 144` cases. The trusted outcomes are specified as
literal bytes and expected queue outcomes. The wrong-offset control must
fail in all 144 cases. A control that re-resolves the view at retirement
must fail in the 110 cases where remapping happens before that retirement,
and pass in the other 34 cases. This is exhaustive for these events and
policies. It uses no order-pruning assumptions.

The fixture expresses a CPU model contract for buffer byte ranges. A native
port must validate resource alignment, barriers, capability flags, visibility,
and queue ordering under its API. See [Microsoft queue wait](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12commandqueue-wait)
and [Vulkan memory association](https://docs.vulkan.org/spec/latest/chapters/resources.html).
CPU runs establish bytes, scheduling and diagnostic behavior. WARP and physical
adapter performance require their own measurements.

## Measurement protocol

Record the source commit, tool versions, OS build and architecture, plus any
adapter, driver, runtime, capabilities and skip codes for native runs. Fix the
synthetic workload, seeds, working set and warmup. Keep raw samples and record
clock source, sample count and variability. Alternate strategy order where
comparing candidates. Use paired or ABBA blocks for native comparisons and
keep cache conditions explicit. Measure copy volume, operations, blocking
and peak memory independently from elapsed time. Mark modeled counts and
timing as such, and keep transfer benchmarks apart from presentation
timing. [Original replay measurements](RESULTS.md)

The reducer measurement reports wall time and counts calls to the candidate
probe or trusted replay. The standard measurement runs the three injected
faults over the same padded trace, reversing the variant order every other
sample. It preserves the explicitly selected blocked step. Timing includes
candidate checks and excludes fixture generation, module import and writing
output. No native graphics execution occurs.

## Method sources

[Zeller and Hildebrandt, 2002](https://www.st.cs.uni-saarland.de/publications/details/zeller-tse-2002/)
describe failure-preserving reduction. [LLVM Reduce](https://llvm.org/docs/CommandGuide/llvm-reduce.html)
uses a separate interestingness test. The lab's event deletion and byte matcher
are original Python code. [Loom 0.7.3](https://docs.rs/loom/0.7.3/loom/) explores
the Rust/C11 model, and [NIST ACTS](https://csrc.nist.gov/Projects/automated-combinatorial-testing-for-software)
offers constrained t-way coverage. This suite is small enough for complete
enumeration under its own rules.

## Recorded reducer run

The [raw samples](results/trace-reduction/raw.csv) and [summary](results/trace-reduction/summary.json)
bind the measurement to a clean implementation commit. The run used 21 samples
per injected fault after three warmups. All three reduce from 77 events to 12,
using 33 evaluations, counting the original, and 44 total calls to the candidate
probe or trusted replay. All retain the first mismatching read, the two binding
generations and the explicit blocked step. Wall-clock medians ranged from 3.52
to 4.18 ms on the x64 Windows host. The extra 64 events are known synthetic
noise. These numbers characterize this fixture and do not estimate reductions
for arbitrary runtime traces.

## Windows WARP overlap check

The [native source](native/warp_overlap.cpp) targets the same byte geometry.
It asks DXGI for the WARP adapter and verifies the software flag. A single
placed buffer covers a 64 KiB diagnostic heap. Two application ranges overlap
inside that buffer. The CPU seeds the first range, then two GPU readbacks
bracket a queue-ordered write into the second range. After a fence, the CPU
also reads the wrapped allocation directly.

From an x64 Visual Studio developer command prompt, build with Microsoft C++
Build Tools and an installed Windows SDK.

```bat
cl /W4 /WX /EHsc /std:c++20 /O2 /MT native\warp_overlap.cpp /Fo"%TEMP%\gpumemorylab_warp.obj" /link d3d12.lib dxgi.lib /OUT:"%TEMP%\gpumemorylab_warp.exe"
"%TEMP%\gpumemorylab_warp.exe"
"%TEMP%\gpumemorylab_warp.exe" --shift-write
"%TEMP%\gpumemorylab_warp.exe" --omit-cross-adapter
```

| Mode | Observed on Windows 11 build 26100 |
|---|---|
| Baseline | Exit 0. GPU reads the CPU bytes, and both readback paths see `10111213a0a1a2a3a4a5a6a7` after the fence. |
| Shift write by one byte | Exit 2. CPU-to-WARP still succeeds. The two post-fence reads expose `1011121314a0a1a2a3a4a5a6`. |
| Omit the resource's cross-adapter flag | Exit 1. This heap advertises shared cross-adapter backing, and `CreatePlacedResource` returns `E_INVALIDARG` without the matching flag. The existing-heaps query succeeded in both variants. |

The capability skip is exit 77. The flag negative control is specific to heaps
that report `SHARED_CROSS_ADAPTER`. Keep its result separate on other heaps.
The recorded run used SDK 10.0.26100.0, MSVC 19.44.35228, system WARP
10.0.26100.9818 and no debug layer. The [raw log](results/windows-warp/overlap.txt)
includes the source digest and capability fields. These checks cover one
queue and explicit fence visibility. Driver coverage, Windows 10 LTSC,
physical adapters, sparse bindings and GPU throughput remain unmeasured.

The next useful native comparison would run the same bytes and wrong-offset
control on an adapter reporting support for existing heaps, then separately
record a capability skip from an adapter that reports no support. Share only
the OS build, adapter family, driver/runtime versions, capability result,
exit and observed bytes. [OpenExistingHeapFromAddress](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12device3-openexistingheapfromaddress) · [D3D12 resource flags](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/ne-d3d12-d3d12_resource_flags)
