"""CPU-only model for synthetic aliasing, GPU writes and queue dependencies."""

import argparse
from collections import deque
from dataclasses import asdict, dataclass
import json
from pathlib import Path


class TraceError(ValueError):
    """A trace violates the modeled contract or its expected result."""


class ObservationMismatch(TraceError):
    def __init__(self, event_number, kind, subject, expected, actual, detail):
        super().__init__(f"event {event_number}: {detail}")
        self.event_number = event_number
        self.kind = kind
        self.subject = subject
        self.expected = expected
        self.actual = actual


@dataclass
class Metrics:
    transferred: int = 0
    transfers: int = 0
    blocked_steps: int = 0
    device_copy_bytes: int = 0
    device_copies: int = 0

    def copy_to_cpu(self, size):
        self.transferred += size
        self.transfers += 1


class Eager:
    """Reference store: retire each GPU write straight into CPU-visible bytes."""

    def __init__(self, size):
        self.data = bytearray(size)

    def gpu_write(self, offset, data, metrics):
        self.data[offset:offset + len(data)] = data
        metrics.copy_to_cpu(len(data))

    def cpu_write(self, offset, data):
        self.data[offset:offset + len(data)] = data

    def read(self, offset, size, metrics):
        return bytes(self.data[offset:offset + size])

    def device_read(self, offset, size):
        return bytes(self.data[offset:offset + size])

    def snapshot(self):
        return bytes(self.data)


class Deferred:
    """Keep two stores and copy only contiguous dirty ranges requested by CPU reads."""

    def __init__(self, size):
        self.gpu = bytearray(size)
        self.cpu = bytearray(size)
        self.dirty = 0

    @staticmethod
    def mask(offset, size):
        return ((1 << size) - 1) << offset

    def gpu_write(self, offset, data, metrics):
        self.gpu[offset:offset + len(data)] = data
        self.dirty |= self.mask(offset, len(data))

    def cpu_write(self, offset, data):
        end = offset + len(data)
        self.gpu[offset:end] = data
        self.cpu[offset:end] = data
        self.dirty &= ~self.mask(offset, len(data))

    def read(self, offset, size, metrics):
        remaining = (self.dirty >> offset) & self.mask(0, size)
        while remaining:
            first_bit = remaining & -remaining
            first = first_bit.bit_length() - 1
            run = remaining >> first
            length = (run ^ (run + 1)).bit_length() - 1
            start = offset + first
            end = start + length
            self.cpu[start:end] = self.gpu[start:end]
            metrics.copy_to_cpu(length)
            remaining &= ~self.mask(first, length)
        self.dirty &= ~self.mask(offset, size)
        return bytes(self.cpu[offset:offset + size])

    def device_read(self, offset, size):
        return bytes(self.gpu[offset:offset + size])

    def snapshot(self):
        return bytes(self.gpu)


@dataclass(eq=False)
class Allocation:
    name: str
    generation: int
    size: int
    memory: Eager | Deferred | None

    @property
    def key(self):
        return self.name, self.generation


@dataclass(frozen=True)
class CopySource:
    target: Allocation
    offset: int
    size: int
    view: str
    view_offset: int
    mapping_event: int

    def describe(self):
        return {"backing": self.target.key, "offset": self.offset, "size": self.size,
                "view": self.view, "mapping_event": self.mapping_event}


@dataclass
class CopyReceipt:
    destination: tuple | None
    origin: tuple
    whole: bool
    published: bool = False


@dataclass
class Submission:
    ticket: str
    target: Allocation | None
    offset: int
    data: bytes
    view: str | None
    view_offset: int
    source: CopySource | None = None
    whole: bool = False

    @property
    def size(self):
        return self.source.size if self.source else len(self.data)


def _overlap(first, length, second, other_length):
    return first < second + other_length and second < first + length


def _identifier(value, label):
    if not isinstance(value, str) or not value:
        raise TraceError(f"{label} must be a nonempty string")


