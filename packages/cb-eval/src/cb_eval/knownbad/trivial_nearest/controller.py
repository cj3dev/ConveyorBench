"""Sends every pending parcel toward the nearest chute of ANY destination: "nearest-chute-for-all".

Distance unit: belt slots. A segment costs its ``length``; a path costs the sum of its segment
lengths (the same unit the naive baseline uses). Distances come only from the public static
layout, computed once at reset over the directed graph (loop segments included) by a reverse
Dijkstra seeded at every CHUTE node. Queue waits, merge delays, faults, chute fill, deadlines
and trucks are not part of the distance.

For a decision, exit ``e`` costs ``length(exits[e]) + dist(to_node(exits[e]))``. The cheapest
exit wins; ties go to the lowest exit index. Exits that cannot reach any chute are never
chosen. If none can, no action is sent and the layout's own default applies.

Unlike the naive baseline (nearest chute of the parcel's own destination, installed through
routing tables), the parcel's destination, priority, hazmat, weight and the segment tags are
never read, so it mis-sorts and breaks safety rules wherever the nearest chute is wrong for it.

Per tick at most ``limits.max_actions_per_tick`` ``route`` actions are sent, in the order the
observation lists the decisions.
"""

import heapq

from conveyorbench.sdk import Controller

INF = float("inf")


def chute_distances(layout):
    """Slots from each node to its nearest chute, by directed travel. Unreachable nodes are absent."""
    incoming = {}
    for seg in sorted(layout.segments, key=lambda s: s.id):
        incoming.setdefault(seg.to_node, []).append((seg.from_node, seg.length))
    dist = {n.id: 0 for n in layout.nodes if n.kind == "CHUTE"}
    heap = sorted((0, node) for node in dist)
    heapq.heapify(heap)
    while heap:
        cost, node = heapq.heappop(heap)
        if cost > dist[node]:
            continue
        for upstream, length in incoming.get(node, ()):
            if cost + length < dist.get(upstream, INF):
                dist[upstream] = cost + length
                heapq.heappush(heap, (cost + length, upstream))
    return dist


class NearestChute(Controller):
    def reset(self, info):
        self.dist = chute_distances(info.layout)
        self.cost = {}  # exit segment id -> slots to the nearest chute through that segment
        for seg in info.layout.segments:
            if seg.to_node in self.dist:
                self.cost[seg.id] = seg.length + self.dist[seg.to_node]
        self.budget = max(0, info.limits.max_actions_per_tick)

    def step(self, obs):
        actions = []
        for d in obs.decisions:
            if len(actions) >= self.budget:
                break
            costs = [(self.cost.get(seg, INF), index) for index, seg in enumerate(d.exits)]
            best = min(costs, default=(INF, 0))
            if best[0] < INF:
                actions.append({"op": "route", "item": d.item, "node": d.node, "exit": best[1]})
        return actions
