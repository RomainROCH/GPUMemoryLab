import json
from pathlib import Path
import random
import unittest

from gpumemorylab import Deferred, Eager, Simulator, TraceError, compare


def event(op, **fields):
    return {"op": op, **fields}


def bind(view, name, offset=0, size=8):
    return event("map", view=view, name=name, offset=offset, size=size)


def write(ticket, queue, view, data, offset=0, after=()):
    return event("submit", ticket=ticket, queue=queue, after=list(after),
                 view=view, offset=offset, data=data)


def remap_trace():
    return json.loads((Path(__file__).parent / "examples" / "remap.json").read_text(encoding="utf-8"))


class Tests(unittest.TestCase):
    def test_future_signal_remap_and_partial_cpu_write(self):
        eager, deferred = compare(remap_trace())
        self.assertEqual(eager.metrics.transferred, 4)
        self.assertEqual(deferred.metrics.transferred, 3)
        self.assertEqual(deferred.metrics.transfers, 2)
        self.assertEqual(deferred.metrics.blocked_steps, 1)

    def test_name_reuse_keeps_pending_generation_alive(self):
        class ObserveFreedBacking(Simulator):
            def free(self, name):
                self.freed = self.allocations[name]
                super().free(name)

        trace = [
            event("alloc", name="p", size=8), bind("stream", "p"),
            write("old-write", "copy", "stream", "aabb"),
            event("free", name="p"), event("alloc", name="p", size=8), bind("stream", "p"),
            event("step", queue="copy", expect="old-write"),
            event("read", view="stream", offset=0, size=2, expect="0000"),
        ]
        eager, deferred = compare(trace)
        self.assertEqual(eager.retired_targets, [("p", 1)])
        self.assertEqual(deferred.metrics.transferred, 0)
        self.assertEqual(deferred.image()["p"][0], 2)
        for model in (Eager, Deferred):
            replay = ObserveFreedBacking(trace, model).run()
            self.assertEqual(replay.freed.memory.snapshot(), bytes.fromhex("aabb000000000000"))

    def test_disjoint_aliases_and_ordered_gpu_writers(self):
        trace = [
            event("alloc", name="p", size=16), bind("whole", "p", size=16),
            bind("upper", "p", 8), write("second", "graphics", "upper", "eeee", after=["first"]),
            event("cpu_write", view="whole", offset=1, data="aa"),
            write("first", "copy", "whole", "11223344", 8),
            event("step", queue="graphics", expect="blocked"),
            event("step", queue="copy", expect="first"),
            event("step", queue="graphics", expect="second"),
            event("read", view="upper", offset=0, size=4, expect="eeee3344"),
            event("read", view="upper", offset=0, size=4, expect="eeee3344"),
            event("read", view="whole", offset=0, size=2, expect="00aa"),
        ]
        eager, deferred = compare(trace)
        self.assertEqual(eager.metrics.transferred, 6)
        self.assertEqual(deferred.metrics.transferred, 4)
        self.assertEqual(deferred.metrics.transfers, 1)

    def test_fifo_and_pending_cycle_are_observable(self):
        trace = [
            event("submit", ticket="front", queue="copy", after=["back"]),
            event("submit", ticket="back", queue="copy"),
            event("step", queue="copy", expect="blocked"),
        ]
        _, deferred = compare(trace)
        self.assertEqual(deferred.pending(), ("front", "back"))

    def test_rejects_unordered_gpu_conflict_and_unsynchronized_cpu_read(self):
        prefix = [event("alloc", name="p", size=8), bind("v", "p"),
                  write("first", "copy", "v", "aabb")]
        with self.assertRaisesRegex(TraceError, "unordered GPU"):
            compare(prefix + [write("second", "compute", "v", "cc", 1)])
        with self.assertRaisesRegex(TraceError, "CPU access overlaps"):
            compare(prefix + [event("read", view="v", offset=1, size=1)])

    def test_rejects_out_of_bounds_alias(self):
        with self.assertRaisesRegex(TraceError, "outside"):
            compare([event("alloc", name="p", size=8), bind("v", "p", 7)])

    def test_seeded_partial_writes_across_aliases(self):
        for seed in range(20):
            rng = random.Random(seed)
            trace = [event("alloc", name="p", size=33), bind("a", "p", size=33),
                     bind("b", "p", offset=7, size=20)]
            for tick in range(64):
                offset = rng.randrange(24)
                payload = rng.randbytes(rng.randrange(1, 10)).hex()
                trace += [write(f"job{tick}", "copy", "a", payload, offset),
                          event("step", queue="copy", expect=f"job{tick}")]
                if tick % 3 == 0:
                    trace.append(event("cpu_write", view="b", offset=rng.randrange(20), data="ff"))
                if tick % 4 == 0:
                    trace.append(event("read", view="b", offset=rng.randrange(17), size=4))
            compare(trace)

    def test_trace_detects_stale_target_and_lost_dirty_span(self):
        class RebindAtRetirement(Simulator):
            def finish_write(self, pending):
                target, offset = self.resolve(pending.view, pending.view_offset, len(pending.data))
                target.memory.gpu_write(offset, pending.data, self.metrics)

        class DropAfterRemap(Simulator):
            def finish_write(self, pending):
                if self.views[pending.view][0] is pending.target:
                    super().finish_write(pending)

        class DropOtherDirtyBytes(Deferred):
            def cpu_write(self, start, data):
                super().cpu_write(start, data)
                self.dirty = 0

        for simulator, model in [(RebindAtRetirement, Eager), (DropAfterRemap, Eager),
                                 (Simulator, DropOtherDirtyBytes)]:
            with self.subTest(mutant=(simulator, model)), self.assertRaisesRegex(TraceError, "expected"):
                simulator(remap_trace(), model).run()

    def test_explanation_tracks_the_mapping_and_exact_writer_ranges(self):
        _, deferred = compare(remap_trace(), explain=True)
        submits = [entry for entry in deferred.timeline if entry["kind"] == "submit"]
        reads = [entry for entry in deferred.timeline if entry["kind"] == "read"]
        self.assertEqual(submits[0]["mapping_event"], 3)
        self.assertEqual(reads[0]["mapping_event"], 4)
        self.assertEqual(reads[1]["mapping_event"], 7)
        self.assertEqual(reads[0]["sources"], [
            {"event": 1, "offset": 0, "size": 2},
            {"event": 10, "offset": 2, "size": 1},
            {"event": 11, "offset": 3, "size": 1},
            {"event": 10, "offset": 4, "size": 2},
            {"event": 1, "offset": 6, "size": 2},
        ])
        self.assertEqual(reads[1]["sources"], [{"event": 2, "offset": 0, "size": 8}])

    def test_required_writer_can_complete_while_unrelated_work_is_pending(self):
        trace = [
            event("alloc", name="p", size=8), bind("v", "p"),
            write("future-writer", "copy", "v", "aabb"),
            write("unrelated", "graphics", "v", "ccdd", offset=4),
            event("step", queue="copy", expect="future-writer"),
            event("read", view="v", offset=0, size=2, expect="aabb"),
        ]
        _, deferred = compare(trace)
        self.assertEqual(deferred.pending(), ("unrelated",))
        with self.assertRaisesRegex(TraceError, "event 5.*future-writer"):
            compare(trace[:4] + trace[5:])

    def test_two_ready_submissions_retire_in_fifo_order(self):
        trace = [
            event("alloc", name="p", size=8), bind("v", "p"),
            write("first", "copy", "v", "aa"), write("second", "copy", "v", "bb"),
            event("step", queue="copy", expect="first"),
            event("step", queue="copy", expect="second"),
            event("read", view="v", offset=0, size=1, expect="bb"),
        ]
        compare(trace)

    def test_nonstring_identifiers_cannot_alias_in_the_parser(self):
        prefix = [event("alloc", name="p", size=8), bind("v", "p")]
        for operation, label in [
            (event("alloc", name=False, size=8), "allocation name"),
            (bind(False, "p"), "view"),
            (bind(0, "p"), "view"),
            (event("read", view=0, offset=0, size=1), "view"),
            (event("submit", ticket="work", queue=0), "queue"),
            (event("step", queue=False), "queue"),
        ]:
            with self.subTest(operation=operation), self.assertRaisesRegex(TraceError, label):
                compare(prefix + [operation])


if __name__ == "__main__":
    unittest.main()