def _dependencies(trace):
    edges = {}
    last_on_queue = {}
    for item in trace:
        if item["op"] != "submit":
            continue
        ticket, queue = item["ticket"], item["queue"]
        after = item.get("after", [])
        _identifier(ticket, "ticket")
        _identifier(queue, "queue")
        if ticket in {"blocked", "idle"}:
            raise TraceError("invalid ticket")
        if ticket in edges:
            raise TraceError(f"duplicate ticket {ticket!r}")
        if not isinstance(after, (tuple, list)) or any(not isinstance(dep, str) for dep in after):
            raise TraceError(f"invalid dependency list for {ticket!r}")
        edges[ticket] = tuple(after)
        if queue in last_on_queue:
            edges[ticket] += (last_on_queue[queue],)
        last_on_queue[queue] = ticket
    for ticket, dependencies in edges.items():
        for dependency in dependencies:
            if dependency not in edges:
                raise TraceError(f"ticket {ticket!r} refers to unknown dependency {dependency!r}")
    return edges


def _check_range(offset, size, capacity, label):
    if type(offset) is not int or type(size) is not int or offset < 0 or size <= 0:
        raise TraceError(f"invalid {label} range")
    if offset + size > capacity:
        raise TraceError(f"{label} range outside backing bounds")


def _payload(data):
    if not isinstance(data, str):
        raise TraceError("payload must be hexadecimal text")
    return bytes.fromhex(data)


