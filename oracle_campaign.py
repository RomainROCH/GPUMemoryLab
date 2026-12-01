"""Compare the bounded oracle with both byte stores and the state preflight."""

import argparse
from collections import Counter
import hashlib
from itertools import combinations, permutations, product
import json
from pathlib import Path
import platform
import re

from gpumemorylab import Deferred, Eager, Simulator, TraceError
from independent_oracle import Rejection, copy_replay, state_replay
from resource_states import StateSimulator

BASE = "a0e8e52f326e31a1f9c771cbdf9e844f5108c90f"
COMMON, SRC, DST = "COMMON", "COPY_SOURCE", "COPY_DEST"


def event(op, **fields):
    return {"op": op, **fields}


def alloc(name, size):
    return event("alloc", name=name, size=size)


def bind(view, name, size, offset=0):
    return event("map", name=name, view=view, offset=offset, size=size)


def submit(ticket, queue, after=(), **fields):
    return event("submit", ticket=ticket, queue=queue, after=list(after), **fields)


def step(queue):
    return event("step", queue=queue)


def store(view, payload, offset=0):
    return event("cpu_write", view=view, offset=offset, data=payload)


def observe(view, size=4):
    return event("read", view=view, offset=0, size=size)


def alias_probes():
    return [event("publish_copy", ticket="copy", view="dst"), event("read_alias", view="dst")]


def churn(name, mode):
    if mode == "keep":
        return []
    replacement = name if mode == "recycle" else name + "-other"
    detach = [event("free", name=name)] if mode == "recycle" else []
    tags = {"src": "60616263", "dst": "b0b1b2b3"}
    return detach + [alloc(replacement, 4), bind(name, replacement, 4), store(name, tags[name])]


def copy_cases():
    spans = [(size, src, dst) for size in range(1, 5)
             for src, dst in product(range(5 - size), repeat=2)]
    changes = [("none", None, None, None)]
    changes += [("cpu", *args) for args in product(("src", "dst"), (0, 3), ("pre", "post"))]
    changes += [("gpu", *args) for args in product(("src", "dst"), (0, 3), ("unordered", "before", "after"))]
    for (size, origin, dest), (move_src, move_dst), (kind, view, offset, when) in product(
            spans, product(("keep", "remap", "recycle"), repeat=2), changes):
        case = [alloc("src", 4), alloc("dst", 4), bind("src", "src", 4), bind("dst", "dst", 4),
                bind("original-src", "src", 4), bind("original-dst", "dst", 4),
                store("src", "10111213"), store("dst", "90919293")]
        deps = ["gate", "change"] if when == "before" else ["gate"]
        case += [submit("copy", "transfer", deps, source="src", source_offset=origin,
                        view="dst", offset=dest, size=size), step("transfer"), *alias_probes()]
        case += churn("src", move_src) + churn("dst", move_dst)
        if kind == "cpu" and when == "pre":
            case.append(store(view, "fe", offset))
        if kind == "gpu":
            case += [submit("change", "writer", ["copy"] if when == "after" else [],
                            view=view, offset=offset, data="fe"), step("writer")]
        case += [submit("gate", "signal"), step("signal"), step("transfer"), *alias_probes()]
        if kind == "cpu" and when == "post":
            case.append(store(view, "fe", offset))
        if kind == "gpu" and when == "after":
            case.append(step("writer"))
        case += [*alias_probes(), observe("src"), observe("dst")]
        if move_src != "recycle":
            case.append(observe("original-src"))
        if move_dst != "recycle":
            case.append(observe("original-dst"))
        yield case


def self_copies():
    for size in range(1, 5):
        for origin, dest in product(range(5 - size), repeat=2):
            yield [
                alloc("buf", 4), bind("src", "buf", 4), bind("dst", "buf", 4),
                store("src", "10111213"),
                submit("copy", "transfer", source="src", source_offset=origin,
                       view="dst", offset=dest, size=size),
                step("transfer"), observe("dst"),
            ]


def barrier(view, before, after):
    return {"op": "barrier", "view": view, "before": before, "after": after}


def use(view, state):
    return {"op": "access", "view": view, "state": state}


def prep(ticket, *commands):
    return event("prepare_states", ticket=ticket, commands=list(commands))


def shared(overlap):
    return [alloc("buf", 8), bind("left", "buf", 4), bind("right", "buf", 4, 2 if overlap else 4)]


def command_words():
    alphabet = [(None, SRC), (None, DST), (COMMON, SRC), (COMMON, DST),
                (SRC, DST), (DST, SRC), (SRC, COMMON), (DST, COMMON)]
    for count in (1, 2, 3):
        for word, overlap, queue in product(product(alphabet, repeat=count), (False, True), ("direct", "copy")):
            commands = []
            for view, (before, after) in zip(("left", "right", "left"), word):
                commands.append(use(view, after) if before is None else barrier(view, before, after))
            yield shared(overlap) + [prep("work", *commands), submit("work", queue), step(queue)]


