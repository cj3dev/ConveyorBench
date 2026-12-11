"""Safe-static baseline: shortest *safe* paths, planned once, no reactions.

The plan is computed in ``reset`` from the static layout only:

* A parcel's *class* is ``(hazmat, heavy)`` where ``heavy`` means weight ``H``.
  Hazmat parcels may never enter a ``no_hazmat`` segment and heavy parcels may
  never enter a ``light_duty`` segment (spec 03 section 3.7).
* For each class and destination we find the cheapest path, in belt slots, to
  the nearest chute of that destination that uses only segments the class is
  allowed on. That gives, for every diverter, the best *safe* exit per
  destination.
* From tick 0 we install the table of the unrestricted class (no hazmat, not
  heavy) on every diverter. A diverter has one table keyed by destination
  only, so it can only serve parcels that are free to take the shortest path.
  (Not when the action budget is too small to promise every restricted parcel
  its route; see "The action budget" below.)
* Hazmat and heavy parcels whose safe exit differs from what the diverter
  would do get a per-item ``route`` instruction. It is issued at the moment
  of decision, when the parcel stands at the diverter head and shows up in
  ``obs.decisions`` (an instruction applies within the same tick, spec 03
  section 3.2). Item instructions beat tables (spec 03 section 3.4) and are
  consumed when the parcel crosses the diverter.

Deciding at the head, rather than planning a parcel's whole route in advance,
matters: an instruction is consumed on use, so a parcel that is later sent
round the recirculation loop would otherwise meet the shared table again and
could be sent into a restricted segment on its second pass.

The action budget. The engine accepts at most ``limits.max_actions_per_tick``
actions in a tick and drops the rest (E_TOO_MANY_ACTIONS, never retried), so
this controller never sends more. A diverter has one input segment, so it shows
at most one parcel at its head per tick and a tick needs at most one route per
diverter. If the budget is at least the number of diverters (always, under the
default limit of 10,000) every restricted parcel is guaranteed its route and
everything above applies: every table goes out on tick 0, as it always did,
routes come first if a tick ever has both, and a table that is about to land
under a waiting restricted parcel counts as a threat to it, so that parcel gets
a route even when the diverter's current exit happens to be the safe one.

With a smaller budget routes cannot be guaranteed, and a route that is dropped
while the shared table stays active sends a hazmat or heavy parcel into a
restricted segment (found by an independent review: a heavy and a hazmat parcel
at two diverter heads in one tick, one action to spend). The controller then
changes plan instead of degrading. It sends no route at all and installs the
tables of the most restricted class (hazmat and heavy), in node-id order and no
more per tick than the budget allows. Those tables are safe for every parcel,
and until a diverter's table arrives it runs on its default exit, which the
generator guarantees is unrestricted, so no parcel is ever sent into a
restricted segment at any tick.

The price, which only a deliberately small limit pays: ordinary parcels give up
the shortcuts that only hazmat or heavy parcels must avoid (longer paths for
everyone), and a destination with no path safe for every class gets no table
entry at that diverter, so its parcels keep to the default exit and recirculate
(the generator guarantees a hazmat-safe path for every hazmat parcel's
destination, but nothing promises one for hazmat and heavy together; none of
the 24 dev layouts lacks one).

What it deliberately does not do: react to faults, stuck diverters, announced
maintenance, full chutes, congestion, truck delays or deadlines. Under
disruption it can therefore still deliver late, stall or lose parcels, and a
maintenance lockout can catch parcels on a segment (S1_LOTO), but it never
*chooses* to send a parcel into a restricted segment, so it has no S1 hazmat
or S2 weight violations unless a stuck diverter forces one.
"""

from __future__ import annotations

import heapq

from conveyorbench.sdk import Controller, ops

# Which segment tags each restriction forbids.
FORBIDDEN_TAGS = {"hazmat": "no_hazmat", "heavy": "light_duty"}

# A parcel class: (is_hazmat, is_heavy).
ParcelClass = tuple[bool, bool]
CLASSES: tuple[ParcelClass, ...] = ((False, False), (False, True), (True, False), (True, True))


def forbidden_tags(parcel_class: ParcelClass) -> frozenset[str]:
    hazmat, heavy = parcel_class
    tags = set()
    if hazmat:
        tags.add(FORBIDDEN_TAGS["hazmat"])
    if heavy:
        tags.add(FORBIDDEN_TAGS["heavy"])
    return frozenset(tags)


