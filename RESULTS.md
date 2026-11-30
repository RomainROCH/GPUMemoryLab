# CPU replay results

The recorded run used CPython 3.12.10 on Windows x64 build 26100, on an
Intel Core i7-6700HQ host. It ran 101 timed samples per strategy and workload
after 10 warmups, alternating the order of the strategies. Each sample writes
256 × 4,096 bytes. The benchmark builds the trace and runs a differential
correctness check before timing. Each timed sample includes fresh model
construction, event replay and read checking. It excludes trace generation,
explanation output, and the separate allocation peak measurement.

| CPU demand per write | Eager bytes / copies | Deferred bytes / copies | Replay p50, eager / deferred | Traced allocation peak, eager / deferred |
|---|---:|---:|---:|---:|
| None | 1,048,576 / 256 | 0 / 0 | 4.57 / 4.92 ms | 38,451 / 43,216 B |
| 16 bytes | 1,048,576 / 256 | 4,096 / 256 | 5.83 / 6.85 ms | 81,478 / 86,275 B |
| 4,096 bytes | 1,048,576 / 256 | 1,048,576 / 256 | 10.91 / 13.21 ms | 2,165,628 / 2,169,885 B |

At sparse demand the deferred strategy copies 99.61% fewer modeled bytes
while issuing the same number of modeled copies. With no reads it avoids 256
copies. Full demand preserves the copy volume. The eager strategy had a lower
wall-clock median and traced Python allocation peak in all three workloads.
Diagnostics were off for both strategies.

The [raw samples](results/windows-cpu/samples.csv) include wall and CPU time,
copy counts, copied bytes and blocked steps per replay. The [summary](results/windows-cpu/summary.json)
keeps wall-clock p50, p95 and p99, throughput at p50, aggregate CPU time and
traced Python allocation peaks. On this host the CPU timer advanced in
15.625 ms increments during the run. Many individual samples are quantized to
zero, so use the wall-clock percentiles and treat aggregate CPU times as coarse.
CPU time and traced allocations concern Python. Transfer volumes are computed
from the model and do not measure a physical bus, host-visible GPU latency,
VRAM use, or application FPS. Timed workloads use one queue and record zero
blocked steps. The standalone two-queue example records one blocked step.

## Correctness evidence

- The 12 automated tests include 20 deterministic seeds with 64 GPU write and
  retirement pairs apiece, partial CPU writes and alias reads. The suite checks
  writes into a retained allocation after freeing its name and verifies that
  the replacement allocation stays untouched.
- Three injected defects fail the explicit byte checks. They re-resolve a view
  at retirement, drop the write after a remap, or clear an entire dirty mask
  after a partial CPU store.
- The scheduler checks a later producer, a blocked same-queue cycle, FIFO
  retirement of ready overlapping writes, and a range read allowed while an
  unrelated write remains pending. Omitting the required writer's retirement
  rejects the read and names that writer.
- Before adding identifier validation, six cases in the parser test failed.
  In particular, numeric and Boolean identifiers could collapse into the same
  Python dictionary key. All six cases pass with the string-only contract.
