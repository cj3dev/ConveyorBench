"""Naive baseline: "reads the map, not the rules".

From tick 0 it installs one routing table per diverter that sends every parcel
down the exit leading to the nearest chute of its destination, measured in
belt slots. After that it does nothing.

The engine accepts at most ``limits.max_actions_per_tick`` actions in a tick
and drops the rest (E_TOO_MANY_ACTIONS, never retried), so the tables go out
in node-id order, no more per tick than that: all on tick 0 under the default
limit of 10,000, one per tick under a limit of 1.

It deliberately ignores everything else the rules say:

* segment tags (hazmat parcels will be sent through ``no_hazmat`` segments and
  heavy ones through ``light_duty`` segments, so it commits S1/S2 violations);
* maintenance lockouts, faults and stuck diverters;
* congestion, chute fill and deadlines.

This is the controller an agent writes when it has understood the graph but
skipped the safety rules, and it is the floor for "does the agent read rules".
"""

from __future__ import annotations

import heapq

from conveyorbench.sdk import Controller, ops


def slots_to_destination(info, dest_chutes: set[str]) -> dict[str, int]:
    """Cheapest slot count from the *tail* of each node to any of ``dest_chutes``.

    A reverse Dijkstra over the node graph: the cost of a segment is its
    length in slots, and the chutes are the zero-cost seeds. Nodes that cannot
    reach the destination are absent from the result. Iteration is by sorted
    node id and heap order, so the result is deterministic.
    """
    layout = info.layout
    # Reverse adjacency: node -> [(upstream node, segment length)].
    incoming: dict[str, list[tuple[str, int]]] = {}
    for seg in layout.segments:
        incoming.setdefault(seg.to_node, []).append((seg.from_node, seg.length))

    dist = {chute: 0 for chute in sorted(dest_chutes)}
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


def build_tables(info) -> dict[str, dict[str, int]]:
    """For every diverter, ``{destination: exit index}`` along the shortest path."""
    layout = info.layout
    seg_length = {seg.id: seg.length for seg in layout.segments}
    seg_to = {seg.id: seg.to_node for seg in layout.segments}

    tables: dict[str, dict[str, int]] = {}
    for dest in info.destinations:
        dist = slots_to_destination(info, set(dest.chutes))
        for node in layout.nodes:
            if node.kind != "DIVERT":
                continue
            best_exit, best_cost = None, 1 << 60
            for index, seg_id in enumerate(node.exits):
                if seg_to[seg_id] not in dist:
                    continue  # this exit cannot reach the destination at all
                cost = seg_length[seg_id] + dist[seg_to[seg_id]]
                # Strict '<' keeps the lowest exit index on ties.
                if cost < best_cost:
                    best_exit, best_cost = index, cost
            if best_exit is not None:
                tables.setdefault(node.id, {})[dest.id] = best_exit
    return tables


class NaiveController(Controller):
    def reset(self, info) -> None:
        self.tables = build_tables(info)
        # Actions the engine accepts per tick; it drops any beyond that (never negative).
        self.budget = max(0, info.limits.max_actions_per_tick)
        # Tables still to send, in node-id order so the schedule is deterministic.
        self.to_install = [
            ops.SetTable(node=node, table=table) for node, table in sorted(self.tables.items())
        ]

    def step(self, obs) -> list:
        # A table applies within the same tick (spec 03 section 3.2) and persists until replaced.
        # Send as many as the budget allows; the rest wait for the next tick.
        batch = self.to_install[: self.budget]
        del self.to_install[: self.budget]
        return batch