def handoff_cases():
    for mutation, dependency, reader, arrival, probe, progress in product(
            ("none", "remap-before", "identical-rebind", "recycle-before", "recycle-after"),
            ("none", "direct", "bridge"), ("direct", "copy"),
            permutations(("write", "bridge", "read")), ("none", "early", "late"),
            ("copy-first", "reader-first")):
        case = shared(True) + [prep("write", barrier("left", COMMON, DST), use("left", DST)),
                               prep("read", barrier("right", COMMON, SRC), use("right", SRC))]
        recycle = [event("free", name="buf"), *shared(True)]
        if mutation == "remap-before":
            case.append(bind("right", "buf", 4, 3))
        elif mutation == "identical-rebind":
            case.append(bind("right", "buf", 4, 2))
        elif mutation == "recycle-before":
            case += recycle
        prereq = {"none": [], "direct": ["write"], "bridge": ["bridge"]}
        submissions = {
            "write": submit("write", "copy"),
            "bridge": submit("bridge", "compute", ["write"] if dependency == "bridge" else [],
                             signal_only=True),
            "read": submit("read", reader, prereq[dependency]),
        }
        case += [submissions[ticket] for ticket in arrival]
        if mutation == "recycle-after":
            case += recycle
        # The written order covers at most one retirement per step.
        if progress == "reader-first":
            case.append(step(reader))
        case.append(step("copy"))
        release = event("check_release", name="buf", generation=1)
        if probe == "early":
            case.append(release)
        case += [step(queue) for queue in ("compute", "direct", "copy", "compute", "direct", "copy")]
        if probe == "late":
            case.append(release)
        yield case


def decay_cases():
    for before, separate in product((COMMON, DST), (False, True)):
        write = barrier("left", COMMON, DST)
        read = barrier("right", before, SRC)
        if separate:
            yield shared(False) + [prep("write", write), submit("write", "direct"), step("direct"),
                                   prep("read", read), submit("read", "direct"), step("direct")]
        else:
            yield shared(False) + [prep("work", write, read), submit("work", "direct"), step("direct")]


def reference(trace, family, native=False):
    try:
        if family in {"copies", "self_copies"}:
            return copy_replay(trace)
        return state_replay(trace, native_common=native)
    except Rejection as error:
        return {"rejected": error.event, "reason": error.reason, "observations": error.observations}


def normalized_observations(replay):
    return [(number, op, result) for number, op, _, result in replay.observations] if replay else []


def rejection_reason(message):
    markers = (
        ("CPU access overlaps pending GPU write", "pending write"),
        ("CPU access overlaps pending GPU read", "pending read"),
        ("unordered ", "unordered"),
        ("stale binding", "stale plan"),
        ("tracked state is", "state"),
        ("cannot release", "held"),
        ("dependency cycle", "cycle"),
        ("copy ranges overlap", "overlap"),
    )
    return next((reason for marker, reason in markers if marker in message), message)


def subject(trace, family, model=Eager, simulator=None):
    replay = None
    try:
        replay = ((simulator or Simulator)(trace, model) if family in {"copies", "self_copies"}
                  else (simulator or StateSimulator)(trace))
        replay.run()
    except TraceError as error:
        message = str(error)
        match = re.match(r"event (\d+):", message)
        if not match and "dependency cycle" not in message:
            raise
        return {"rejected": int(match[1]) if match else 0, "reason": rejection_reason(message),
                "observations": normalized_observations(replay)}
    outcomes = {"observations": normalized_observations(replay), "pending": replay.pending()}
    if family in {"copies", "self_copies"}:
        outcomes["image"] = {name: (generation, data.hex())
                             for name, (generation, data) in replay.image().items()}
    else:
        outcomes["retained"] = replay.retained()
    return outcomes


def signature(before, after):
    if before == after:
        return "agree_reject" if "rejected" in before else "agree_accept"
    return "different"


