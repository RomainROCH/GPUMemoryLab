from dataclasses import replace
from unittest.mock import patch
import unittest

from gpumemorylab import Deferred, Eager, Simulator, TraceError, compare
from reduce_trace import reduce_trace
from test_gpumemorylab import (DropAfterRemap, DropOtherDirtyBytes, RebindAtRetirement,
                               bind, event, remap_trace, write)


def padded_trace(noise=64):
    trace = remap_trace()
    return tuple(trace[:5] + [event("step", queue="idle", expect="idle")] * noise + trace[5:])


class ReducerTests(unittest.TestCase):
    def test_existing_mutants_reduce_deterministically_and_keep_wait(self):
        trace = padded_trace()
        for simulator, model in [(RebindAtRetirement, Eager), (DropAfterRemap, Eager),
                                 (Simulator, DropOtherDirtyBytes)]:
            def replay(items):
                return simulator(items, model).run()

            with self.subTest(mutant=simulator.__name__, strategy=model.__name__):
                result = reduce_trace(trace, replay=replay, keep=(70,))
                again = reduce_trace(trace, replay=replay, keep=(70,))
                self.assertEqual(result, replace(again, seconds=result.seconds))
                self.assertEqual(len(result.trace), 12)
                self.assertLess(result.checks, len(trace))
                self.assertTrue(result.one_minimal)
                self.assertIn(70, result.source_events)
                self.assertEqual(result.failure.event, 76)
                self.assertEqual(result.failure.mapping, 4)
                self.assertEqual(result.failure.backing, ("old", 1))
                self.assertEqual(result.failure.expected, "000010ee30400000")
                self.assertEqual(result.failure.actual, "000000ee00000000")
                self.assertIn(74, result.source_events)  # Original writer retirement.

    def test_does_not_change_the_allocation_generation_or_last_writer(self):
        trace = remap_trace()
        prefix = [event("alloc", name="old", size=8), event("free", name="old")]
        result = reduce_trace(prefix + trace, replay=lambda items: DropAfterRemap(items, Eager).run())
        self.assertEqual(result.failure.backing, ("old", 2))
        self.assertEqual(result.source_events[:2], (1, 2))

    def test_lost_writer_is_not_treated_as_the_same_stale_read(self):
        class DropAllGpuWrites(Simulator):
            def finish_write(self, pending):
                pass

        result = reduce_trace(remap_trace(),
                              replay=lambda items: DropAllGpuWrites(items, Eager).run())
        self.assertIn(5, result.source_events)
        self.assertIn(10, result.source_events)
        self.assertIn((10, 4, 2), result.failure.observed_sources)

    def test_budget_reports_partial_result_and_keeps_a_replayable_trace(self):
        trace = padded_trace()
        result = reduce_trace(trace, replay=lambda items: DropAfterRemap(items, Eager).run(),
                              max_checks=2)
        self.assertEqual(result.checks, 2)
        self.assertFalse(result.one_minimal)
        with self.assertRaisesRegex(TraceError, "expected"):
            DropAfterRemap(result.trace, Eager).run()

    def test_clean_and_malformed_inputs_are_not_reproductions(self):
        with self.assertRaisesRegex(TraceError, "requires a failing read"):
            reduce_trace(remap_trace())
        with self.assertRaisesRegex(TraceError, "unknown dependency"):
            reduce_trace([event("submit", ticket="a", queue="copy", after=["missing"])])
        with self.assertRaisesRegex(ValueError, "original event"):
            reduce_trace(remap_trace(), keep=(99,))

    def test_fixture_with_recorded_mismatch_can_be_reduced_from_the_cli(self):
        trace = remap_trace()
        trace[11]["expect"] = "000000ee00000000"
        result = reduce_trace(trace, keep=(6,))
        self.assertEqual(result.failure.actual, "000010ee30400000")
        self.assertEqual(result.failure.expected, "000000ee00000000")
        self.assertIn(6, result.source_events)

    def test_preserves_rebound_generations_during_the_captured_write(self):
        prefix = [event("alloc", name="new", size=8), event("free", name="new")]
        result = reduce_trace(prefix + remap_trace(),
                              replay=lambda items: RebindAtRetirement(items, Eager).run())
        self.assertIn((9, "stream", ("new", 2), 0, 8), result.failure.rebindings)
        self.assertEqual(result.source_events[:2], (1, 2))

    def test_earlier_differential_read_is_reported_before_a_later_assertion(self):
        class DropWrites(Deferred):
            def gpu_write(self, offset, data, metrics):
                pass

        trace = [
            event("alloc", name="a", size=8), bind("v", "a"),
            write("write", "copy", "v", "aa"), event("step", queue="copy"),
            event("read", view="v", offset=0, size=1),
            event("read", view="v", offset=0, size=1, expect="aa"),
        ]
        with patch("gpumemorylab.Deferred", DropWrites):
            with self.assertRaisesRegex(TraceError, "event 5:"):
                compare(trace)
            self.assertEqual(reduce_trace(trace).failure.event, 5)


if __name__ == "__main__":
    unittest.main()
