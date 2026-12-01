"""CPU preflight for explicit D3D12 buffer states through logical views."""

import argparse
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path

from gpumemorylab import Simulator, TraceError, _check_range, _identifier

COMMON = "COMMON"
COPY_STATES = frozenset((COMMON, "COPY_SOURCE", "COPY_DEST"))
STATES = COPY_STATES | {"NON_PIXEL_SHADER_RESOURCE"}
QUEUE_STATES = {"copy": COPY_STATES, "direct": STATES, "compute": STATES}


@dataclass(frozen=True)
class Command:
    view: str
    backing: tuple
    mapping: int
    operation: str
    before: str
    after: str
    offset: int
    size: int


class StateSimulator(Simulator):
    """Reuse the trace scheduler. A state plan submits no byte operations."""

    def __init__(self, trace, *, explain=False):
        super().__init__(trace, lambda _size: None, explain=explain)
        try:
            TopologicalSorter(self.edges).prepare()
        except CycleError as exc:
            raise TraceError(f"state trace contains a dependency cycle: {exc.args[1]!r}") from exc
        self.plans = {}
        self.leases = {}

    def event_handlers(self):
        handlers = super().event_handlers()
        return {op: handlers[op] for op in ("alloc", "map", "free", "submit", "step")} | {
            "prepare_states": self.prepare_states, "check_release": self.check_release,
        }

    def prepare_states(self, ticket, commands):
        _identifier(ticket, "ticket")
        if ticket not in self.edges or ticket in self.inflight or ticket in self.completed:
            raise TraceError(f"no future submission for plan {ticket!r}")
        if not isinstance(commands, list) or not commands:
            raise TraceError("state plan requires a nonempty command list")
        plan = tuple(self.capture(item) for item in commands)
        self.plans[ticket] = plan
        self.record("prepare_states", ticket=ticket, commands=len(plan))

    def capture(self, item):
        if not isinstance(item, dict):
            raise TraceError("state command must be an object")
        view = item["view"]
        _identifier(view, "view")
        target, base, capacity, mapping = self.views[view]
        operation = item["op"]
        if operation == "barrier":
            if item.keys() != {"op", "view", "before", "after"}:
                raise TraceError("barrier needs a view and whole-resource before and after states")
            before, after = item["before"], item["after"]
            if before == after:
                raise TraceError("barrier must change state")
            offset, size = 0, target.size
        elif operation == "access":
            if item.keys() - {"op", "view", "state", "offset", "size"}:
                raise TraceError("unexpected access field")
            before = after = item["state"]
            if before == COMMON:
                raise TraceError("access needs an explicit non-COMMON state")
            local, size = item.get("offset", 0), item.get("size", capacity)
            _check_range(local, size, capacity, "logical view access")
            offset = base + local
        else:
            raise TraceError(f"unknown state command {operation!r}")
        if before not in STATES or after not in STATES:
            raise TraceError(f"unsupported state {before!r} or {after!r}")
        return Command(view, target.key, mapping, operation, before, after, offset, size)

    def state_key(self, target, binding):
        return target.key

    def validate_batch(self, ticket, queue, plan):
        states = {}
        targets = set()
        for index, command in enumerate(plan, 1):
            location = f"{ticket!r} command {index} via {command.view!r}"
            binding = self.views.get(command.view)
            if binding is None or binding[0].key != command.backing or binding[3] != command.mapping:
                raise TraceError(f"{ticket!r} command {index}: stale binding for {command.view!r} "
                                 f"(captured {command.backing!r})")
            if command.before not in QUEUE_STATES[queue] or command.after not in QUEUE_STATES[queue]:
                raise TraceError(f"{location}: {queue} queue cannot use "
                                 f"{command.before} or {command.after}")
            target = binding[0]
            key = self.state_key(target, command)
            observed = states.get(key, COMMON)
            if observed != command.before:
                raise TraceError(f"{location} on {target.key!r}: {command.operation} needs "
                                 f"before {command.before}, tracked state is {observed}")
            states[key] = command.after
            targets.add(target)
        for other, retained in self.leases.items():
            shared = targets & retained
            if (shared and not self.depends_on(ticket, other)
                    and not self.depends_on(other, ticket)):
                overlap = sorted(resource.key for resource in shared)
                raise TraceError(f"unordered state batches {ticket!r} and {other!r} share {overlap!r}")
        return targets

    def submit(self, ticket, queue, after=(), signal_only=False, **fields):
        if fields:
            raise TraceError("state-only submission does not accept byte operations")
        if queue not in QUEUE_STATES:
            raise TraceError(f"unsupported queue {queue!r}")
        plan = self.plans.get(ticket)
        if type(signal_only) is not bool or signal_only != (plan is None):
            raise TraceError(f"{ticket!r} requires a prepared state plan or an explicit signal-only submission")
        targets = set() if plan is None else self.validate_batch(ticket, queue, plan)
        # Queue and lease state change only after validation of the whole batch.
        super().submit(ticket, queue, after=after)
        if plan is not None:
            self.leases[ticket] = targets
            del self.plans[ticket]
            self.record("validated_states", ticket=ticket, queue=queue, resources=[
                {"view": item.view, "backing": item.backing, "mapping_event": item.mapping,
                 "op": item.operation, "offset": item.offset, "size": item.size,
                 "before": item.before, "after": item.after}
                for item in plan
            ])

    def step(self, queue, expect=None):
        fifo = self.queues.get(queue)
        front = fifo[0] if fifo else None
        try:
            return super().step(queue, expect)
        finally:
            if front in self.completed:
                self.leases.pop(front, None)

    def retained(self):
        return {ticket: tuple(sorted(resource.key for resource in targets))
                for ticket, targets in self.leases.items()}

    def check_release(self, name, generation):
        _identifier(name, "allocation name")
        if type(generation) is not int or not 1 <= generation <= self.generations.get(name, 0):
            raise TraceError(f"unknown backing generation {name!r}, {generation!r}")
        target = self.allocations.get(name)
        backing = name, generation
        if target is not None and target.key == backing:
            raise TraceError(f"cannot release {backing!r}, it is still live")
        holders = [ticket for ticket, targets in self.retained().items() if backing in targets]
        if holders:
            raise TraceError(f"cannot release {backing!r}, awaiting {holders!r}")
        self.record("release_allowed", backing=backing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="JSON array of state preflight events")
    args = parser.parse_args()
    try:
        trace = json.loads(args.trace.read_text(encoding="utf-8"))
        if not isinstance(trace, list):
            raise TraceError("trace must be a JSON array")
        replay = StateSimulator(trace, explain=True).run()
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"pending": replay.pending(), "retained": replay.retained(),
                      "timeline": replay.timeline}, indent=2))


if __name__ == "__main__":
    main()