def run_campaign():
    sections = {}
    shortest = {}
    factories = {"copies": copy_cases, "command_words": command_words,
                 "handoffs": handoff_cases, "decay_boundaries": decay_cases, "self_copies": self_copies}

    def keep(label, trace, expected, actual):
        if label not in shortest or len(trace) < len(shortest[label]["trace"]):
            shortest[label] = {"trace": trace, "oracle": expected, "subject": actual}

    for family, build in factories.items():
        counts = Counter()
        for trace in build():
            expected = reference(trace, family)
            counts["traces"] += 1
            models = (("eager", Eager), ("deferred", Deferred)) if family in {"copies", "self_copies"} else (("state", None),)
            for label, model in models:
                actual = subject(trace, family, model)
                outcome = signature(expected, actual)
                counts[f"{label}_{outcome}"] += 1
                if outcome == "different":
                    keep(f"{family}_{label}_unexpected", trace, expected, actual)
            if family == "self_copies" and "rejected" not in expected:
                counts["legacy_same_resource_refusal"] += 1
                keep("self_copy_legacy_only_refusal", trace, {"legacy": "refuse"}, expected)
            if family in {"command_words", "decay_boundaries"}:
                native = reference(trace, family, native=True)
                if "rejected" not in native and "rejected" in expected:
                    counts["documented_native_only"] += 1
                    keep(f"{family}_native_only", trace, native, expected)
                elif "rejected" in native and "rejected" not in expected:
                    counts["policy_only"] += 1
                    keep(f"{family}_policy_only", trace, native, expected)
        sections[family] = dict(counts)
    return sections, shortest


def supported_witness(trace, boundary):
    """Check the closed syntax of a deletion candidate from these state seeds."""
    declared = set()
    bound = set()
    prepared = set()
    submitted = set()
    for item in trace:
        op = item["op"]
        if op == "alloc":
            declared.add(item["name"])
        elif op == "map":
            if item["name"] not in declared:
                return False
            bound.add(item["view"])
        elif op == "prepare_states":
            if any(row["view"] not in bound for row in item["commands"]):
                return False
            prepared.add(item["ticket"])
        elif op == "submit":
            if item["ticket"] not in prepared:
                return False
            submitted.add(item["ticket"])
    if prepared != submitted:
        return False
    if not boundary:
        return len(submitted) == 1
    # Keep two batches and a real retirement boundary between them.
    prefix = []
    for item in trace:
        if item["op"] == "submit" and item["ticket"] == "read":
            earlier = reference(prefix, "decay_boundaries", native=True)
            return ("write" in submitted
                    and any(op == "step" and ticket == "write"
                            for _, op, ticket in earlier.get("observations", ())))
        prefix.append(item)
    return False


def minimize_native_witness(seed, boundary=False):
    for size in range(1, len(seed) + 1):
        for candidate in combinations(seed, size):
            if not supported_witness(candidate, boundary):
                continue
            native = reference(candidate, "command_words", native=True)
            policy = reference(candidate, "command_words")
            if "rejected" not in native and "rejected" in policy:
                return {"trace": candidate, "oracle": native, "profile": policy,
                        "subject": subject(candidate, "command_words")}
    raise AssertionError("no valid witness remains")


def documented_minima(shortest):
    witnesses = {
        label: minimize_native_witness(shortest[label]["trace"], label == "decay_boundaries_native_only")
        for label in ("command_words_native_only", "decay_boundaries_native_only")
        if label in shortest
    }
    # Keep source promotion, destination promotion and explicit BeforeState
    # allowances equally visible, even when they have the same verdict.
    for label, command in (("destination_promotion", use("left", DST)),
                           ("promotable_before_state", barrier("left", SRC, DST))):
        seed = shared(False) + [prep("work", command), submit("work", "direct"), step("direct")]
        witnesses[label] = minimize_native_witness(seed)
    return witnesses


def self_copy_witness(shortest):
    seed = shortest["self_copy_legacy_only_refusal"]["trace"]
    trace = [row for row in seed if row["op"] in {"alloc", "map", "submit", "step"}]
    expected = reference(trace, "self_copies")
    assert "rejected" not in expected
    return {"trace": trace, "abstract": expected, "subject": subject(trace, "self_copies"),
            "legacy": "refuse_same_resource"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write the JSON report and minimized generated traces")
    args = parser.parse_args()
    sections, shortest = run_campaign()
    files = ("independent_oracle.py", "oracle_campaign.py", "gpumemorylab.py", "resource_states.py",
             "test_independent_oracle.py")
    report = {
        "baseline": BASE, "python": platform.python_version(),
        "source_sha256_utf8_lf": {
            name: hashlib.sha256(Path(__file__).with_name(name).read_text(encoding="utf-8-sig").encode()).hexdigest()
            for name in files
        },
        "sections": sections, "shortest": shortest,
        "minimal_native_witnesses": documented_minima(shortest),
        "self_copy_witness": self_copy_witness(shortest),
    }
    text = json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps(sections, indent=2))
    if any(label.endswith(("_unexpected", "_policy_only")) for label in shortest):
        parser.exit(1, "The bounded campaign found an unexpected discrepancy.\n")


if __name__ == "__main__":
    main()
