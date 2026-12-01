"""Finite schedule and interaction checks for overlapping synthetic placements."""

from dataclasses import replace
from itertools import permutations, product
import unittest

from gpumemorylab import Eager, ObservationMismatch, Simulator, compare
from test_gpumemorylab import RebindAtRetirement, bind, event, write


class ShiftAtRetirement(Simulator):
    def finish_write(self, pending):
        super().finish_write(replace(pending, offset=pending.offset + 1))


def cases():
    for remap, partial in product((False, True), repeat=2):
        actions = ["attempt", "submit", "signal", "disjoint"]
        if remap:
            actions.append("remap")
        for order in permutations(actions):
            if order.index("submit") < order.index("signal"):
                yield remap, partial, order


def overlap_trace(remap, partial, order):
    left_bytes = "1011121314151617"
    gpu_bytes = "a0a1a2a3a4a5a6a7"
    prefix = [
        event("alloc", name="arena", size=40), event("alloc", name="replacement", size=40),
        bind("left", "arena", 20, 8), bind("right", "arena", 24, 8),
        bind("readback", "arena", 20, 12),
        event("cpu_write", view="left", offset=0, data=left_bytes),
        event("read", view="right", offset=0, size=8, expect="1415161700000000"),
        write("write", "compute", "right", gpu_bytes, after=("ready",)),
    ]
    blocks = order.index("attempt") < order.index("signal")
    events = {
        "attempt": event("step", queue="compute", expect="blocked" if blocks else "write"),
        "submit": event("submit", ticket="ready", queue="copy"),
        "signal": event("step", queue="copy", expect="ready"),
        "disjoint": event("read", view="left", offset=0, size=4, expect="10111213"),
        "remap": bind("right", "replacement", 24, 8),
    }
    prefix.extend(events[action] for action in order)
    if blocks:
        prefix.append(event("step", queue="compute", expect="write"))
    if partial:
        prefix.append(event("cpu_write", view="left", offset=5, data="ee"))
        gpu_bytes = "a0eea2a3a4a5a6a7"
    prefix.extend([
        event("read", view="readback", offset=0, size=12, expect="10111213" + gpu_bytes),
        event("read", view="right", offset=0, size=8,
              expect="0000000000000000" if remap else gpu_bytes),
    ])
    return prefix


class OverlapTests(unittest.TestCase):
    def test_orders_and_combined_policies_match_expected_bytes(self):
        schedules = list(cases())
        self.assertEqual(len(schedules), 144)
        for remap, partial, order in schedules:
            with self.subTest(remap=remap, partial=partial, order=order):
                _, replay = compare(overlap_trace(remap, partial, order), explain=True)
                reads = [item for item in replay.timeline if item["kind"] == "read"]
                final = reads[-2]
                writers = {item["event"]: item for item in replay.timeline}
                source_kinds = [writers[span["event"]]["kind"] for span in final["sources"]]
                self.assertEqual(source_kinds,
                                 ["cpu_write", "retire", "cpu_write", "retire"] if partial
                                 else ["cpu_write", "retire"])
                self.assertEqual(replay.metrics.blocked_steps,
                                 int(order.index("attempt") < order.index("signal")))
                self.assertEqual(replay.pending(), ())

    def test_wrong_offset_and_stale_binding_controls(self):
        wrong_offset = stale_binding = 0
        for remap, partial, order in cases():
            trace = overlap_trace(remap, partial, order)
            with self.assertRaises(ObservationMismatch):
                ShiftAtRetirement(trace, Eager).run()
            wrong_offset += 1
            retires_after_remap = remap and (
                order.index("remap") < order.index("attempt")
                or order.index("attempt") < order.index("signal")
            )
            if retires_after_remap:
                with self.assertRaises(ObservationMismatch):
                    RebindAtRetirement(trace, Eager).run()
                stale_binding += 1
            else:
                RebindAtRetirement(trace, Eager).run()
        self.assertEqual(wrong_offset, 144)
        self.assertEqual(stale_binding, 110)


if __name__ == "__main__":
    unittest.main()
