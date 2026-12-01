# Deferred copies and backing generations

The CPU replay now records both ends of a buffer copy and separates byte
completion from publication of an exact copy receipt. The fixtures use only
invented allocations and data on the CPU.

## Reproduce

```text
python -B -m unittest -v
python -B gpumemorylab.py examples/copy-generations.json --explain
python -B placement_probe.py
```

A copy is a `submit` with destination `view`, optional destination `offset`,
source `source`, optional `source_offset`, and positive byte `size`. It
captures both backing identities, generations and ranges at submission. It
reads the captured source at retirement, after its dependencies. The deferred
store reads GPU-authoritative bytes. Earlier readback is unnecessary.

A pending copy holds both allocations. In the model, freeing a name removes
its lookup entries while the submitted work retains the old allocation. Work
against an old destination can retire without modifying a replacement. A
pending GPU read excludes overlapping CPU writes and unordered GPU writes.
Read-only access to the source can proceed; pending writes exclude overlapping
CPU reads and writes. The model rejects a copy between overlapping ranges in
one backing. Runtime adapters must provide the API barriers, scheduling and
lifetime rules that make these observations valid.

An exact publication is an explicit `publish_copy` with `ticket` and
destination `view`. It returns `pending`, `partial`, `stale` or
`published`. Only a completed copy covering both captured views in full can
publish to the exact live destination span. This can be a whole logical view
into a larger allocation. A later overlapping CPU or GPU write invalidates
the destination proof, including before the first publication. A disjoint
write preserves it. A pending overlapping GPU write withholds a matching
receipt until retirement. Freeing the destination also invalidates it. A read of
`read_alias` on a view returns `[source_name, generation, offset, size]` or
`"absent"`, with `"pending"` for a previously published span awaiting an
overlapping write. This receipt describes where the destination bytes came from.
It remains historical when the source changes or retires. Actual memory
aliasing is represented by multiple views of a backing via `map`.

## Cases and controls

| Scenario | Expected observation |
|---|---|
| Source logical name reused before completion | Destination receives `1011121314151617` from source generation 1. Generation 2 retains `3031323334353637`. |
| Destination logical name reused before completion | The same operation retires against the old generation. The replacement keeps `4041424344454647` and publication is stale. |
| Old copy completes after a newer copy into recycled names | Both captured copies retire in order of their fences. Only the newer destination and its source-generation receipt are visible through current names. |
| Partial copy with a destination subview | Only four bytes change. Even the exact subview cannot turn the result into a whole-view receipt. |
| Separate CPU or GPU destination overwrite | An overlapping write revokes the receipt. An unrelated byte outside the span leaves it valid. |
| Forward dependency, remap and writer | The scheduler covers 12 valid permutations of the selected events. The destination receives the producer bytes through the captured source. |

These cases include mutants that re-resolve the source or destination,
misclassify a partial copy, and forget invalidation. The reducer now follows
source writers through copy chains. On the stale-source control with 40 idle
events, it reduced **57 events to 12** in **30 evaluations** and **39 replay
calls** while preserving the original wrong bytes. It retains source and
destination binding events and the trusted source writer. The reducer
continues to target byte mismatches, including those resulting from copies.
It preserves explicit prerequisites of retained submissions and verifies the
retained trace's scheduling. It may delete unrelated FIFO predecessors.
Use `keep` to preserve an observed wait or other schedule event that matters
independently of the bytes. See [trace validation](TRACE_VALIDATION.md) for its minimality conditions.

## Admission refusal with an older reader pending

The placement fixture compares the same four-byte payloads at modeled local
budgets 0, 4 and 8. An old consumer stays queued behind a fence while one or
more consumers read a new payload. When local admission fails, new consumers
copy from the authoritative system buffer. Retaining the admitted old slot
lets its consumer finish later. Selecting the old resident slot as a fallback
fails the known-byte oracle.

| Local byte budget | Refusals | Modeled upload bytes | Bytes fetched by consumers from system / local | Peak admitted local bytes |
|---:|---:|---:|---:|---:|
| 0 | 2 | 0 | 16 / 0 | 0 |
| 4 | 1 | 4 | 12 / 4 | 4 |
| 8 | 0 | 8 | 0 / 16 | 8 |

Each case reads the old payload once and the new payload three times. It
produces the same four verified readbacks, totaling 16 CPU-materialized bytes,
and one blocked queue step. Counters separate uploads, local and system
consumer bytes, CPU-visible readback and admitted memory. The budget counts
only admitted slots, while staging/readback and general host memory are
outside that counter. CPU time, GPU time, wait duration and actual residency
or PCIe traffic are outside this run. Increasing `--repeats` changes the
modeled reuse, with uploads staying fixed. At one and 16 new reads, the
zero-budget case reads 8 and 68 bytes from system memory respectively.
The eight-byte budget stages eight bytes in either case. [Raw CPU results](results/copy-validation/cpu.json)

## Portability and next native check

The byte oracle and stale-generation controls can be reused by D3D12 and Vulkan
backends. A D3D12 adapter binds resources and tracks the state of the resource
used by its views. A Vulkan adapter must apply the buffer usages and memory
dependencies of its own API, including queue-family ownership or explicit
concurrent sharing when relevant. Native resource-state scope stays separate
from the logical byte intervals of the oracle. The [existing Windows adapter
fixture](ADAPTER_VALIDATION.md) covers a single buffer with logical subranges,
explicit `COMMON` handoffs and reuse after completion. Two independently
tracked runtime wrappers over one buffer need their own integration check.
D3D12 enhanced buffer barriers currently address a whole buffer. For that
wrapper case, a useful pre-submit negative control would change the resource
state through one view, then show that a stale per-view state on a second
view is rejected before recording a native copy.

A native throughput comparison becomes useful once a maintainer needs the
reuse break-even for a specific memory path. The relevant experiment holds
content, GPU reads, checksum and queue dependencies constant while recording
copy time, GPU consumer time, CPU submission time, waits and local/non-local
budgets separately. [MemPoolTest](https://github.com/TheRealMJP/MemPoolTest)
already measures read throughput across D3D12 memory pools. For a new run,
the additional question is whether refusal plus an in-flight old reader
changes correctness or lifetime on the candidate placement path. A modern GPU
would be useful only after choosing that concrete path and acceptance test.

[D3D12 CopyBufferRegion](https://learn.microsoft.com/en-us/windows/win32/api/d3d12/nf-d3d12-id3d12graphicscommandlist-copybufferregion) Ãƒâ€šÃ‚Â· [D3D12 enhanced buffer barriers](https://microsoft.github.io/DirectX-Specs/d3d/D3D12EnhancedBarriers.html#d3d12_buffer_barrier) Ãƒâ€šÃ‚Â· [Vulkan vkCmdCopyBuffer](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdCopyBuffer.html) Ãƒâ€šÃ‚Â· [Vulkan synchronization](https://docs.vulkan.org/spec/latest/chapters/synchronization.html)
