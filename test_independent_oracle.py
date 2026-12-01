"""Sensitivity checks for the campaign using deliberately broken subjects."""

from dataclasses import replace
import unittest

from gpumemorylab import Simulator
from oracle_campaign import (
    COMMON, DST, SRC, command_words, copy_cases, documented_minima, handoff_cases,
    reference, subject,
)
from resource_states import StateSimulator


class SnapshotAtSubmit(Simulator):
    def __init__(self, trace, model):
        super().__init__(trace, model)
        self.snapshots = {}

    def submit(self, ticket, queue, **fields):
        super().submit(ticket, queue, **fields)
        job = self.inflight[ticket]
        source = job.source
        if source is not None:
            self.snapshots[ticket] = source.target.memory.device_read(source.offset, source.size)

    def copy_bytes(self, job):
        return self.snapshots[job.ticket]


class DecayBetweenCommands(StateSimulator):
    def validate_batch(self, ticket, queue, plan):
        validate = super().validate_batch
        return set().union(*(validate(ticket, queue, (command,)) for command in plan))


class ReleaseAfterFirstFence(StateSimulator):
    def step(self, queue, expect=None):
        fifo = self.queues.get(queue)
        front = fifo[0] if fifo else None
        targets = self.leases.get(front, set())
        super().step(queue, expect)
        if front in self.completed:
            for other in self.leases.values():
                other.difference_update(targets)


class OracleSensitivityTests(unittest.TestCase):
    def test_detects_early_source_snapshot_in_a_generated_case(self):
        for trace in copy_cases():
            jobs = {event["ticket"]: event for event in trace if event["op"] == "submit"}
            copy = jobs["copy"]
            change = jobs.get("change", {})
            if (copy.get("after") == ["gate", "change"] and change.get("view") == "src"
                    and change["offset"] == copy["source_offset"]
                    and not any(event["op"] == "free" for event in trace)
                    and not any(event.get("name", "").endswith("-other") for event in trace)):
                break
        else:
            self.fail("source snapshot control missing from the corpus")
        expected = reference(trace, "copies")
        self.assertNotIn("rejected", expected)
        self.assertEqual(subject(trace, "copies"), expected)
        self.assertNotEqual(subject(trace, "copies", simulator=SnapshotAtSubmit), expected)

    def test_detects_false_decay_within_one_execution_batch(self):
        trace = next(case for case in command_words() if len(case[3]["commands"]) == 2
                     and [(row.get("before"), row.get("after")) for row in case[3]["commands"]]
                     == [(COMMON, DST), (COMMON, SRC)])
        expected = reference(trace, "command_words")
        self.assertEqual((expected["rejected"], expected["reason"]), (5, "state"))
        self.assertEqual(subject(trace, "command_words"), expected)
        self.assertNotIn("rejected", subject(trace, "command_words", simulator=DecayBetweenCommands))

    def test_detects_reclaim_before_the_second_fence(self):
        for trace in handoff_cases():
            submissions = [item for item in trace if item["op"] == "submit"]
            if ([item["ticket"] for item in submissions] == ["write", "bridge", "read"]
                    and submissions[-1]["after"] == ["write"] and submissions[-1]["queue"] == "direct"
                    and any(item["op"] == "free" for item in trace[8:])
                    and any(item["op"] == "check_release" for item in trace[:-1])):
                break
        else:
            self.fail("early retirement control missing from the corpus")
        expected = reference(trace, "handoffs")
        self.assertEqual(trace[expected["rejected"] - 1]["op"], "check_release")
        self.assertEqual(subject(trace, "handoffs"), expected)
        self.assertNotIn("rejected", subject(trace, "handoffs", simulator=ReleaseAfterFirstFence))

    def test_minimal_copy_destination_promotion_needs_four_events(self):
        witness = documented_minima({})["destination_promotion"]
        self.assertEqual([item["op"] for item in witness["trace"]],
                         ["alloc", "map", "prepare_states", "submit"])
        self.assertEqual((witness["profile"]["rejected"], witness["profile"]["reason"]), (4, "state"))
        self.assertNotIn("rejected", witness["oracle"])

    def test_detects_early_direct_consumer_with_a_pending_producer(self):
        class IgnoreDirectWait(StateSimulator):
            def step(self, queue, expect=None):
                fifo = self.queues.get(queue)
                missing = set(self.edges[fifo[0]]) - self.completed if queue == "direct" and fifo else set()
                self.completed.update(missing)
                try:
                    super().step(queue, expect)
                finally:
                    self.completed.difference_update(missing)

        for trace in handoff_cases():
            jobs = [row for row in trace if row["op"] == "submit"]
            steps = [row["queue"] for row in trace if row["op"] == "step"]
            if ([row["ticket"] for row in jobs] == ["read", "bridge", "write"]
                    and jobs[0]["after"] == ["bridge"] and jobs[0]["queue"] == "direct"
                    and steps[0] == "direct"
                    and not any(row["op"] in {"free", "check_release"} for row in trace)
                    and sum(row["op"] == "map" for row in trace) == 2):
                break
        else:
            self.fail("early DIRECT control missing")
        expected = reference(trace, "handoffs")
        self.assertEqual(expected["observations"][0][-1], "blocked")
        self.assertEqual(subject(trace, "handoffs"), expected)
        self.assertNotEqual(subject(trace, "handoffs", simulator=IgnoreDirectWait), expected)

    def test_detects_discarded_mapping_event_even_when_range_is_identical(self):
        class IgnoreMappingEvent(StateSimulator):
            def validate_batch(self, ticket, queue, plan):
                rebound = tuple(replace(command, mapping=self.views[command.view][3]) for command in plan)
                return super().validate_batch(ticket, queue, rebound)

        for trace in handoff_cases():
            maps = [row for row in trace if row["op"] == "map"]
            jobs = [row for row in trace if row["op"] == "submit"]
            if (len(maps) == 3 and maps[-1] == maps[-2] and jobs[-1]["ticket"] == "read"
                    and jobs[-1]["after"] == ["write"] and jobs[-1]["queue"] == "direct"
                    and not any(row["op"] in {"free", "check_release"} for row in trace)):
                break
        else:
            self.fail("identical rebind control missing")
        expected = reference(trace, "handoffs")
        self.assertEqual(expected["reason"], "stale plan")
        self.assertEqual(subject(trace, "handoffs"), expected)
        self.assertNotIn("rejected", subject(trace, "handoffs", simulator=IgnoreMappingEvent))