class Simulator:
    def __init__(self, trace, model, *, explain=False):
        self.trace = tuple(trace)
        self.model = model
        self.explain = explain
        self.metrics = Metrics()
        self.allocations = {}
        self.generations = {}
        self.views = {}
        self.queues = {}
        self.inflight = {}
        self.completed = set()
        self.copy_receipts = {}
        self.observations = []
        self.retired_targets = []
        self.timeline = []
        self.event_number = 0
        try:
            self.edges = _dependencies(self.trace)
        except (KeyError, TypeError) as exc:
            raise TraceError(f"malformed dependency graph: {exc}") from exc

    def record(self, kind, **details):
        if self.explain:
            self.timeline.append({"event": self.event_number, "kind": kind, **details})

    def event_handlers(self):
        return {
            "alloc": self.alloc, "map": self.map, "free": self.free, "submit": self.submit,
            "step": self.step, "cpu_write": self.cpu_write, "read": self.read,
            "publish_copy": self.publish_copy, "read_alias": self.read_alias,
        }
    def run(self):
        handlers = self.event_handlers()
        for self.event_number, item in enumerate(self.trace, 1):
            try:
                op = item["op"]
                if op not in handlers:
                    raise TraceError(f"unknown operation {op!r}")
                fields = {key: value for key, value in item.items() if key != "op"}
                handlers[op](**fields)
            except ObservationMismatch:
                raise
            except (KeyError, TypeError, ValueError) as exc:
                raise TraceError(f"event {self.event_number}: {exc}") from exc
        return self

    def alloc(self, name, size):
        _identifier(name, "allocation name")
        if name in self.allocations:
            raise TraceError(f"allocation {name!r} is already live")
        if type(size) is not int or size <= 0:
            raise TraceError("allocation size must be a positive integer")
        generation = self.generations.get(name, 0) + 1
        self.generations[name] = generation
        self.allocations[name] = Allocation(name, generation, size, self.model(size))
        self.record("alloc", backing=(name, generation), size=size)

    def free(self, name):
        _identifier(name, "allocation name")
        target = self.allocations.pop(name)
        self.invalidate_copies(target, 0, target.size)
        self.views = {view: entry for view, entry in self.views.items() if entry[0] is not target}
        self.record("free", backing=target.key)

    def map(self, view, name, offset, size):
        _identifier(view, "view")
        _identifier(name, "allocation name")
        target = self.allocations[name]
        _check_range(offset, size, target.size, "mapping")
        previous = self.views.get(view)
        self.views[view] = target, offset, size, self.event_number
        self.record("map", view=view, backing=target.key, offset=offset, size=size,
                    previous_mapping_event=previous[3] if previous else None)

    def resolve(self, view, offset, size):
        _identifier(view, "view")
        target, base, capacity, _ = self.views[view]
        _check_range(offset, size, capacity, "access")
        return target, base + offset

    def depends_on(self, ticket, other):
        unseen = list(self.edges[ticket])
        visited = set()
        while unseen:
            dependency = unseen.pop()
            if dependency == other:
                return True
            if dependency not in visited:
                visited.add(dependency)
                unseen.extend(self.edges[dependency])
        return False

    def overlapping_writes(self, target, offset, size):
        for job in self.inflight.values():
            if job.target is target and _overlap(offset, size, job.offset, job.size):
                yield job

    def overlapping_reads(self, target, offset, size):
        for job in self.inflight.values():
            source = job.source
            if (source is not None and source.target is target
                    and _overlap(offset, size, source.offset, source.size)):
                yield job

    def check_order(self, job):
        def unordered(jobs):
            return next((other for other in jobs
                         if not self.depends_on(job.ticket, other.ticket)
                         and not self.depends_on(other.ticket, job.ticket)), None)

        previous = unordered(self.overlapping_writes(job.target, job.offset, job.size))
        if previous is not None:
            raise TraceError(f"unordered GPU writes {previous.ticket!r} and {job.ticket!r} "
                             f"overlap on {job.target.key!r}")
        previous = unordered(self.overlapping_reads(job.target, job.offset, job.size))
        if previous is None and job.source is not None:
            source = job.source
            previous = unordered(self.overlapping_writes(source.target, source.offset, source.size))
        if previous is not None:
            raise TraceError(f"unordered GPU read and write between {previous.ticket!r} and {job.ticket!r}")

    def submit(self, ticket, queue, after=(), view=None, offset=0, data=None, source=None,
               source_offset=0, size=None):
        target = None
        absolute = 0
        payload = b""
        copy_source = None
        whole = False
        if source is not None:
            if view is None or data is not None or size is None:
                raise TraceError("a copy requires source, destination, and size")
            origin, origin_offset = self.resolve(source, source_offset, size)
            target, absolute = self.resolve(view, offset, size)
            if origin is target and _overlap(origin_offset, size, absolute, size):
                raise TraceError("copy ranges overlap on the same backing")
            copy_source = CopySource(origin, origin_offset, size, source, source_offset,
                                     self.views[source][3])
            whole = (offset == source_offset == 0 and size == self.views[source][2] == self.views[view][2])
        elif size is not None or source_offset != 0:
            raise TraceError("copy size and source offset require a source")
        elif view is not None:
            payload = _payload(data)
            target, absolute = self.resolve(view, offset, len(payload))
        elif data is not None or offset != 0:
            raise TraceError("a write requires a view")
        job = Submission(ticket, target, absolute, payload, view, offset, copy_source, whole)
        if target is not None:
            self.check_order(job)
        self.inflight[ticket] = job
        self.queues.setdefault(queue, deque()).append(ticket)
        self.record("submit", queue=queue, ticket=ticket, dependencies=self.edges[ticket],
                    view=view, backing=target.key if target else None,
                    mapping_event=self.views[view][3] if target else None,
                    offset=absolute, size=job.size, copy_from=copy_source.describe() if copy_source else None)

    def step(self, queue, expect=None):
        _identifier(queue, "queue")
        fifo = self.queues.get(queue)
        if not fifo:
            result = "idle"
        else:
            ticket = fifo[0]
            waiting_for = [dep for dep in self.edges[ticket] if dep not in self.completed]
            if waiting_for:
                self.metrics.blocked_steps += 1
                self.record("blocked", queue=queue, head=ticket, waiting_for=waiting_for)
                result = "blocked"
            else:
                job = self.inflight.pop(fifo.popleft())
                copy_from = None
                if self.explain and job.source is not None:
                    source = job.source
                    copy_from = source.describe()
                    copy_from["writers"] = self.read_sources(source.target.key, source.offset, source.size)
                if job.target is not None:
                    self.finish_write(job)
                self.completed.add(ticket)
                self.record("retire", queue=queue, ticket=ticket,
                            backing=job.target.key if job.target else None,
                            offset=job.offset, size=job.size, copy_from=copy_from)
                result = ticket
        self.observe("step", queue, result, expect)

    def copy_bytes(self, job):
        source = job.source
        return source.target.memory.device_read(source.offset, source.size)

    def finish_write(self, pending):
        target = pending.target
        self.invalidate_copies(target, pending.offset, pending.size)
        data = pending.data
        if pending.source is not None:
            source = pending.source
            data = self.copy_bytes(pending)
            alive = self.allocations.get(target.name) is target
            self.copy_receipts[pending.ticket] = CopyReceipt(
                (target.key, pending.offset, pending.size) if alive and pending.whole else None,
                (*source.target.key, source.offset, source.size),
                pending.whole,
            )
            self.metrics.device_copy_bytes += pending.size
            self.metrics.device_copies += 1
        target.memory.gpu_write(pending.offset, data, self.metrics)
        self.retired_targets.append(target.key)

    def invalidate_copies(self, target, offset, size):
        for receipt in self.copy_receipts.values():
            if receipt.destination is not None:
                backing, start, length = receipt.destination
                if backing == target.key and _overlap(offset, size, start, length):
                    receipt.destination = None

    def view_range(self, view):
        _identifier(view, "view")
        target, offset, size, _ = self.views[view]
        return target.key, offset, size

    def publish_copy(self, ticket, view, expect=None):
        _identifier(ticket, "ticket")
        region = self.view_range(view)
        pending = self.inflight.get(ticket)
        if pending is not None and pending.source is not None:
            result = "pending"
        else:
            receipt = self.copy_receipts.get(ticket)
            if receipt is None:
                raise TraceError(f"ticket {ticket!r} is not a buffer copy")
            if not receipt.whole:
                result = "partial"
            elif receipt.destination != region:
                result = "stale"
            elif next(self.overlapping_writes(self.views[view][0], *region[1:]), None) is not None:
                result = "pending"
            else:
                receipt.published = True
                result = "published"
        self.observe("publish", f"{ticket} through {view}", result, expect)
        self.record("publish", ticket=ticket, view=view, backing=region[0], result=result)

    def read_alias(self, view, expect=None):
        region = self.view_range(view)
        result = next((list(receipt.origin) for receipt in self.copy_receipts.values()
                       if receipt.published and receipt.destination == region), "absent")
        if result != "absent" and next(self.overlapping_writes(self.views[view][0], *region[1:]), None) is not None:
            result = "pending"
        self.observe("alias", view, result, expect)
        self.record("alias", view=view, backing=region[0], origin=result)

    def check_cpu_access(self, target, offset, size):
        write = next(self.overlapping_writes(target, offset, size), None)
        if write:
            raise TraceError(
                f"CPU access overlaps pending GPU write {write.ticket!r} on {target.key!r}"
            )

    def cpu_write(self, view, offset, data):
        payload = _payload(data)
        target, absolute = self.resolve(view, offset, len(payload))
        self.check_cpu_access(target, absolute, len(payload))
        pending = next(self.overlapping_reads(target, absolute, len(payload)), None)
        if pending is not None:
            raise TraceError(f"CPU access overlaps pending GPU read {pending.ticket!r} on {target.key!r}")
        self.invalidate_copies(target, absolute, len(payload))
        target.memory.cpu_write(absolute, payload)
        if self.explain:
            self.record("cpu_write", view=view, backing=target.key, offset=absolute, size=len(payload),
                        mapping_event=self.views[view][3], data=payload.hex())

    def read(self, view, offset, size, expect=None):
        target, absolute = self.resolve(view, offset, size)
        self.check_cpu_access(target, absolute, size)
        transferred = self.metrics.transferred
        result = target.memory.read(absolute, size, self.metrics).hex()
        if self.explain:
            sources = self.read_sources(target.key, absolute, size)
            self.record("read", view=view, backing=target.key, offset=absolute, data=result,
                        mapping_event=self.views[view][3], sources=sources,
                        transferred=self.metrics.transferred - transferred)
        self.observe("read", f"{view} {target.key!r} [{absolute}:{absolute + size}]", result, expect)

    def read_sources(self, backing, offset, size):
        """Explain the read by assigning each byte range to its latest writer."""
        uncovered = [(offset, offset + size)]
        sources = []
        for entry in reversed(self.timeline):
            if entry.get("backing") != backing or entry["kind"] not in {"alloc", "retire", "cpu_write"}:
                continue
            start = entry.get("offset", 0)
            end = start + entry["size"]
            remaining = []
            for left, right in uncovered:
                overlap_start, overlap_end = max(start, left), min(end, right)
                if overlap_start >= overlap_end:
                    remaining.append((left, right))
                    continue
                sources.append({"event": entry["event"], "offset": overlap_start,
                                "size": overlap_end - overlap_start})
                if left < overlap_start:
                    remaining.append((left, overlap_start))
                if overlap_end < right:
                    remaining.append((overlap_end, right))
            uncovered = remaining
            if not uncovered:
                break
        return sorted(sources, key=lambda source: source["offset"])

    def observe(self, kind, subject, result, expect):
        self.observations.append((self.event_number, kind, subject, result))
        if expect is not None and expect != result:
            detail = f"{kind} {subject}: expected {expect!r}, observed {result!r}"
            if self.explain and kind == "read":
                detail += f"; read sources {self.timeline[-1]['sources']!r}"
            raise ObservationMismatch(self.event_number, kind, subject, expect, result, detail)

    def pending(self):
        return tuple(self.inflight)

    def image(self):
        return {name: (target.generation, target.memory.snapshot())
                for name, target in self.allocations.items()}


