"""Regression cases for resource-scoped state checks before queueing."""

from itertools import product
import unittest

from gpumemorylab import TraceError
from resource_states import StateSimulator
from test_gpumemorylab import bind, event


def setup(overlap=True):
    return [event("alloc", name="pool", size=32),
            bind("left", "pool", offset=0, size=16),
            bind("right", "pool", offset=8 if overlap else 16, size=16)]


def barrier(view, before, after):
    return {"op": "barrier", "view": view, "before": before, "after": after}


def use(view, state):
    return {"op": "access", "view": view, "state": state}


def prep(ticket, *commands):
    return event("prepare_states", ticket=ticket, commands=list(commands))


def submit(ticket, queue="direct", after=()):
    return event("submit", ticket=ticket, queue=queue, after=list(after))


def step(queue, expect):
    return event("step", queue=queue, expect=expect)


def release(generation):
    return event("check_release", name="pool", generation=generation)


class StateByWrapper(StateSimulator):
    def state_key(self, target, binding):
        return binding.view


class StateTests(unittest.TestCase):
    def replay(self, trace, simulator=StateSimulator):
        return simulator(trace, explain=True).run()

    def test_state_follows_one_resource_across_overlapping_and_disjoint_views(self):
        for overlap, first in product((False, True), ("left", "right")):
            second = "right" if first == "left" else "left"
            with self.subTest(overlap=overlap, first=first):
                trace = setup(overlap) + [
                    prep("batch", barrier(first, "COMMON", "COPY_DEST"), use(second, "COPY_DEST"),
                         barrier(second, "COPY_DEST", "NON_PIXEL_SHADER_RESOURCE"),
                         use(first, "NON_PIXEL_SHADER_RESOURCE")),
                    submit("batch"), step("direct", "batch"),
                ]
                self.assertEqual(self.replay(trace).pending(), ())
                with self.assertRaisesRegex(TraceError, "tracked state is COMMON"):
                    self.replay(trace, StateByWrapper)

    def test_stale_wrapper_false_accept_is_caught_before_queueing(self):
        trace = setup(False) + [
            prep("bad", barrier("left", "COMMON", "COPY_DEST"),
                 barrier("right", "COMMON", "COPY_SOURCE"), use("right", "COPY_SOURCE")),
            submit("bad"),
        ]
        replay = StateSimulator(trace, explain=True)
        with self.assertRaisesRegex(TraceError, "command 2.*before COMMON.*tracked state is COPY_DEST"):
            replay.run()
        self.assertEqual(replay.pending(), ())
        self.assertEqual(replay.retained(), {})
        self.assertFalse(any(x["kind"] == "submit" for x in replay.timeline))
        self.assertEqual(self.replay(trace, StateByWrapper).pending(), ("bad",))

    def test_no_decay_within_batch_but_next_ordered_batch_starts_common(self):
        trace = setup() + [
            prep("copy", barrier("left", "COMMON", "COPY_DEST"), use("right", "COPY_DEST")),
            prep("shader", barrier("right", "COMMON", "NON_PIXEL_SHADER_RESOURCE"),
                 use("left", "NON_PIXEL_SHADER_RESOURCE")),
            submit("copy", "copy"), submit("shader", after=["copy"]),
            step("direct", "blocked"), step("copy", "copy"), step("direct", "shader"),
        ]
        self.assertEqual(self.replay(trace).pending(), ())

    def test_ordered_forward_submission_and_unordered_cross_queue_control(self):
        prefix = setup() + [
            prep("write", barrier("left", "COMMON", "COPY_DEST"), use("left", "COPY_DEST")),
            prep("read", barrier("right", "COMMON", "COPY_SOURCE"), use("right", "COPY_SOURCE")),
        ]
        for reversed_order, explicit in product((False, True), repeat=2):
            first = submit("write", "copy")
            second = submit("read", after=["write"] if explicit else [])
            submissions = [second, first] if reversed_order else [first, second]
            with self.subTest(reversed=reversed_order, explicit=explicit):
                if explicit:
                    replay = self.replay(prefix + submissions + [
                        step("direct", "blocked"), step("copy", "write"), step("direct", "read")])
                    self.assertEqual(replay.pending(), ())
                else:
                    replay = StateSimulator(prefix + submissions)
                    with self.assertRaisesRegex(TraceError, "unordered.*pool"):
                        replay.run()
                    self.assertEqual(replay.pending(), (submissions[0]["ticket"],))

    def test_rejects_queue_incompatible_state_and_implicit_promotion(self):
        for plan, queue, reason in [
            ([barrier("left", "COMMON", "NON_PIXEL_SHADER_RESOURCE")], "copy", "copy queue"),
            ([use("left", "COPY_SOURCE")], "direct", "tracked state is COMMON"),
        ]:
            with self.subTest(plan=plan):
                with self.assertRaisesRegex(TraceError, reason):
                    self.replay(setup() + [prep("work", *plan), submit("work", queue)])

    def test_generation_or_mapping_change_after_prepare_is_rejected(self):
        for replace_plan in (False, True):
            trace = setup() + [prep("old-plan", barrier("left", "COMMON", "COPY_DEST"))]
            if replace_plan:
                trace += [event("free", name="pool"), *setup()]
            else:
                trace.append(bind("left", "pool", offset=0, size=16))
            trace.append(submit("old-plan"))
            with self.subTest(recycle=replace_plan):
                with self.assertRaisesRegex(TraceError, "stale binding.*left"):
                    self.replay(trace)

    def test_both_fences_hold_old_resource_and_new_generation_is_independent(self):
        trace = setup() + [
            prep("write", barrier("left", "COMMON", "COPY_DEST")),
            prep("read", barrier("right", "COMMON", "COPY_SOURCE")),
            submit("write", "copy"), submit("read", after=["write"]),
            event("free", name="pool"), *setup(),
            prep("new", barrier("left", "COMMON", "NON_PIXEL_SHADER_RESOURCE")),
            submit("new", "compute"), step("compute", "new"), step("copy", "write"),
        ]
        midway = self.replay(trace)
        self.assertEqual(midway.generations["pool"], 2)
        self.assertEqual(midway.retained(), {"read": (("pool", 1),)})
        with self.assertRaisesRegex(TraceError, "release.*read"):
            self.replay(trace + [release(1)])
        self.assertEqual(self.replay(trace + [step("direct", "read"), release(1)]).retained(), {})
        with self.assertRaisesRegex(TraceError, "still live"):
            self.replay(trace + [release(2)])

    def test_new_plan_uses_second_allocation_generation(self):
        base = setup() + [
            event("free", name="pool"), *setup(),
            prep("new", barrier("left", "COMMON", "COPY_DEST"), use("right", "COPY_DEST")),
            submit("new", "copy"),
        ]
        self.assertEqual(self.replay(base).retained(), {"new": (("pool", 2),)})

    def test_cycles_and_untracked_gpu_payload_are_rejected(self):
        with self.assertRaisesRegex(TraceError, "cycle"):
            self.replay([submit("a", after=["b"]), submit("b", "copy", after=["a"])])
        with self.assertRaisesRegex(TraceError, "state-only"):
            self.replay(setup() + [event("submit", ticket="a", queue="direct", view="left", data="aa")])

    def test_logical_bounds_are_checked_separately_from_resource_state(self):
        access = dict(use("right", "COPY_SOURCE"), offset=3, size=4)
        valid = setup(False) + [
            prep("read", barrier("left", "COMMON", "COPY_SOURCE"), access), submit("read"),
        ]
        replay = self.replay(valid)
        scopes = next(item for item in replay.timeline if item["kind"] == "validated_states")
        transition, bound_access = scopes["resources"]
        self.assertEqual((transition["offset"], transition["size"]), (0, 32))
        self.assertEqual((bound_access["offset"], bound_access["size"]), (19, 4))
        access.update(offset=14, size=4)
        invalid = StateSimulator(setup() + [
            prep("read", barrier("left", "COMMON", "COPY_SOURCE"), access), submit("read"),
        ])
        with self.assertRaisesRegex(TraceError, "logical view access.*outside"):
            invalid.run()
        self.assertEqual(invalid.pending(), ())

    def test_an_explicit_signal_can_release_a_forward_wait(self):
        trace = setup() + [
            prep("batch", barrier("right", "COMMON", "COPY_DEST")),
            submit("batch", after=["release"]), step("direct", "blocked"),
            event("submit", ticket="release", queue="compute", signal_only=True),
            step("compute", "release"), step("direct", "batch"),
        ]
        self.assertEqual(self.replay(trace).pending(), ())
        with self.assertRaisesRegex(TraceError, "prepared state plan"):
            self.replay([submit("unprepared")])

    def test_batch_boundary_on_same_queue_uses_fifo_and_common(self):
        trace = setup() + [
            prep("write", barrier("left", "COMMON", "COPY_DEST")),
            prep("read", barrier("right", "COMMON", "COPY_SOURCE"), use("left", "COPY_SOURCE")),
            submit("write"), submit("read"), step("direct", "write"), step("direct", "read"),
        ]
        self.assertEqual(self.replay(trace).retained(), {})

    def test_distinct_backings_can_hold_different_states_in_one_batch(self):
        class StateForAll(StateSimulator):
            def state_key(self, target, binding):
                return "global"

        trace = setup() + [
            event("alloc", name="other", size=16), bind("other", "other", size=16),
            prep("batch", barrier("left", "COMMON", "COPY_DEST"),
                 barrier("other", "COMMON", "COPY_SOURCE"),
                 use("right", "COPY_DEST"), use("other", "COPY_SOURCE")),
            submit("batch"),
        ]
        self.assertEqual(self.replay(trace).retained(), {"batch": (("other", 1), ("pool", 1))})
        with self.assertRaisesRegex(TraceError, "tracked state is COPY_DEST"):
            self.replay(trace, StateForAll)

    def test_transitive_fence_orders_two_pending_batches(self):
        class ImmediateDependenciesOnly(StateSimulator):
            def depends_on(self, ticket, other):
                return other in self.edges[ticket]

        trace = setup() + [
            prep("write", barrier("left", "COMMON", "COPY_DEST")),
            prep("read", barrier("right", "COMMON", "COPY_SOURCE")),
            submit("read", after=["bridge"]),
            event("submit", ticket="bridge", queue="compute", signal_only=True, after=["write"]),
            step("direct", "blocked"),
            submit("write", "copy"),
            step("copy", "write"), step("compute", "bridge"), step("direct", "read"),
        ]
        self.assertEqual(self.replay(trace).pending(), ())
        with self.assertRaisesRegex(TraceError, "unordered.*pool"):
            self.replay(trace, ImmediateDependenciesOnly)

    def test_large_backing_uses_only_metadata_in_state_preflight(self):
        size = 1 << 32
        replay = StateSimulator([
            event("alloc", name="pool", size=size), bind("tail", "pool", offset=size - 8, size=8),
            prep("probe", barrier("tail", "COMMON", "COPY_SOURCE"), use("tail", "COPY_SOURCE")),
            submit("probe"),
        ]).run()
        self.assertIsNone(replay.allocations["pool"].memory)
        self.assertEqual(replay.retained(), {"probe": (("pool", 1),)})
