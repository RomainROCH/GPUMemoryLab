"""Independent CPU expectations and checker for the D3D12 lifetime witness."""

import argparse
from pathlib import Path


def expected(reverse=False):
    initial = bytes(range(0x10, 0x1C))
    patch = bytes(range(0xA0, 0xA8))
    old = initial.hex()
    new = (bytes(range(0x40, 0x44)) + patch).hex()
    first = "old_b" if reverse else "old_a"
    checkpoints = (
        ("new_done", {"new"}),
        (first + "_done", {"new", first}),
        ("all_done", {"new", "old_a", "old_b"}),
    )
    return {
        "capture": {
            "current": "2", "old_a": "1", "old_b": "1", "old_a_matches": "1",
            "old_b_matches": "1", "native_distinct": "1", "cpu_va_distinct": "1",
            "gpu_va_distinct": "1",
        },
        "phases": [
            {"phase": label, **{user: str(int(user in done)) for user in ("old_a", "old_b", "new")},
             "release": "allow" if {"old_a", "old_b"} <= done else "deny"}
            for label, done in checkpoints
        ],
        "bytes": {"new_before": new, "old_a_bytes": old, "old_b_bytes": old,
                  "old_cpu_final": old, "new_cpu_final": new},
    }


def fields(line):
    values = {}
    for pair in line.split():
        name, value = pair.split("=", 1)
        if name in values:
            raise ValueError(f"duplicate field {name!r}")
        values[name] = value
    return values


def verify_log(text, negative_control=False, reverse=False):
    reference = expected(reverse)
    lines = text.splitlines()
    capture = [fields(line.removeprefix("capture ")) for line in lines if line.startswith("capture ")]
    if capture != [reference["capture"]]:
        raise ValueError(f"unexpected captured binding: {capture!r}")
    phase_rows = [(i, fields(line)) for i, line in enumerate(lines) if line.startswith("phase=")]
    phases = [phase for _, phase in phase_rows]
    if len(phases) != len(reference["phases"]):
        raise ValueError(f"expected three fence phases, got {len(phases)}")
    for index, (observed, wanted) in enumerate(zip(phases, reference["phases"], strict=True)):
        if negative_control and index == 1:
            wanted = dict(wanted, release="allow")
        if observed != wanted:
            raise ValueError(f"phase {wanted['phase']}: expected {wanted!r}, observed {observed!r}")
    read_positions = {}
    for label, value in reference["bytes"].items():
        observed = [line for line in lines if line.startswith(f"{label}=")]
        if observed != [f"{label}={value} PASS"]:
            raise ValueError(f"{label}: expected {value}, observed {observed!r}")
        read_positions[label] = lines.index(observed[0])
    if [line for line in lines if line.startswith("old_released=")] != ["old_released=1"]:
        raise ValueError("the old backing was not reported released after both users completed")
    new_done, first_done, all_done = (i for i, _ in phase_rows)
    if not new_done < read_positions["new_before"] < first_done:
        raise ValueError("new readback is out of fence order")
    release = lines.index("old_released=1")
    if any(not all_done < position < release for label, position in read_positions.items()
           if label != "new_before"):
        raise ValueError("final readback or backing release is out of fence order")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--negative-control", action="store_true")
    parser.add_argument("--reverse-completion", action="store_true")
    args = parser.parse_args()
    try:
        verify_log(args.log.read_text(encoding="utf-8-sig"), args.negative_control, args.reverse_completion)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print("Native observations match the independent CPU expectations.")


if __name__ == "__main__":
    main()
