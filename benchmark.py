"""Replay synthetic transfer workloads and retain per-replay CPU measurements."""

import argparse
import csv
import json
import math
from pathlib import Path
import platform
import statistics
import time
import tracemalloc

from gpumemorylab import Deferred, Eager, Simulator, compare

SIZE = 4096
READ_SIZES = {"unread": 0, "read-16": 16, "read-all": SIZE}
MODELS = {"eager": Eager, "deferred": Deferred}


def workload(rounds, read_size):
    yield {"op": "alloc", "name": "p", "size": SIZE}
    yield {"op": "map", "view": "stream", "name": "p", "offset": 0, "size": SIZE}
    yield {"op": "map", "view": "cpu", "name": "p", "offset": 0, "size": SIZE}
    for index in range(rounds):
        ticket = f"write-{index}"
        tag = bytes([index % 251 + 1])
        yield {"op": "submit", "ticket": ticket, "queue": "copy", "view": "stream",
               "data": (tag * SIZE).hex()}
        yield {"op": "step", "queue": "copy", "expect": ticket}
        if read_size:
            offset = index * 31 % (SIZE - read_size + 1)
            yield {"op": "read", "view": "cpu", "offset": offset, "size": read_size,
                   "expect": (tag * read_size).hex()}


def time_sample(trace, model):
    start_cpu = time.process_time_ns()
    start_wall = time.perf_counter_ns()
    replay = Simulator(trace, model).run()
    elapsed_wall = time.perf_counter_ns() - start_wall
    elapsed_cpu = time.process_time_ns() - start_cpu
    return elapsed_wall, elapsed_cpu, replay.metrics


def peak_sample(trace, model):
    tracemalloc.start()
    try:
        # Hold the replay until after reading the peak, as in the timing run.
        replay = Simulator(trace, model).run()
        return tracemalloc.get_traced_memory()[1], replay.metrics
    finally:
        tracemalloc.stop()


def percentile(samples, fraction):
    return sorted(samples)[math.ceil(len(samples) * fraction) - 1]


def run(rounds, repeats, warmup, output):
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    summary = {"python": platform.python_version(), "os": platform.platform(),
               "machine": platform.machine(), "wall_clock": "perf_counter_ns", "cpu_clock": "process_time_ns",
               "rounds": rounds, "repeats": repeats, "warmup": warmup, "write_size": SIZE,
               "workloads": {}}
    for scenario, read_size in READ_SIZES.items():
        trace = tuple(workload(rounds, read_size))
        compare(trace)
        results = {name: [] for name in MODELS}
        for index in range(warmup + repeats):
            order = list(MODELS) if index % 2 == 0 else list(reversed(MODELS))
            for name in order:
                wall_ns, cpu_ns, metrics = time_sample(trace, MODELS[name])
                if index >= warmup:
                    results[name].append((wall_ns, cpu_ns))
                    rows.append({"workload": scenario, "strategy": name, "sample": index - warmup,
                                 "wall_ns": wall_ns, "cpu_ns": cpu_ns, "copied_bytes": metrics.transferred,
                                 "copies": metrics.transfers, "blocked_steps": metrics.blocked_steps})
        entry = {}
        for name, samples in results.items():
            peak, metrics = peak_sample(trace, MODELS[name])
            wall, cpu = zip(*samples)
            p50 = statistics.median(wall)
            entry[name] = {"wall_p50_ns": p50, "wall_p95_ns": percentile(wall, .95),
                           "wall_p99_ns": percentile(wall, .99),
                           "aggregate_cpu_ns": sum(cpu),
                           "zero_cpu_samples": cpu.count(0),
                           "writes_per_wall_second": round(rounds * 1e9 / p50) if p50 else None,
                           "peak_traced_bytes": peak, "copied_bytes": metrics.transferred,
                           "copies": metrics.transfers, "blocked_steps": metrics.blocked_steps}
        summary["workloads"][scenario] = entry
    with (output / "samples.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report = json.dumps(summary, indent=2) + "\n"
    (output / "summary.json").write_text(report, encoding="utf-8")
    print(report, end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=64)
    parser.add_argument("--repeats", type=int, default=101)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    if args.rounds < 1 or args.repeats < 1 or args.warmup < 0:
        parser.error("rounds and repeats must be positive and warmup nonnegative")
    run(args.rounds, args.repeats, args.warmup, args.output)


if __name__ == "__main__":
    main()
