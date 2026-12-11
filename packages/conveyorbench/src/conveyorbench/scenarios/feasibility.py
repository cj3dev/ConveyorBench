"""Optimistic necessary bounds, independent of engine and controllers.

Passing these bounds is not a constructive feasibility certificate. The release
still requires the two-reference feasibility filter in spec 03 section 4.3.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from typing import Any

from .lint import _indexes, _intervals, _safe, free_flow_transit


def _departure_capacity_losses(nodes, arrivals, trucks, horizon):
    """Exact maximum interval matching in a zero-transit relaxation.

    At each destination departure, assign up to the summed bin capacity to
    released parcels with the earliest booked truck first. An exchange argument
    makes this optimal: replacing a later-deadline assignment by an available
    earlier-deadline parcel never reduces future matching choices. Classes are
    matched independently as well as together; their losses must not be added
    to the combined matching loss, since the same parcels may be counted.
    """
    capacity = defaultdict(int)
    for node_id in sorted(nodes):
        node = nodes[node_id]
        if node["kind"] == "CHUTE":
            capacity[node["dest"]] += node["capacity"]
    departures = defaultdict(list)
    for (dest, index), tick in sorted(trucks.items()):
        if tick < horizon:
            departures[dest].append((index, tick))
    jobs = defaultdict(list)
    for event in arrivals:
        if trucks[event["dest"], event["due_truck"]] < horizon:
            jobs[event["dest"]].append(event)
    losses = dict.fromkeys(("EXPRESS", "STANDARD", "ALL"), 0)
    for dest in sorted(jobs):
        released = sorted(jobs[dest], key=lambda e: (e["t"], e["item"]))
        for prio in losses:
            population = [e for e in released if prio == "ALL" or e["prio"] == prio]
            heap = []
            cursor = matched = 0
            for index, tick in departures[dest]:
                # Same-tick arrivals are deliberately allowed. Actual movement,
                # chute throughput, closures and safety can only reduce service.
                while cursor < len(population) and population[cursor]["t"] <= tick:
                    heapq.heappush(heap, population[cursor]["due_truck"])
                    cursor += 1
                while heap and heap[0] < index:
                    heapq.heappop(heap)
                for _ in range(min(capacity[dest], len(heap))):
                    heapq.heappop(heap)
                    matched += 1
            losses[prio] += len(population) - matched
    return losses


def feasibility_lower_bounds(scenario: dict[str, Any]) -> dict[str, Any]:
    layout, horizon = scenario["layout"], scenario["horizon"]
    nodes, segments, outgoing, _ = _indexes(layout)
    events = scenario["events"]
    arrivals = [e for e in events if e["kind"] == "ARRIVAL"]
    docks = [n for n in nodes.values() if n["kind"] == "INDUCT"]
    # This bound applies to the generated single-merge sorter grammar. Other
    # layouts still get the per-item shortest-path bound below.
    common = {segments[n["out"]]["to"] for n in docks}
    merge_candidates = sorted(common)
    single_merge = len(merge_candidates) == 1 and nodes[merge_candidates[0]]["kind"] == "MERGE"
    merge = merge_candidates[0] if single_merge else None
    closed: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for a, b, target, _ in _intervals(events, "SEGMENT_FAULT_START", "SEGMENT_FAULT_END", "seg", horizon):
        closed[target].append((a, b))
    for a, b, targets, _ in _intervals(events, "LOCKOUT_START", "LOCKOUT_END", "segments", horizon):
        for target in targets:
            closed[target].append((a, b))
    blocked: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for a, b, target, _ in _intervals(events, "CHUTE_BLOCK_START", "CHUTE_BLOCK_END", "chute", horizon):
        blocked[target].append((a, b))

    def open_at(tick, intervals):
        for a, b in sorted(intervals):
            if a <= tick < b:
                tick = b
        return tick

    stuck = defaultdict(list)
    stuck_starts = {e["event"]: e for e in events if e["kind"] == "DIVERTER_STUCK_START"}
    for a, b, node, event_id in _intervals(
        events, "DIVERTER_STUCK_START", "DIVERTER_STUCK_END", "node", horizon
    ):
        start = stuck_starts[event_id]
        stuck[node].append((a, b, nodes[node]["exits"][start["exit"]]))

    def edge_open(tick, seg_id):
        # Waiting is allowed, but an incompatible exit cannot be traversed
        # during a stuck interval. Closures and stuck waits may interact.
        while True:
            candidate = open_at(tick, closed[seg_id])
            for a, b, forced in sorted(stuck[segments[seg_id]["from"]]):
                if a <= candidate < b and seg_id != forced:
                    candidate = b
            if candidate == tick:
                return tick
            tick = candidate

    def earliest(event, release=None):
        # Unlimited storage and no competing parcels. Stuck exits are enforced;
        # waiting for release is allowed. Mid-segment freezes are ignored. Every relaxation
        # can only improve delivery time, making a miss a valid lower bound.
        # S2 overweight does not fail success; restrict only S1 hazmat routes.
        source = event["dock"] if release is None else merge
        initial = event["t"] if release is None else release
        heap = [(initial, source)]
        best = {source: initial}
        result = horizon + 1
        while heap:
            tick, node_id = heapq.heappop(heap)
            if tick != best[node_id]:
                continue
            node = nodes[node_id]
            if node["kind"] == "CHUTE" and node["dest"] == event["dest"]:
                result = min(result, open_at(tick, blocked[node_id]))
            for seg_id in sorted(outgoing.get(node_id, [])):
                seg = segments[seg_id]
                if not _safe(seg, {"hazmat": event["hazmat"]}):
                    continue
                eta = edge_open(tick, seg_id) + seg["length"]
                if eta < best.get(seg["to"], horizon + 2):
                    best[seg["to"]] = eta
                    heapq.heappush(heap, (eta, seg["to"]))
        return result

    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    for event in events:
        if event["kind"] == "TRUCK_UPDATE":
            trucks[event["dest"], event["index"]] = event["departs_at"]
    # One FIFO per dock, with independent service per tick (shared-merge
    # contention is still relaxed). Allow the entire scenario refusal budget
    # at EACH dock, and choose which predecessors to omit optimally. This can
    # only make a parcel earlier than any objective-satisfying controller.
    fifo_release = {}
    if single_merge:
        refusal_budget = (
            scenario.get("objectives", {}).get("refused_max_per_mille", 10) * len(arrivals) // 1000
        )
        by_dock = defaultdict(list)
        for event in arrivals:
            by_dock[event["dock"]].append(event)
        for dock, population in sorted(by_dock.items()):
            finish = [-1] * (refusal_budget + 1)
            for event in sorted(population, key=lambda e: (e["t"], e["item"])):
                inlet = nodes[dock]["out"]
                release = open_at(event["t"], closed[inlet]) + segments[inlet]["length"]
                kept = [open_at(max(release, t + 1), closed[nodes[merge]["out"]]) for t in finish]
                fifo_release[event["item"]] = kept[-1]
                finish = [kept[0]] + [min(kept[r], finish[r - 1]) for r in range(1, len(finish))]
    eligible = {p: 0 for p in ("EXPRESS", "STANDARD")}
    individual = dict.fromkeys(eligible, 0)
    classes = (*eligible, "ALL")
    jobs = {p: defaultdict(list) for p in classes}
    transit_cache = {}
    for event in arrivals:
        due = trucks[event["dest"], event["due_truck"]]
        if due >= horizon:
            continue
        prio = event["prio"]
        eligible[prio] += 1
        if earliest(event, fifo_release.get(event["item"])) > due:
            individual[prio] += 1
        if single_merge:
            cache_key = (event["dest"], event["hazmat"])
            if cache_key not in transit_cache:
                transit_cache[cache_key] = free_flow_transit(
                    layout, merge, event["dest"], {"hazmat": event["hazmat"]}
                )
            suffix = transit_cache[cache_key]
            deadline = due - suffix if suffix is not None else -1
            release = fifo_release[event["item"]]
            jobs[prio][release].append(deadline)
            jobs["ALL"][release].append(deadline)

    refused = 0
    edf_misses = dict.fromkeys(classes, 0)
    if single_merge:
        output = nodes[merge]["out"]
        capacity = sum(n["queue_capacity"] + segments[n["out"]]["length"] for n in docks)
        demand = defaultdict(int)
        for event in arrivals:
            demand[event["t"]] += 1
        backlog = 0
        heaps = {p: [] for p in classes}
        for tick in range(horizon):
            backlog += demand[tick]
            refused += max(0, backlog - capacity)
            backlog = min(backlog, capacity)
            available = open_at(tick, closed[output]) == tick
            if available:
                backlog = max(0, backlog - 1)
            for prio in classes:
                heap = heaps[prio]
                for deadline in jobs[prio][tick]:
                    heapq.heappush(heap, deadline)
                while heap and heap[0] < tick:
                    heapq.heappop(heap)
                    edf_misses[prio] += 1
                if available and heap:
                    heapq.heappop(heap)
        for prio in classes:
            edf_misses[prio] += len(heaps[prio])
    # Dock-local overflow: each FIFO gets its own inlet cells, but unlimited
    # independent merge service. Pooling cannot hide one overflowing dock.
    fifo_refused = 0
    if single_merge:
        by_tick_dock = defaultdict(int)
        for event in arrivals:
            by_tick_dock[event["t"], event["dock"]] += 1
        for dock in docks:
            backlog = 0
            capacity = dock["queue_capacity"] + segments[dock["out"]]["length"]
            closures = closed[dock["out"]] + closed[nodes[merge]["out"]]
            for tick in range(horizon):
                backlog += by_tick_dock[tick, dock["id"]]
                fifo_refused += max(0, backlog - capacity)
                backlog = min(backlog, capacity)
                if open_at(tick, closures) == tick:
                    backlog = max(0, backlog - 1)
        refused = max(refused, fifo_refused)
    storage = _storage_bound(nodes, segments, arrivals, trucks, horizon)
    departure_losses = _departure_capacity_losses(nodes, arrivals, trucks, horizon)
    losses = {p: max(individual[p], edf_misses[p], departure_losses[p]) for p in eligible}
    return {
        "arrivals": len(arrivals),
        "eligible": eligible,
        "refused": refused,
        "late_or_lost": losses,
        "late_or_lost_total": max(sum(losses.values()), edf_misses["ALL"], departure_losses["ALL"]),
        "departure_capacity_losses": departure_losses,
        **storage,
    }


def feasibility_errors(scenario: dict[str, Any]) -> list[str]:
    bounds = feasibility_lower_bounds(scenario)
    obj = scenario["objectives"]
    errors = []
    if 1000 * bounds["refused"] > obj["refused_max_per_mille"] * bounds["arrivals"]:
        errors.append(f"feasibility: refusal lower bound {bounds['refused']} exceeds objective")
    # A physical overflow can only be refused or placed in a wrong chute;
    # late/undelivered parcels continue occupying space. Count all arrivals,
    # including post-horizon bookings, and allow the full dump budget.
    dump_budget = obj.get("missort_max_per_mille", 5) * bounds["arrivals"] // 1000
    refusal_budget = obj["refused_max_per_mille"] * bounds["arrivals"] // 1000
    if bounds["storage_losses"] > dump_budget + refusal_budget:
        errors.append("feasibility: finite storage lower bound exceeds refusal plus dump budgets")
    for prio in bounds["eligible"]:
        allowed = (1000 - obj["on_time_min_per_mille"][prio]) * bounds["eligible"][prio]
        if 1000 * bounds["late_or_lost"][prio] > allowed:
            errors.append(f"feasibility: {prio} lateness/loss lower bound exceeds objective")
    total_allowed = sum(
        (1000 - obj["on_time_min_per_mille"][p]) * count // 1000 for p, count in bounds["eligible"].items()
    )
    if bounds["late_or_lost_total"] > total_allowed:
        errors.append("feasibility: combined lateness/loss lower bound exceeds class budgets")
    return errors


def _storage_bound(nodes, segments, arrivals, trucks, horizon):
    """Inventory cut with zero transit and unlimited entry throughput.

    Greedy departures maximize the cumulative number loaded at each destination.
    Thus its remaining inventory is a lower bound on real inventory minus all
    refusals/missorts. Bins hold at most their capacity between departures.
    Every other cell is credited as freely interchangeable storage, including
    ALL return lanes, main/feed/inlet belts and dock queues. Counting only return
    lanes would not be a necessary bound: a controller may stop other belts.
    """
    bins = defaultdict(int)
    external = sum(s["length"] for s in segments.values())
    external += sum(n["queue_capacity"] for n in nodes.values() if n["kind"] == "INDUCT")
    roots = {segments[n["out"]]["to"] for n in nodes.values() if n["kind"] == "INDUCT"}
    returns = sum(
        s["length"] for s in segments.values() if s["to"] in roots and nodes[s["from"]]["kind"] != "INDUCT"
    )
    for node in nodes.values():
        if node["kind"] == "CHUTE":
            bins[node["dest"]] += node["capacity"]
    incoming, departures = defaultdict(list), defaultdict(list)
    for event in arrivals:
        incoming[event["t"]].append(event["dest"])
    for (dest, _), tick in trucks.items():
        if tick < horizon:
            departures[tick].append(dest)
    inventory = defaultdict(int)
    peak = 0
    for tick in range(horizon):
        for dest in incoming[tick]:
            inventory[dest] += 1
        # Arrivals must fit before transport/departures can free space. Greedy
        # departures through t-1 still minimize retained inventory at this cut.
        peak = max(peak, sum(max(0, count - bins[dest]) for dest, count in inventory.items()))
        # Same-tick arrivals load immediately, another optimistic relaxation.
        for dest in departures[tick]:
            inventory[dest] = max(0, inventory[dest] - bins[dest])
    return {
        "storage_losses": max(0, peak - external),
        "storage_peak": peak,
        "storage_capacity": external,
        "return_storage_capacity": returns,
    }
