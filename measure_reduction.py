"""Measure reduction of the three deterministic trace faults."""

import argparse
import csv
import json
from pathlib import Path
import platform
import statistics
import subprocess

from gpumemorylab import Eager, Simulator
from reduce_trace import reduce_trace
from test_gpumemorylab import DropAfterRemap, DropOtherDirtyBytes, RebindAtRetirement
from test_reduce_trace import padded_trace

MODELS = {
    "rebind": (RebindAtRetirement, Eager),
    "drop": (DropAfterRemap, Eager),
    "dirty-mask": (Simulator, DropOtherDirtyBytes),
}


def samples(noise, repeats, warmup):
    trace = padded_trace(noise)
    for index in range(warmup + repeats):
        order = list(MODELS) if index % 2 == 0 else list(reversed(MODELS))
        for name in order:
            simulator, model = MODELS[name]
            result = reduce_trace(trace, replay=lambda items: simulator(items, model).run(),
                                  keep=(noise + 6,))
            if not result.one_minimal or result.failure.event != noise + 12:
                raise RuntimeError(f"reduction failed its control for {name}")
            if index >= warmup:
                yield {
                    "variant": name, "sample": index - warmup, "input_events": len(trace),
                    "output_events": len(result.trace), "checks": result.checks,
                    "probe_and_reference_calls": result.replays,
                    "wall_ns": round(result.seconds * 1_000_000_000),
                    "source_event": result.failure.event, "observed": result.failure.actual,
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--noise", type=int, default=64)
    parser.add_argument("--repeats", type=int, default=21)
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or args.noise < 0 or args.warmup < 0:
        parser.error("repeats must be positive, noise and warmup nonnegative")
    root = Path(__file__).resolve().parent
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=root, check=True,
                           capture_output=True, text=True).stdout != ""
    rows = list(samples(args.noise, args.repeats, args.warmup))
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "raw.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = {"commit": head, "worktree_dirty": dirty, "python": platform.python_version(),
               "os": platform.platform(), "arch": platform.machine(), "extra_events": args.noise,
               "repeats": args.repeats, "warmup": args.warmup, "variants": {}}
    for model in MODELS:
        subset = [row for row in rows if row["variant"] == model]
        wall = sorted(row["wall_ns"] for row in subset)
        p95 = wall[(len(wall) * 95 + 99) // 100 - 1]
        p99 = wall[(len(wall) * 99 + 99) // 100 - 1]
        summary["variants"][model] = {
            "input_events": subset[0]["input_events"], "output_events": subset[0]["output_events"],
            "checks": subset[0]["checks"],
            "probe_and_reference_calls": subset[0]["probe_and_reference_calls"],
            "wall_p50_ns": statistics.median(wall), "wall_p95_ns": p95, "wall_p99_ns": p99,
        }
    report = json.dumps(summary, indent=2) + "\n"
    (args.out / "summary.json").write_text(report, encoding="utf-8")
    print(report, end="")


if __name__ == "__main__":
    main()
