# GPUMemoryLab

GPUMemoryLab replays synthetic memory and queue events on the CPU. It compares an
eager byte-array oracle with a deferred readback strategy that copies only the
dirty parts requested by a CPU read. The trace shows which mapping, allocation
generation and last writer supplied each byte range.

## Reproduce

Run these commands from this directory with Python 3.12. The standard library is
sufficient.

```text
python -m unittest -v
python gpumemorylab.py examples/remap.json --explain
python benchmark.py --rounds 256 --repeats 101 --output results/replay
```

The example submits a GPU write through `stream` into generation 1 of `old`.
The copy queue completes a prerequisite after compute has already blocked.
Meanwhile, `stream` is rebound to `new`. The write still lands in the captured
backing. A partial CPU store through `alias` overwrites one byte. The reads must
return `000010ee30400000` through `alias` and `0000000000000000` through
`stream`. Deferred readback copies three bytes across two ranges, compared
with four bytes in the eager store. With `--explain`, `mapping_event` tracks
each binding and `sources` points back to the events that last wrote the
requested ranges, including the initial zero fill. Event numbers start at one.

## Trace contract

A trace is a JSON array. Names, views, queues and tickets are nonempty strings.
Offsets and sizes are in bytes. Payloads use hexadecimal text. Each queue is
FIFO. A ticket is unique within a trace. A `step` retires at most one
submission. It reports that ticket, `blocked` or `idle`. An `after` dependency
may refer to a ticket submitted later. An unsatisfied dependency blocks the
queue, so a cyclic trace can end with pending tickets. The trace explicitly
controls the order of progress across queues.

| Operation | Fields | Effect |
|---|---|---|
| `alloc` | `name`, `size` | Creates zeroed backing and advances the allocation generation. |
| `map` | `view`, `name`, `offset`, `size` | Binds or rebinds a view to part of a live allocation. |
| `free` | `name` | Removes the allocation and its views from lookup. Pending work keeps its captured backing alive. |
| `submit` | `ticket`, `queue`, optional `after`, and optional write fields `view`, `offset`, `data` | Enqueues a synchronization token or captures the backing and range of a GPU write. A buffer copy adds `source`, optional `source_offset`, and `size` to the destination `view` and optional `offset`. |
| `step` | `queue`, optional `expect` | Attempts to retire the head of the queue. |
| `cpu_write` | `view`, `offset`, `data` | Updates the named range through the current view. |
| `read` | `view`, `offset`, `size`, optional `expect` | Observes bytes through the current view and materializes any dirty bytes in the requested range. |
| `publish_copy` | `ticket`, `view`, optional `expect` | Checks whether a completed whole copy still supports an exact receipt. |
| `read_alias` | `view`, optional `expect` | Reports the source generation and range of a published receipt, `pending`, or `absent`. |

The lab requires a dependency path for overlapping GPU accesses with a writer.
A pending GPU write excludes overlapping CPU access. A pending GPU read
excludes overlapping CPU writes. A CPU access to a disjoint range
can proceed with unrelated work still pending. These are rules of the modeled
contract. An integration should translate its synchronization guarantees and
the point at which it actually captures backing before mapping its events into
this format. D3D12 or Vulkan submissions require their own API and driver tests.

## Integrate a regression

1. Record the smallest failing sequence using logical IDs, synthetic byte tags
   and explicit queue progress. Set expected byte values and retirement order
   from the runtime contract.
2. Run the replay. Inspect the first divergent observation, the backing and
   offset, and the preceding submit or blocked queue head. In a successful
   replay the `sources` ranges explain which writers supplied each CPU read.
3. Translate the resulting case into the runtime's native tests. Retain the
   portable JSON alongside any later API-specific reproduction that can be
   distributed. The current lab uses explicit synthetic events as input.

The two storage strategies are independent. They share the scheduler, whose
behavior is checked against explicit expected outcomes, including FIFO and
wait-before-submit. Replays compare CPU reads and steps, retirement identities,
pending tickets and final live backing bytes. This model covers buffer-like
ranges and successful retirement. Eviction, failure recovery, cancellation,
lost notifications, image layouts and a WARP or Vulkan adapter are future
validation work.

[Native generation lifetime](GENERATION_LIFETIME.md) · [Independent finite oracle](ORACLE_CAMPAIGN.md) Â· [Shared buffer state preflight](STATE_VALIDATION.md) Ã‚Â· [Copy generations and placement refusal](COPY_VALIDATION.md) ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â· [Trace reduction and overlap validation](TRACE_VALIDATION.md) ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â· [Measurements](RESULTS.md) ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â· [Sources and provenance](PROVENANCE.md) ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â· [MIT license](LICENSE)
