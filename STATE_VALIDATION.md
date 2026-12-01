# State preflight for logical buffer views

The preflight follows one native D3D12 buffer per allocation generation.
Several logical views can name disjoint or overlapping parts of that buffer.
A barrier recorded through any view checks and changes the state of the
entire resource. An access checks its own view bounds separately.

## Run

```text
python -B -m unittest -v
python -B resource_states.py examples/resource-state-handoff.json
python -B resource_states.py examples/resource-state-stale-wrapper.json
```

The first trace accepts a DIRECT → COPY → DIRECT handoff and reports one
blocked step for the consumer. The second exits 1 at submit. Its first wrapper
has changed the shared state to `COPY_DEST`, so the second wrapper's
`Before=COMMON` claim is stale even though its byte range is disjoint.
The rejected batch leaves no queued ticket or lease. A deliberate per-wrapper
state cache accepts this bad batch and rejects a legal cross-view use.

## Contract and integration

| Event | Fields and meaning |
|---|---|
| `alloc`, `map`, `free` | Use the same allocation generations, views and logical retirement as the byte replay. |
| `prepare_states` | `ticket`, ordered `commands`. Capture each view's backing and mapping event. A new valid plan can replace an earlier unsubmitted one. |
| `submit` | `ticket`, `queue`, optional `after`. Queue the prepared plan after validating every command and dependency. Explicit fence-only submissions set `signal_only: true`. |
| `step` | `queue`, optional `expect`. Retire one ready submission or report a blocked step. |
| `check_release` | `name`, `generation`. Authorize testing a retired backing for reclamation only after its last captured batch retires. This is a query. |

A command is either a whole-resource `barrier` with `view`, `before` and
`after`, or an `access` with `view`, `state` and optional byte `offset`
and `size` within that view. Defaults cover the entire view. For example,
after changing one buffer to `COPY_SOURCE` through the left view, a right
view access at relative offset 3 checks both this state and the bounds of
the right view. The report retains the resulting absolute range.

Submit a single execution batch at a time in the trace. If a call submits
several native command lists together, flatten them into one ordered plan.
The policy uses explicit transitions and the states `COMMON`, `COPY_SOURCE`,
`COPY_DEST` and `NON_PIXEL_SHADER_RESOURCE`. The queue names `direct`,
`copy` and `compute` represent one queue of each type. The copy queue uses
the three copy-compatible states. An access requires an explicit state.
The model starts each synchronized buffer batch in `COMMON`, consistent
with decay for D3D12 buffers at GPU completion of an execution batch. It
keeps state between commands within a batch. It omits implicit promotion,
combined states, split barriers, textures, heap-specific restrictions and
native descriptor validation.

The checker requires an ordering path between pending batches touching the
same backing, even if the logical ranges are disjoint. This is a conservative
policy for shared explicit resource-state transitions. The existing scheduler
supplies FIFO edges, forward dependencies and deterministic retirement. The
state checker rejects cycles and refuses a prepared binding when a view is
remapped before submit. Once accepted, a batch keeps its captured resource
alive until retirement. Detaching a logical name leaves these leases active,
and a newly allocated generation can progress independently. Both queues
must finish before the old backing can be reclaimed.

Export the actual wrapper plan and check it before native command submission.
Only a successful full replay is eligible for that next step. The fixture
does not create D3D12 objects or submit native GPU work. Its state-only
submissions carry metadata only and complement the separate GPU byte and
copy oracle. The suite validates an access near the end of a synthetic
4 GiB backing without allocating the byte storage.

## Native evidence and cross-API use

The [recorded WARP and GTX 970M fixture](ADAPTER_VALIDATION.md) already verifies
the same logical ranges and DIRECT → COPY → DIRECT schedule using real barriers
and fences, with reuse after the final fence. It owns a single native buffer.
The new fixture models multiple wrappers and the stale cache before
submission. It performs no additional hardware test and issues no invalid
native command.

D3D12 legacy buffer states are resource-scoped. The current enhanced D3D12
buffer barrier also covers the entire buffer, with offset zero. Vulkan can
scope a `VkBufferMemoryBarrier2` dependency to an offset and size on one
`VkBuffer`. The portable pieces are wrapper bounds, identities and
generations, queue edges, lifetime and byte expectations. For Vulkan, validate
the producer/consumer stage and access masks over the actual overlapping
range. For example, a transfer write to `[24,32)` followed by a shader read of
`[20,28)` needs an appropriate dependency for the overlapping `[24,28)`
plus any other relevant writers. Accesses from different queues require
appropriate execution and memory dependencies. Exclusive queue-family
transfers also require the applicable release/acquire protocol. This CPU
fixture submits no Vulkan work and makes no claim about distinct alias
resources or image layout transitions.

[Raw preflight results](results/resource-states/preflight.json) · [D3D12 legacy barriers and decay](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12) · [D3D12 enhanced buffer barriers](https://microsoft.github.io/DirectX-Specs/d3d/D3D12EnhancedBarriers.html#buffer-barriers) · [Vulkan buffer memory barriers](https://docs.vulkan.org/refpages/latest/refpages/source/VkBufferMemoryBarrier2.html)