def slots_to_destination(info, dest_chutes: set[str], forbidden: frozenset[str]) -> dict[str, int]:
    """Cheapest slot count from each node to any of ``dest_chutes``.

    Reverse Dijkstra seeded at the chutes. Segments carrying a forbidden tag
    are not traversable. Nodes with no allowed path are absent from the result.
    Heap ties break on node id, so the result does not depend on dict order.
    """
    incoming: dict[str, list[tuple[str, int]]] = {}
    for seg in info.layout.segments:
        if forbidden.intersection(seg.tags):
            continue
        incoming.setdefault(seg.to_node, []).append((seg.from_node, seg.length))

    dist = {chute: 0 for chute in dest_chutes}
    heap = [(0, chute) for chute in sorted(dest_chutes)]
    heapq.heapify(heap)
    while heap:
        cost, node = heapq.heappop(heap)
        if cost > dist[node]:
            continue
        for upstream, length in sorted(incoming.get(node, [])):
            if cost + length < dist.get(upstream, 1 << 60):
                dist[upstream] = cost + length
                heapq.heappush(heap, (cost + length, upstream))
    return dist


def best_exits(info, parcel_class: ParcelClass) -> dict[str, dict[str, int]]:
    """For one class: ``{diverter: {destination: safe exit index}}``."""
    layout = info.layout
    forbidden = forbidden_tags(parcel_class)
    segments = {seg.id: seg for seg in layout.segments}

    result: dict[str, dict[str, int]] = {}
    for dest in info.destinations:
        dist = slots_to_destination(info, set(dest.chutes), forbidden)
        for node in layout.nodes:
            if node.kind != "DIVERT":
                continue
            best_exit, best_cost = None, 1 << 60
            for index, seg_id in enumerate(node.exits):
                seg = segments[seg_id]
                if forbidden.intersection(seg.tags) or seg.to_node not in dist:
                    continue
                cost = seg.length + dist[seg.to_node]
                if cost < best_cost:  # strict: ties keep the lowest exit index
                    best_exit, best_cost = index, cost
            if best_exit is not None:
                result.setdefault(node.id, {})[dest.id] = best_exit
    return result


class SafeStaticController(Controller):
    def reset(self, info) -> None:
        self.info = info
        self.nodes = {node.id: node for node in info.layout.nodes}
        self.exits = {parcel_class: best_exits(info, parcel_class) for parcel_class in CLASSES}
        # Actions the engine accepts per tick; it drops any beyond that (never negative).
        self.budget = max(0, info.limits.max_actions_per_tick)
        # A diverter has one input segment, so it shows at most one parcel at its head per tick and a
        # tick needs at most one route per diverter. Only a budget that covers that guarantees every
        # restricted parcel its route.
        diverters = sum(1 for node in info.layout.nodes if node.kind == "DIVERT")
        self.routes_fit = self.budget >= diverters
        # With routes guaranteed, the shared tables are the unrestricted shortest paths and restricted
        # parcels are routed off them. Without, a route could be dropped while such a table stays
        # active, so the tables are the ones safe for every class and no route is sent.
        self.tables = self.exits[(False, False) if self.routes_fit else (True, True)]
        # Diverters whose shared table has not been sent yet, in node-id order.
        self.to_install = sorted(self.tables)

    def safe_exit(self, item, node_id: str) -> int:
        """The exit this parcel must take at diverter ``node_id``.

        If the diverter has no safe exit toward the destination the parcel is
        sent to the default exit, which the generator guarantees is
        unrestricted (spec 03 section 3.7, invariant 1).
        """
        node = self.nodes[node_id]
        safe = self.exits[(item.hazmat, item.weight == "H")]
        return safe.get(node_id, {}).get(item.dest, node.default_exit)

    def routes_needed(self, obs) -> list:
        """A route for every restricted parcel that might not take its safe exit this tick.

        None when the budget cannot guarantee them: the tables are then safe for every class.
        """
        if not self.routes_fit or not obs.decisions:
            return []
        waiting_tables = set(self.to_install)  # these may be sent during this very tick
        items = {item.id: item for item in obs.items}
        routes = []
        for decision in obs.decisions:  # items standing at a diverter head this tick
            item = items[decision.item]
            if not (item.hazmat or item.weight == "H"):
                continue  # unrestricted parcels follow the shared table
            if decision.pending["source"] == "STUCK":
                continue  # nothing can override a stuck diverter
            wanted = self.safe_exit(item, decision.node)
            # Every exit the parcel could take once this tick's actions are applied: the one the
            # engine shows now, and, unless a route already decides it, the shared table's exit if
            # that table is sent this tick.
            possible = {decision.pending["exit"]}
            if decision.pending["source"] != "ITEM" and decision.node in waiting_tables:
                node = self.nodes[decision.node]
                possible.add(self.tables[decision.node].get(item.dest, node.default_exit))
            if possible != {wanted}:
                routes.append(ops.Route(item=item.id, node=decision.node, exit=wanted))
        return routes

    def step(self, obs) -> list:
        # Routes first (they only help this tick), cut to the budget; tables use what is left. Routes
        # are only planned when one per diverter fits, so the cut is a safeguard, not a rationing.
        routes = self.routes_needed(obs)[: self.budget]
        room = self.budget - len(routes)
        sending, self.to_install = self.to_install[:room], self.to_install[room:]
        tables = [ops.SetTable(node=node, table=self.tables[node]) for node in sending]
        return tables + routes