def compare(trace, *, explain=False):
    trace = tuple(trace)
    eager = Simulator(trace, Eager, explain=explain).run()
    deferred = Simulator(trace, Deferred, explain=explain)
    failure = None
    try:
        deferred.run()
    except ObservationMismatch as error:
        failure = error
    for original, candidate in zip(eager.observations, deferred.observations, strict=failure is None):
        if original != candidate:
            number, op, subject, expected = original
            if failure is not None and number == failure.event_number:
                raise failure
            actual = candidate[-1]
            detail = f"{op} {subject}: eager {expected!r}, deferred {actual!r}"
            raise ObservationMismatch(number, op, subject, expected, actual, detail)
    if failure is not None:
        raise failure
    if eager.pending() != deferred.pending() or eager.retired_targets != deferred.retired_targets:
        raise TraceError("replays differ in pending tickets or retired backings")
    if eager.image() != deferred.image():
        raise TraceError("replays differ in the final live backing bytes")
    return eager, deferred


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="JSON array of synthetic trace events")
    parser.add_argument("--explain", action="store_true", help="include the deferred replay timeline")
    args = parser.parse_args()
    try:
        trace = json.loads(args.trace.read_text(encoding="utf-8"))
        if not isinstance(trace, list):
            raise TraceError("trace must be a JSON array")
        eager, deferred = compare(trace, explain=args.explain)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    result = {
        "eager": asdict(eager.metrics), "deferred": asdict(deferred.metrics),
        "pending": deferred.pending(), "observations": deferred.observations,
    }
    if args.explain:
        result["timeline"] = deferred.timeline
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
