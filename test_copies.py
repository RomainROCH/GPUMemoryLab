"""Regression controls for deferred buffer copies and exact alias publication."""

from dataclasses import replace
from itertools import permutations
import unittest

from gpumemorylab import Deferred, Eager, ObservationMismatch, Simulator, TraceError, compare
from reduce_trace import reduce_trace
from test_gpumemorylab import bind, event, write


def alloc(name, size=10):
    return event("alloc", name=name, size=size)


def step(queue, expect):
    return event("step", queue=queue, expect=expect)


def store(view, data, offset=0):
    return event("cpu_write", view=view, offset=offset, data=data)


def read(view, expect, offset=0):
    return event("read", view=view, offset=offset, size=len(expect) // 2, expect=expect)


def publication(ticket, view, expect):
    return event("publish_copy", ticket=ticket, view=view, expect=expect)


def alias(view, expect):
    return event("read_alias", view=view, expect=expect)


def copy(ticket="copy", source="from", dest="to", size=8, source_offset=0, offset=0, after=()):
    return event("submit", ticket=ticket, queue="transfer", view=dest, offset=offset,
                 source=source, source_offset=source_offset, size=size, after=list(after))


def initial():
    return [
        alloc("src"), alloc("dst"), bind("from", "src", offset=1, size=8),
        bind("to", "dst", offset=1, size=8), store("from", "1011121314151617"),
        bind("all", "dst", size=10),
    ]


def source_reuse_trace():
    return initial() + [
        copy(), publication("copy", "to", "pending"), event("free", name="src"), alloc("src"),
        bind("from", "src", offset=1, size=8), store("from", "3031323334353637"), step("transfer", "copy"),
        read("to", "1011121314151617"), publication("copy", "to", "published"),
        alias("to", ["src", 1, 1, 8]), read("from", "3031323334353637"),
    ]


def partial_trace():
    return initial() + [
        bind("sub", "dst", offset=3, size=4),
        copy(size=4, source_offset=1, offset=2), step("transfer", "copy"),
        read("all", "00000011121314000000"),
        publication("copy", "sub", "partial"), alias("sub", "absent"),
    ]


def overwrite_trace():
    return initial() + [
        copy(), step("transfer", "copy"), store("all", "ee"), publication("copy", "to", "published"),
        alias("to", ["src", 1, 1, 8]), store("to", "55", offset=3), alias("to", "absent"),
        publication("copy", "to", "stale"), read("to", "1011125514151617"),
    ]


class RebindSource(Simulator):
    def copy_bytes(self, job):
        source = job.source
        target, offset = self.resolve(source.view, source.view_offset, source.size)
        return target.memory.device_read(offset, source.size)


class RebindDestination(Simulator):
    def finish_write(self, job):
        target, offset = self.resolve(job.view, job.view_offset, job.size)
        return super().finish_write(replace(job, target=target, offset=offset))


class PromotePartial(Simulator):
    def finish_write(self, job):
        return super().finish_write(replace(job, whole=True))


class ForgetOverwrite(Simulator):
    def invalidate_copies(self, target, offset, size):
        pass


class CopyTests(unittest.TestCase):
    def test_partial_bytes_and_exact_publication_guard(self):
        eager, deferred = compare(partial_trace())
        for replay in (eager, deferred):
            self.assertEqual(replay.metrics.device_copy_bytes, 4)
            self.assertEqual(replay.metrics.device_copies, 1)

    def test_source_generation_is_preserved_in_byte_and_alias_oracles(self):
        _, replay = compare(source_reuse_trace(), explain=True)
        retired = next(item for item in replay.timeline if item["kind"] == "retire")
        self.assertEqual(retired["copy_from"]["backing"], ("src", 1))
        self.assertEqual(retired["copy_from"]["writers"], [{"event": 5, "offset": 1, "size": 8}])

    def test_recycled_destination_is_not_overwritten_or_published(self):
        trace = initial() + [
            copy(), event("free", name="dst"), alloc("dst"),
            bind("to", "dst", offset=1, size=8), store("to", "4041424344454647"),
            step("transfer", "copy"), read("to", "4041424344454647"),
            publication("copy", "to", "stale"), alias("to", "absent"),
        ]
        eager, _ = compare(trace)
        self.assertEqual(eager.retired_targets, [("dst", 1)])
        with self.assertRaisesRegex(ObservationMismatch, "expected '4041424344454647'"):
            RebindDestination(trace, Eager).run()

    def test_disjoint_write_keeps_proof_and_overlap_invalidates_it(self):
        compare(overwrite_trace())

    def test_ordered_gpu_writes_invalidate_even_before_first_publication(self):
        trace = initial() + [
            copy(), write("later", "draw", "to", "44", 2, after=["copy"]),
            step("draw", "blocked"), step("transfer", "copy"), step("draw", "later"),
            publication("copy", "to", "stale"), alias("to", "absent"),
            read("to", "1011441314151617"),
        ]
        compare(trace)

    def test_dependency_graph_checks_copy_reads_and_destination_writes(self):
        with self.assertRaisesRegex(TraceError, "CPU access overlaps pending GPU read"):
            compare(initial() + [copy(), store("from", "ee")])
        with self.assertRaisesRegex(TraceError, "unordered.*read"):
            compare(initial() + [copy(), write("later", "draw", "from", "ee")])
        with self.assertRaisesRegex(TraceError, "unordered GPU writes"):
            compare(initial() + [copy(), write("later", "draw", "to", "ee")])
        with self.assertRaisesRegex(TraceError, "copy ranges overlap"):
            compare(initial() + [copy(dest="from")])
        with self.assertRaisesRegex(TraceError, "outside"):
            compare(initial() + [copy(source_offset=2)])

    def test_copy_after_forward_writer_and_remap_permutations(self):
        variants = 0
        for actions in permutations(("probe", "remap", "writer", "signal")):
            if actions.index("writer") > actions.index("signal"):
                continue
            trace = initial() + [bind("keeper", "src", offset=1, size=8), alloc("replacement"),
                                 copy(after=["producer"])]
            for action in actions:
                if action == "probe":
                    trace.append(step("transfer", "blocked" if "signal" not in actions[:actions.index(action)] else "copy"))
                elif action == "remap":
                    trace.append(bind("from", "replacement", offset=1, size=8))
                elif action == "writer":
                    trace.append(write("producer", "compute", "keeper", "bbaa", offset=3))
                else:
                    trace.append(step("compute", "producer"))
            if actions.index("probe") < actions.index("signal"):
                trace.append(step("transfer", "copy"))
            compare(trace + [read("to", "101112bbaa151617"), read("from", "0000000000000000"),
                             publication("copy", "to", "published"), alias("to", ["src", 1, 1, 8])])
            variants += 1
        self.assertEqual(variants, 12)

    def test_negative_controls_and_source_aware_reduction(self):
        for simulator, trace, kind in [
            (RebindSource, source_reuse_trace(), "read"),
            (PromotePartial, partial_trace(), "publish"),
            (ForgetOverwrite, overwrite_trace(), "alias"),
        ]:
            with self.subTest(simulator=simulator):
                with self.assertRaises(ObservationMismatch) as fail:
                    simulator(trace, Deferred).run()
                self.assertEqual(fail.exception.kind, kind)
        trace = source_reuse_trace()
        trace[6:6] = [step("idle", "idle")] * 40
        result = reduce_trace(trace, replay=lambda items: RebindSource(items, Eager).run())
        self.assertLess(len(result.trace), 17)
        self.assertTrue(result.one_minimal)
        self.assertTrue(result.failure.copy_sources)
        self.assertIn(3, result.source_events)  # Original source view.
        self.assertIn(5, result.source_events)  # Original source payload.
        self.assertIn(51, result.source_events)  # Rebind of the source name.

    def test_reducer_keeps_a_chained_copy_source(self):
        trace = source_reuse_trace()[:13] + [
            alloc("out"), bind("out", "out"), copy("relay", source="to", dest="out"),
            step("transfer", "relay"), read("out", "1011121314151617"),
        ]
        compare(trace)
        result = reduce_trace(trace, replay=lambda items: RebindSource(items, Eager).run())
        self.assertEqual(result.failure.copy_sources, ((17, 13, 1, 8), (13, 5, 1, 8)))
        self.assertIn(5, result.source_events)
        self.assertIn(11, result.source_events)
    def test_published_receipt_is_withheld_while_a_newer_writer_is_pending(self):
        trace = initial() + [
            copy(), step("transfer", "copy"), publication("copy", "to", "published"),
            write("newer", "draw", "to", "ca", offset=4),
            publication("copy", "to", "pending"), alias("to", "pending"),
            step("draw", "newer"), alias("to", "absent"), publication("copy", "to", "stale"),
        ]
        compare(trace)

    def test_reducer_walks_long_copy_lineages_without_recursion(self):
        class DropCopies(Simulator):
            def copy_bytes(self, job):
                return bytes(job.size)

        trace = initial()
        source, dest = "from", "to"
        for index in range(1100):
            ticket = f"copy-{index}"
            trace.extend([copy(ticket, source=source, dest=dest), step("transfer", ticket)])
            source, dest = dest, source
        trace.append(read(source, "1011121314151617"))
        result = reduce_trace(trace, replay=lambda items: DropCopies(items, Eager).run(), max_checks=1)
        self.assertEqual(len(result.failure.copy_sources), 1100)

    def test_old_copy_cannot_replace_newer_gpu_copy_when_both_names_recycle(self):
        fresh = copy("fresh")
        fresh["queue"] = "fast"
        trace = initial() + [
            copy("old", after=["release"]), step("transfer", "blocked"),
            event("free", name="src"), event("free", name="dst"), alloc("src"), alloc("dst"),
            bind("from", "src", offset=1, size=8), bind("to", "dst", offset=1, size=8),
            store("from", "a0a1a2a3a4a5a6a7"), fresh, step("fast", "fresh"),
            publication("fresh", "to", "published"), alias("to", ["src", 2, 1, 8]),
            event("submit", ticket="release", queue="signal"), step("signal", "release"),
            step("transfer", "old"), read("to", "a0a1a2a3a4a5a6a7"),
            publication("old", "to", "stale"), alias("to", ["src", 2, 1, 8]),
        ]
        _, replay = compare(trace)
        self.assertEqual(replay.retired_targets, [("dst", 2), ("dst", 1)])
        with self.assertRaisesRegex(ObservationMismatch, "expected 'a0a1a2a3a4a5a6a7'"):
            RebindDestination(trace, Deferred).run()
