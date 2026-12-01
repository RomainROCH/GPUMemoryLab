# Independent copy and resource-state oracle

This campaign compares GPUMemoryLab with an independent CPU reference over
a finite domain. The production replay and its validation policy are unchanged
from baseline `a0e8e52f326e31a1f9c771cbdf9e844f5108c90f`.

## Reproduce

```text
python -B -m unittest -v test_independent_oracle
python -B oracle_campaign.py --out results/independent-oracle/campaign.json
```

[The raw report](results/independent-oracle/campaign.json) includes file digests,
per-family counts, and the witness traces with both verdicts. The oracle
imports only the Python standard library. The campaign adapter alone calls
GPUMemoryLab. The reference enumerates all permutations of at most three
tickets, filters them by independently derived FIFO and declared precedence,
and checks each retirement as a legal prefix. It obtains bytes from a sparse
history of overlapping writes, backing generations from allocation history,
and receipt validity from writes after a copy. State commands are projected
onto their native backing and evaluated as a continuous state word. These are
independent derivations of the declared contract.

## Exact finite space

| Family | Input grid | Traces | Agreed accept | Agreed reject |
|---|---|---:|---:|---:|
| Deferred copies | All paired offsets for widths 1–4 in four-byte views (30), source and destination each kept, remapped or recycled (9), and the interference patterns below (21) | 5,670 | 5,430 | 240 |
| One-batch state words | All words of length 1–3 over eight commands, with two view geometries and two queue types | 2,336 | 96 | 2,240 |
| Handoffs and lifetime | Five binding changes, three dependency graphs, two reader queues, six arrival orders, three release probes and two progress orders | 1,080 | 153 | 927 |
| Decay boundary | `Before=COMMON` or `COPY_DEST`, in one batch or separated by a completed batch on the direct queue | 4 | 2 | 2 |
| Same backing copies | Every paired offset for widths 1–4 in two views of the same four-byte backing | 30 | 14 | 16 |

There are **9,120 traces and 14,820 subject comparisons**. Each byte trace is
checked against both eager and deferred storage. Accepted traces compare queue
progress and pending tickets, plus published aliases and final live byte
images or retained state leases. Rejections compare the event, normalized
reason and observations before refusal. All comparisons agree on the modeled
policy. The six campaign sensitivity tests include five injected subject
defects. They cover snapshot-at-submit, decay between commands in one batch,
release after only one fence, an early DIRECT consumer, and ignored remap
identity when geometry stays unchanged.

In the deferred-copy grid, offset pair counts are
`4² + 3² + 2² + 1² = 30`. A forward ticket pauses the copy before the
interference. The 21 patterns are no additional write, a CPU byte write
at offset 0 or 3 in either view before or after retirement (8), and a GPU
byte write at either offset in either view with no dependency, ordered
before the copy or ordered after it (12). The two views begin in distinct
backings. A remap preserves the original allocation and its witness alias.
A recycle unbinds the old generation while the pending copy still retains it.

The eight state commands are access as `COPY_SOURCE` or `COPY_DEST`,
`COMMON` to either copy state, transitions between the two copy states,
and either copy state back to `COMMON`. The two logical views alternate
during one execution batch. They overlap or are disjoint, and the queue
is DIRECT or COPY.

The handoff grid crosses unmodified bindings, a changed rebind, an identical
rebind, recycling before submit, and recycling after submit. The consumer
may have no explicit dependency, wait directly for the writer, or wait
through a signal-only bridge. The writer uses COPY, the bridge uses COMPUTE,
and the consumer uses DIRECT or COPY. The progress sequence attempts the
consumer first or starts with COPY. Reclamation is unqueried or checked
early or late. A state dependency cycle is rejected before the first event.
The byte families are acyclic. They do not model execution of unrelated
work alongside a byte-queue dependency cycle.

## Where the policy and the API differ

The D3D12 comparison is a separate calculation for ordinary buffers in the
legacy COPY_SOURCE/COPY_DEST subset. Its starting state is COMMON. It permits
an implicit copy-state promotion on first relevant access. It permits a
promotable legacy BeforeState when the effective buffer state is COMMON.
The latter matters after a completed ExecuteCommandLists batch. Neither
rule resets a buffer after one command within a batch. There are **681**
native-rule admissions refused by the explicit GPUMemoryLab profile in the
command-word and decay families. These are specification-derived verdicts.
They are expected policy differences. [Microsoft promotion and decay rules](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12#implicit-state-transitions)

The report includes a four-event witness for each copy-state promotion and
for the promotable-BeforeState allowance. It also retains a witness with
two submits and an intervening retirement for decay (eight events). Witness search tries
all admissible event subsets of each seed in increasing size. For the decay
witness, it keeps both submits and the observed retirement boundary.
The fixed command word stays intact, and no global minimality is claimed
beyond these constraints. For example, an allocation, a view, a plan with
just `access COPY_DEST`, and its submit reproduce the destination promotion
difference in four events.

The **14** non-intersecting same-backing copies pass the synthetic byte oracle.
A legacy D3D12 lowering needs to refuse or stage these when both addresses
refer to the same native buffer. Its subresource cannot have source and
destination legacy states simultaneously. D3D12 enhanced barriers support
non-intersecting self copies under their applicable access rules. In Vulkan,
the corresponding check uses the source and destination memory intervals,
usage flags and synchronization scopes. A minimal byte-copy witness keeps
one allocation, two logical views, one submit and one retirement.
[Microsoft enhanced self-copy contract](https://microsoft.github.io/DirectX-Specs/d3d/D3D12EnhancedBarriers.html#self-resource-copy) · [Vulkan copy validity](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdCopyBuffer.html#_valid_usage)

## Transfer and limits

A deferred-copy implementation can replay the forward producer case and
check the captured destination generation, last-writer bytes and final
consumer lease. An implementation with two placement wrappers over one
buffer can export native resource identity, logical bounds, mapping event,
queue dependency and execution-batch boundary. These fields let it apply
the stale-state, early wait and same-resource lowering controls. Byte and
lifetime expectations are portable. The adapter supplies the API's actual
state or barrier contract. An interval-fuzz result alone does not establish
the corresponding queue and resource lifetime.

The oracle intentionally covers the generated grammar, including the closed
subset used for witness reduction. Its inputs use small invented buffers,
a bounded number of tickets and fixed families of schedules, and omit
textures, heap-specific restrictions, combined read states, split barriers,
residency, real fences and native GPU executions. The established WARP and
GTX 970M results remain separate native evidence. Agreement across this
space does not validate all traces, drivers or runtime integrations.
