"""Reduce a synthetic trace while preserving its first byte mismatch."""

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from time import perf_counter

from gpumemorylab import Eager, ObservationMismatch, Simulator, TraceError, compare


@dataclass(frozen=True)
class ReadFailure:
    event: int
    subject: str
    expected: str
    actual: str
    mapping: int
    backing: tuple
    oracle_bytes: str
    observed_sources: tuple
    writer_bindings: tuple
    rebindings: tuple
    copy_sources: tuple


@dataclass(frozen=True)
class Reduction:
    trace: tuple
    source_events: tuple
    failure: ReadFailure
    checks: int
    replays: int
    one_minimal: bool
    seconds: float


def _read_failure(trace, events, mismatch):
    # Replay the entire candidate with the trusted store. Only the assertion
    # being diagnosed is suppressed, so even an invalid suffix rejects it.
    clean = list(trace)
    index = mismatch.event_number - 1
    clean[index] = {key: value for key, value in clean[index].items() if key != "expect"}
    timeline = Simulator(clean, Eager, explain=True).run().timeline
    read = next(item for item in timeline if item["event"] == mismatch.event_number)
    by_event = {entry["event"]: entry for entry in timeline}
    by_ticket = {entry["ticket"]: entry for entry in timeline if entry["kind"] == "submit"}
    maps_by_view = {}
    for entry in timeline:
        if entry["kind"] == "map":
            maps_by_view.setdefault(entry["view"], []).append(entry)

    def original(number):
        return events[number - 1]

    sources = []
    bindings = []
    rebindings = {}
    copy_sources = []
    visited = set()

    def remember_binding(entry, start, stop):
        bindings.append((original(start), original(entry["mapping_event"]), entry["backing"],
                         entry["offset"], entry["size"]))
        for change in maps_by_view.get(entry["view"], ()):
            if start < change["event"] < stop:
                rebindings[original(change["event"])] = (change["view"], change["backing"],
                                                        change["offset"], change["size"])

    for span in read["sources"]:
        sources.append((original(span["event"]), span["offset"], span["size"]))

    work = [span["event"] for span in reversed(read["sources"])]
    while work:
        number = work.pop()
        if number in visited:
            continue
        visited.add(number)
        source = by_event[number]
        if source["kind"] == "retire":
            submit = by_ticket[source["ticket"]]
            remember_binding(submit, submit["event"], number)
            copied = source.get("copy_from")
            if copied is not None:
                remember_binding(copied, submit["event"], number)
                for span in copied["writers"]:
                    copy_sources.append((original(number), original(span["event"]),
                                         span["offset"], span["size"]))
                work.extend(span["event"] for span in reversed(copied["writers"]))
        elif source["kind"] == "cpu_write":
            remember_binding(source, number, number)
    return ReadFailure(original(mismatch.event_number), mismatch.subject, mismatch.expected,
                       mismatch.actual, original(read["mapping_event"]), read["backing"],
                       read["data"], tuple(sources), tuple(bindings),
                       tuple((event, *rebindings[event]) for event in sorted(rebindings)),
                       tuple(copy_sources))


def reduce_trace(trace, *, replay=compare, keep=(), max_checks=256):
    """Delete events under a deterministic probe. Keep indexes are one-based."""
    start = perf_counter()
    trace = tuple(trace)
    current = tuple(range(1, len(trace) + 1))
    pinned = set(keep)
    if any(type(number) is not int or number not in current for number in pinned):
        raise ValueError("keep indexes must refer to an original event")
    if type(max_checks) is not int or max_checks < 1:
        raise ValueError("max_checks must be a positive integer")
    replays = 0

    def probe(items, source_events, required_event=None):
        nonlocal replays
        replays += 1
        try:
            replay(items)
        except ObservationMismatch as error:
            if error.kind != "read" or error.expected == error.actual:
                return None
            event = source_events[error.event_number - 1]
            if required_event is None or required_event == event:
                replays += 1
                return _read_failure(items, source_events, error)
        return None

    failure = probe(trace, current)
    if failure is None:
        raise TraceError("reduction requires a failing read with expected and observed bytes")
    checks = 1
    pinned.update((failure.event, failure.mapping))
    pinned.update(number for number, _, _ in failure.observed_sources)
    for event, mapping, *_ in failure.writer_bindings:
        pinned.update((event, mapping))
    pinned.update(event for event, *_ in failure.rebindings)
    pinned.update(source for _, source, _, _ in failure.copy_sources)

    granularity = 2
    seen = {current}
    while True:
        removable = [number for number in current if number not in pinned]
        if not removable:
            minimal = True
            break
        chunk_size = (len(removable) + granularity - 1) // granularity
        for offset in range(0, len(removable), chunk_size):
            removed = set(removable[offset:offset + chunk_size])
            proposal = tuple(number for number in current if number not in removed)
            if proposal in seen:
                continue
            if checks >= max_checks:
                return Reduction(tuple(trace[number - 1] for number in current), current,
                                 failure, checks, replays, False, perf_counter() - start)
            seen.add(proposal)
            checks += 1
            candidate = tuple(trace[number - 1] for number in proposal)
            try:
                reproduced = probe(candidate, proposal, failure.event)
            except TraceError:
                # A missing dependency, invalid range or different assertion is inconclusive.
                continue
            if reproduced == failure:
                current = proposal
                granularity = max(2, granularity - 1)
                break
        else:
            if chunk_size == 1:
                minimal = True
                break
            granularity = min(len(removable), granularity * 2)
    return Reduction(tuple(trace[number - 1] for number in current), current, failure,
                     checks, replays, minimal, perf_counter() - start)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="failing JSON trace")
    parser.add_argument("--out", required=True, type=Path, help="path for the reduced JSON trace")
    parser.add_argument("--keep", type=int, action="append", default=[],
                        help="preserve an original event number, may be repeated")
    parser.add_argument("--max-checks", type=int, default=256, help="limit candidate evaluations")
    args = parser.parse_args()
    try:
        if args.trace.resolve() == args.out.resolve():
            raise ValueError("output must be separate from the input trace")
        trace = json.loads(args.trace.read_text(encoding="utf-8"))
        if not isinstance(trace, list):
            raise TraceError("trace must be a JSON array")
        reduced = reduce_trace(trace, keep=args.keep, max_checks=args.max_checks)
        args.out.write_text(json.dumps(reduced.trace, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    report = asdict(reduced)
    del report["trace"]
    report["input_events"] = len(trace)
    report["output_events"] = len(reduced.trace)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
