"""Replay the same byte checks with three device-local admission budgets."""

import argparse
import json

from gpumemorylab import compare

SIZE = 4


def scenario(budget, repeats):
    if type(budget) is not int or budget < 0:
        raise ValueError("budget must be a nonnegative byte count")
    if type(repeats) is not int or repeats < 1:
        raise ValueError("repeats must be a positive count")

    trace = []
    resident = 0
    refused = 0

    def add(op, **fields):
        trace.append({"op": op, **fields})

    def backing(name):
        add("alloc", name=name, size=SIZE)
        add("map", name=name, view=name, offset=0, size=SIZE)

    def transfer(ticket, queue, source, dest, after=()):
        add("submit", ticket=ticket, queue=queue, view=dest, source=source,
            size=SIZE, after=list(after))

    def retire(ticket, queue):
        add("step", queue=queue, expect=ticket)

    def admit(name, payload):
        nonlocal resident, refused
        system = f"system-{name}"
        backing(system)
        add("cpu_write", view=system, offset=0, data=payload)
        if resident + SIZE > budget:
            refused += 1
            return system
        local = f"local-{name}"
        backing(local)
        transfer(f"stage-{name}", "stage", system, local)
        retire(f"stage-{name}", "stage")
        resident += SIZE
        return local

    backing("out-old")
    old = admit("old", "10111213")
    transfer("read-old", "slow", old, "out-old", after=["release"])
    retire("blocked", "slow")

    # The admitted old slot remains accounted for while a reader is pending.
    # A refused new slot stays in authoritative system storage.
    backing("out-new")
    new = admit("new", "a0a1a2a3")
    for index in range(repeats):
        ticket = f"read-new-{index}"
        transfer(ticket, "fast", new, "out-new")
        retire(ticket, "fast")
        add("read", view="out-new", offset=0, size=SIZE, expect="a0a1a2a3")

    add("submit", ticket="release", queue="signal")
    retire("release", "signal")
    retire("read-old", "slow")
    add("read", view="out-old", offset=0, size=SIZE, expect="10111213")
    return trace, refused, resident


def evaluate(budget, repeats=3):
    trace, refused, peak_local = scenario(budget, repeats)
    _, replay = compare(trace, explain=True)
    upload = local = system = 0
    for event in replay.timeline:
        if event["kind"] != "retire" or event["copy_from"] is None:
            continue
        if event["ticket"].startswith("stage-"):
            upload += event["size"]
        elif event["copy_from"]["backing"][0].startswith("local-"):
            local += event["size"]
        else:
            system += event["size"]
    return {
        "budget": budget, "new_reads": repeats, "refusals": refused,
        "peak_local_bytes": peak_local, "upload_bytes": upload,
        "local_consumer_bytes": local, "system_consumer_bytes": system,
        "blocked_steps": replay.metrics.blocked_steps,
        "cpu_readback_bytes": replay.metrics.transferred,
        "verified_reads": sum(event["kind"] == "read" for event in replay.timeline),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=int, action="append", help="modeled device-local bytes")
    parser.add_argument("--repeats", type=int, default=3, help="reads of the new payload")
    args = parser.parse_args()
    try:
        cases = [evaluate(budget, args.repeats) for budget in (args.budget or [0, SIZE, 2 * SIZE])]
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(cases, indent=2))


if __name__ == "__main__":
    main()
