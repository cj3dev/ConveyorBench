"""SURGE design guards, separate from necessary feasibility certificates.

These reserve docks for burst work, and the main/feed belts for transport.
They deliberately reject some solvable draws; only the necessary bounds claim
never to reject a solvable scenario. No controller or engine is imported here.
"""

from collections import Counter, defaultdict, deque
from typing import Any


def surge_pressure(scenario: dict[str, Any]) -> dict[str, Any]:
    from .lint import free_flow_transit

    nodes = {n["id"]: n for n in scenario["layout"]["nodes"]}
    segments = scenario["layout"]["segments"]
    by_segment = {s["id"]: s for s in segments}
    roots = {s["to"] for s in segments if nodes[s["from"]]["kind"] == "INDUCT"}
    # Only buffers usable by every parcel class count toward this design guard.
    capacity = sum(
        s["length"]
        for s in segments
        if s["to"] in roots and nodes[s["from"]]["kind"] != "INDUCT" and not s["tags"]
    )
    bins: Counter = Counter()
    for n in nodes.values():
        if n["kind"] == "CHUTE":
            bins[n["dest"]] += n["capacity"]
    incoming = defaultdict(list)
    departures = defaultdict(list)
    for event in scenario["events"]:
        if event["kind"] == "ARRIVAL":
            incoming[event["t"]].append(event["dest"])
    for truck in scenario["trucks"]:
        departures[truck["departs_at"]].append(truck["dest"])
    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    eligible = Counter()
    fifo_late = Counter()
    suffixes = {}
    finish = -1
    arrivals = [e for e in scenario["events"] if e["kind"] == "ARRIVAL"]

    def release(event):
        return event["t"] + by_segment[nodes[event["dock"]]["out"]]["length"]

    for event in sorted(arrivals, key=lambda e: (release(e), e["item"])):
        finish = max(release(event), finish + 1)
        inlet = by_segment[nodes[event["dock"]]["out"]]
        key = inlet["to"], event["dest"], event["hazmat"], event["weight"] == "H"
        if key not in suffixes:
            suffixes[key] = free_flow_transit(scenario["layout"], inlet["to"], event["dest"], event)
        due = trucks[event["dest"], event["due_truck"]]
        if due < scenario["horizon"]:
            eligible[event["prio"]] += 1
            fifo_late[event["prio"]] += suffixes[key] is None or finish + suffixes[key] > due
    inventory: Counter = Counter()
    backlog = peak_wait = peak = peak_tick = 0
    peak_destinations = {}
    for tick in range(scenario["horizon"]):
        for dest in incoming[tick]:
            inventory[dest] += 1
        backlog += len(incoming[tick])
        # Ideal pooled FIFO, service in the arrival tick, no transit or returns.
        peak_wait = max(peak_wait, backlog - 1)
        backlog = max(0, backlog - 1)
        excess = {d: count - bins[d] for d, count in inventory.items() if count > bins[d]}
        pressure = sum(excess.values())
        if pressure > peak:
            peak, peak_tick, peak_destinations = pressure, tick, excess
        # Arrivals precede departures; account for the pre-departure peak.
        for dest in departures[tick]:
            inventory[dest] = max(0, inventory[dest] - bins[dest])
    return {
        "storage_peak": peak,
        "storage_tick": peak_tick,
        "storage_destinations": peak_destinations,
        "return_capacity": capacity,
        "dump_allowance": len(arrivals) * scenario["objectives"]["missort_max_per_mille"] // 1000,
        "fifo_wait": peak_wait,
        "fifo_late": dict(fifo_late),
        "eligible": dict(eligible),
    }


def merge_misses(scenario: dict[str, Any]) -> dict[str, Any]:
    """Ideal longest-queue induction merge with per-dock caps and booked deadlines.

    Each dock holds its queue slots plus its inlet cells. A parcel reaches the
    merge after its inlet length; each tick the merge serves the head of the
    ready dock with the most parcels (ties: greatest dock id). Downstream travel
    is free-flow along the shortest class-safe path; there is no return traffic,
    bin limit or congestion. Refused eligible parcels count as late.
    """
    from .lint import free_flow_transit

    nodes = {n["id"]: n for n in scenario["layout"]["nodes"]}
    by_segment = {s["id"]: s for s in scenario["layout"]["segments"]}
    docks = [n["id"] for n in scenario["layout"]["nodes"] if n["kind"] == "INDUCT"]
    inlet = {d: by_segment[nodes[d]["out"]] for d in docks}
    capacity = {d: nodes[d]["queue_capacity"] + inlet[d]["length"] for d in docks}
    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    horizon = scenario["horizon"]
    # Stable sort by tick: canonical files are already in this order, and a misordered file (which lint
    # reports separately) must still terminate rather than wait forever for a tick that has passed.
    arrivals = deque(sorted((e for e in scenario["events"] if e["kind"] == "ARRIVAL"), key=lambda e: e["t"]))
    queues: dict[str, deque] = {d: deque() for d in docks}
    suffixes: dict[tuple, int | None] = {}
    eligible = {"EXPRESS": 0, "STANDARD": 0}
    late = {"EXPRESS": 0, "STANDARD": 0}
    refused = total = 0
    tick = 0
    while arrivals or any(queues.values()):
        while arrivals and arrivals[0]["t"] <= tick:
            event = arrivals.popleft()
            total += 1
            due = trucks[event["dest"], event["due_truck"]]
            eligible[event["prio"]] += due < horizon
            if len(queues[event["dock"]]) >= capacity[event["dock"]]:
                refused += 1
                late[event["prio"]] += due < horizon
            else:
                queues[event["dock"]].append(event)
        ready = [d for d in docks if queues[d] and queues[d][0]["t"] + inlet[d]["length"] <= tick]
        if ready:
            dock = max(ready, key=lambda d: (len(queues[d]), d))
            event = queues[dock].popleft()
            key = inlet[dock]["to"], event["dest"], event["hazmat"], event["weight"] == "H"
            if key not in suffixes:
                suffixes[key] = free_flow_transit(scenario["layout"], key[0], event["dest"], event)
            due = trucks[event["dest"], event["due_truck"]]
            if due < horizon:
                late[event["prio"]] += suffixes[key] is None or tick + suffixes[key] > due
        tick += 1
    return {"late": late, "eligible": eligible, "refused": refused, "arrivals": total}


def surge_errors(scenario: dict[str, Any]) -> list[str]:
    if scenario.get("provenance", {}).get("family") != "SURGE":
        return []
    pressure = surge_pressure(scenario)
    errors = []
    if pressure["storage_peak"] > pressure["return_capacity"] + pressure["dump_allowance"]:
        errors.append("generated SURGE return storage guard exceeded")
    minima = scenario["objectives"]["on_time_min_per_mille"]
    if any(
        1000 * pressure["fifo_late"][p] > (1000 - minima[p]) * count
        for p, count in pressure["eligible"].items()
    ):
        errors.append("generated SURGE FIFO slack guard exceeded")
    merge = merge_misses(scenario)
    if 1000 * merge["refused"] > scenario["objectives"]["refused_max_per_mille"] * merge["arrivals"] or any(
        1000 * merge["late"][p] > (1000 - minima[p]) * count for p, count in merge["eligible"].items()
    ):
        errors.append("generated SURGE merge deadline guard exceeded")
    return errors
