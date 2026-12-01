"""Independent finite oracle. Only Python's standard library is used here."""

from dataclasses import dataclass
from itertools import permutations


class Rejection(Exception):
    def __init__(self, event, reason, observations=()):
        self.observations = list(observations)
        self.event = event
        self.reason = reason


@dataclass(frozen=True)
class Span:
    key: tuple
    begin: int
    end: int
    bound_at: int

    @property
    def region(self):
        return self.key, self.begin, self.end

    def overlaps(self, other):
        return (self.key == other.key
                and max(self.begin, other.begin) < min(self.end, other.end))


class Orders:
    """Enumerate all total extensions of the explicit and FIFO constraints."""

    def __init__(self, events):
        declared = [event for event in events if event["op"] == "submit"]
        if len(declared) > 3:
            raise ValueError("the oracle enumerates at most three submitted tickets")
        edges = [(parent, row["ticket"]) for row in declared for parent in row.get("after", ())]
        edges.extend((early["ticket"], late["ticket"])
                     for i, late in enumerate(declared) for early in declared[:i]
                     if early["queue"] == late["queue"])
        self.extensions = []
        for order in permutations(item["ticket"] for item in declared):
            rank = {ticket: i for i, ticket in enumerate(order)}
            if all(rank[left] < rank[right] for left, right in edges):
                self.extensions.append(order)
        self.arrivals = []
        self.done = []

    def ordered(self, a, b):
        directions = {order.index(a) < order.index(b) for order in self.extensions}
        return len(directions) == 1

    def active(self):
        return tuple(ticket for ticket, _ in self.arrivals if ticket not in self.done)

    def complete(self, queue):
        pending = [ticket for ticket, route in self.arrivals if route == queue and ticket not in self.done]
        if not pending:
            return "idle"
        ticket = pending[0]
        prefix = (*self.done, ticket)
        if any(order[:len(prefix)] == prefix for order in self.extensions):
            self.done.append(ticket)
            return ticket
        return "blocked"


class Names:
    """Logical names resolve through birth and binding history; submitted spans are immutable."""

    def __init__(self):
        self.births = []
        self.deaths = set()
        self.bindings = []

    def live(self, name):
        return next((key for key, _ in reversed(self.births)
                     if key[0] == name and key not in self.deaths), None)

    def lookup(self, view):
        for alias, span in reversed(self.bindings):
            if alias == view:
                return span if span.key not in self.deaths else None
        return None

    def handle(self, event, ordinal):
        op = event["op"]
        if op == "alloc":
            name = event["name"]
            generation = 1 + sum(key[0] == name for key, _ in self.births)
            self.births.append(((name, generation), event["size"]))
        elif op == "free":
            self.deaths.add(self.live(event["name"]))
        elif op == "map":
            begin = event.get("offset", 0)
            self.bindings.append((event["view"],
                                  Span(self.live(event["name"]), begin, begin + event["size"], ordinal)))
        else:
            return False
        return True

    def section(self, view, offset, size, ordinal):
        whole = self.lookup(view)
        if whole is None or offset < 0 or size < 1 or offset + size > whole.end - whole.begin:
            raise Rejection(ordinal, "bounds")
        return Span(whole.key, whole.begin + offset, whole.begin + offset + size, whole.bound_at)


@dataclass(frozen=True)
class Write:
    event: int
    span: Span
    data: bytes


@dataclass(frozen=True)
class Transfer:
    destination: Span | None
    source: Span | None
    payload: bytes
    whole: bool


def copy_replay(events):
    names, order = Names(), Orders(events)
    if not order.extensions:
        raise Rejection(0, "cycle")
    jobs, writes, receipts, publication, observations = {}, [], {}, set(), []

    def bytes_at(span):
        needed = set(range(span.begin, span.end))
        result = bytearray(span.end - span.begin)
        for write in reversed(writes):
            if write.span.overlaps(span):
                for address in needed.intersection(range(write.span.begin, write.span.end)):
                    result[address - span.begin] = write.data[address - write.span.begin]
                    needed.remove(address)
            if not needed:
                break
        return bytes(result)

    def available(receipt, view):
        span, source, completed_at, whole = receipt
        if not whole or span.region != view.region:
            return False
        return all(write.event <= completed_at or not write.span.overlaps(span) for write in writes)

    def covered_by_pending_write(span):
        return any(jobs[ticket].destination is not None
                   and jobs[ticket].destination.overlaps(span) for ticket in order.active())

    for number, item in enumerate(events, 1):
        if names.handle(item, number):
            continue
        op = item["op"]
        if op == "submit":
            ticket, route = item["ticket"], item["queue"]
            dest = src = None
            data = b""
            whole = False
            if "view" in item:
                data = bytes.fromhex(item.get("data", ""))
                size = item.get("size", len(data))
                dest = names.section(item["view"], item.get("offset", 0), size, number)
                if "source" in item:
                    src = names.section(item["source"], item.get("source_offset", 0), size, number)
                    if src.overlaps(dest):
                        raise Rejection(number, "overlap", observations)
                    whole = (src == names.lookup(item["source"]) and dest == names.lookup(item["view"]))
                for other in order.active():
                    job = jobs[other]
                    if job.destination is None:
                        continue
                    conflicts = (dest.overlaps(job.destination)
                                 or (src is not None and src.overlaps(job.destination))
                                 or (job.source is not None and dest.overlaps(job.source)))
                    if conflicts and not order.ordered(ticket, other):
                        raise Rejection(number, "unordered", observations)
            jobs[ticket] = Transfer(dest, src, data, whole)
            order.arrivals.append((ticket, route))
        elif op == "step":
            result = order.complete(item["queue"])
            if result in jobs:
                job = jobs[result]
                if job.destination is not None:
                    data = bytes_at(job.source) if job.source else job.payload
                    writes.append(Write(number, job.destination, data))
                    if job.source is not None:
                        receipts[result] = (job.destination, job.source, number, job.whole)
            observations.append((number, "step", result))
        elif op in {"cpu_write", "read"}:
            payload = bytes.fromhex(item.get("data", ""))
            span = names.section(item["view"], item.get("offset", 0),
                                 item.get("size", len(payload)), number)
            if covered_by_pending_write(span):
                raise Rejection(number, "pending write", observations)
            if op == "cpu_write":
                if any(jobs[ticket].source is not None and span.overlaps(jobs[ticket].source)
                       for ticket in order.active()):
                    raise Rejection(number, "pending read", observations)
                writes.append(Write(number, span, payload))
            else:
                observations.append((number, "read", bytes_at(span).hex()))
        elif op == "publish_copy":
            ticket, view = item["ticket"], names.lookup(item["view"])
            if ticket not in receipts:
                result = "pending"
            elif not receipts[ticket][3]:
                result = "partial"
            elif not available(receipts[ticket], view):
                result = "stale"
            elif covered_by_pending_write(view):
                result = "pending"
            else:
                result = "published"
                publication.add(ticket)
            observations.append((number, "publish", result))
        elif op == "read_alias":
            view = names.lookup(item["view"])
            origins = [receipt[1] for ticket, receipt in receipts.items()
                       if ticket in publication and available(receipt, view)]
            if not origins:
                result = "absent"
            elif covered_by_pending_write(view):
                result = "pending"
            else:
                origin, = origins
                result = [*origin.key, origin.begin, origin.end - origin.begin]
            observations.append((number, "alias", result))
        else:
            raise AssertionError(f"unmodeled copy event {op}")
    images = {key[0]: (key[1], bytes_at(Span(key, 0, size, 0)).hex())
              for key, size in names.births if key not in names.deaths}
    return {"observations": observations, "pending": order.active(), "image": images}


def state_replay(events, native_common=False):
    """Check projected per-backing command words, plus whole-resource ordering."""
    names, order = Names(), Orders(events)
    if not order.extensions:
        raise Rejection(0, "cycle")
    plans, leases, observations = {}, {}, []
    for number, item in enumerate(events, 1):
        if names.handle(item, number):
            continue
        op = item["op"]
        if op == "prepare_states":
            plans[item["ticket"]] = [(row, names.lookup(row["view"])) for row in item["commands"]]
        elif op == "submit":
            ticket, route = item["ticket"], item["queue"]
            by_backing = {}
            for row, span in plans.get(ticket, ()):
                if span != names.lookup(row["view"]):
                    raise Rejection(number, "stale plan", observations)
                by_backing.setdefault(span.key, []).append(row)
            for key, word in by_backing.items():
                transitions = ["COMMON"]
                for row in word:
                    old = transitions[-1]
                    if row["op"] == "access":
                        state = row["state"]
                        allowed = old == state or (native_common and old == "COMMON")
                        new = state
                    else:
                        before = row["before"]
                        allowed = (old == before or (native_common and old == "COMMON"
                                                      and before in {"COPY_SOURCE", "COPY_DEST"}))
                        new = row["after"]
                    if not allowed:
                        raise Rejection(number, "state", observations)
                    transitions.append(new)
            for other in order.active():
                if set(by_backing).intersection(leases[other]) and not order.ordered(ticket, other):
                    raise Rejection(number, "unordered", observations)
            leases[ticket] = tuple(sorted(by_backing))
            order.arrivals.append((ticket, route))
        elif op == "step":
            observations.append((number, "step", order.complete(item["queue"])))
        elif op == "check_release":
            key = item["name"], item["generation"]
            if key not in names.deaths or any(key in leases[ticket] for ticket in order.active()):
                raise Rejection(number, "held", observations)
        else:
            raise AssertionError(f"unmodeled state event {op}")
    return {"observations": observations, "pending": order.active(),
            "retained": {ticket: leases[ticket] for ticket in order.active() if leases[ticket]}}
