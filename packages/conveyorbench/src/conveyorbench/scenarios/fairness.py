"""Structural induction-halt budgets, with no engine or controller dependency."""

from __future__ import annotations

import itertools
from typing import Any

from conveyorbench.rng import KeyedRng

FAULT_STARTS = {"SEGMENT_FAULT_START", "DIVERTER_STUCK_START", "CHUTE_BLOCK_START"}


def is_induction_halt(layout: dict[str, Any], event: dict[str, Any] | list[dict[str, Any]]) -> bool:
    """Does the combined active set cut at least half the destinations for a class?

    Begin at induction merges and respect forced exits, faults, lockouts and
    class restrictions. A single event remains accepted for callers inspecting
    a fault in isolation; schedule checks must use the full active set.
    """
    active = [event] if isinstance(event, dict) else event
    removed = {e["seg"] for e in active if e["kind"] == "SEGMENT_FAULT_START"}
    removed.update(s for e in active if e["kind"] == "LOCKOUT_START" for s in e["segments"])
    blocked = {e["chute"] for e in active if e["kind"] == "CHUTE_BLOCK_START"}
    stuck = {e["node"]: e["exit"] for e in active if e["kind"] == "DIVERTER_STUCK_START"}
    nodes = {n["id"]: n for n in layout["nodes"]}
    segments = {s["id"]: s for s in layout["segments"]}
    roots = {
        segments[n["out"]]["to"] for n in nodes.values() if n["kind"] == "INDUCT" and n["out"] in segments
    }
    destinations = {n["dest"] for n in nodes.values() if n["kind"] == "CHUTE"}
    outgoing: dict[str, list[dict[str, Any]]] = {}
    for seg in segments.values():
        outgoing.setdefault(seg["from"], []).append(seg)
    for hazmat, heavy in ((False, False), (True, False), (False, True), (True, True)):
        seen, reached = set(), set()
        pending = sorted(roots)
        while pending:
            node_id = pending.pop()
            if node_id in seen:
                continue
            seen.add(node_id)
            node = nodes.get(node_id)
            if node is None:
                continue  # The main linter reports malformed graph references.
            if node["kind"] == "CHUTE":
                if node_id not in blocked:
                    reached.add(node["dest"])
                continue
            for seg in outgoing.get(node_id, []):
                if seg["id"] in removed:
                    continue
                if node_id in stuck:
                    exits = node.get("exits", [])
                    if not 0 <= stuck[node_id] < len(exits) or seg["id"] != exits[stuck[node_id]]:
                        continue
                if (hazmat and "no_hazmat" in seg.get("tags", [])) or (
                    heavy and "light_duty" in seg.get("tags", [])
                ):
                    continue
                pending.append(seg["to"])
        if destinations and 2 * len(reached) <= len(destinations):
            return True
    return False


def halt_limits(layout: dict[str, Any], base: int) -> tuple[int, int]:
    """Loss-free slack cap, queue reserve, and full steady-load recovery window."""
    queue = sum(n["queue_capacity"] for n in layout["nodes"] if n["kind"] == "INDUCT")
    cap = min(120, queue * 1000 // base)
    window = (1000 * cap + (1000 - base) - 1) // (1000 - base)
    return cap, window


def halting_intervals(layout: dict[str, Any], events: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Sweep event boundaries; merge contiguous halts even as active sets change."""
    ends = {e.get("event"): e["t"] for e in events if e["kind"].endswith("_END")}
    starts = [e for e in events if e["kind"] in FAULT_STARTS | {"LOCKOUT_START"} and e["event"] in ends]
    edges = sorted({e["t"] for e in starts} | {ends[e["event"]] for e in starts})
    intervals: list[tuple[int, int]] = []
    for a, b in itertools.pairwise(edges):
        active = [e for e in starts if e["t"] <= a < ends[e["event"]]]
        if active and is_induction_halt(layout, active):
            if intervals and intervals[-1][1] == a:
                intervals[-1] = intervals[-1][0], b
            else:
                intervals.append((a, b))
    return intervals


def max_window_union(intervals: list[tuple[int, int]], window: int) -> int:
    """Maximum measure of a half-open interval union in any sliding window."""
    union: list[tuple[int, int]] = []
    for a, b in sorted(intervals):
        if union and a <= union[-1][1]:
            union[-1] = union[-1][0], max(b, union[-1][1])
        else:
            union.append((a, b))
    candidates = {x for pair in union for x in pair} | {x - window for pair in union for x in pair}
    return max(
        (sum(max(0, min(b, t + window) - max(a, t)) for a, b in union) for t in candidates),
        default=0,
    )


def bound_induction_halts(layout, events, base, horizon, rng: KeyedRng):
    """Place faults in draw order against all lockouts and already placed faults.

    Trial schedules shorten every fault participating in a combined halt using
    its independent keyed duration. Shortening only restores paths, so earlier
    placements stay within budget. Preserve starts when valid, otherwise take
    the nearest integer start (earlier on ties); never share a disruption start.
    """
    cap, window = halt_limits(layout, base)
    ends = {e.get("event"): e for e in events if e["kind"].endswith("_END")}
    faults = [e for e in events if e["kind"] in FAULT_STARTS]
    durations = {e["event"]: rng.fork(e["event"]).randint((cap + 1) // 2, cap) for e in faults}
    placed = [e for e in events if e["kind"] in {"LOCKOUT_START", "LOCKOUT_END"}]
    for event in faults:
        end = ends[event["event"]]
        original, duration = event["t"], end["t"] - event["t"]
        used = {e["t"] for e in placed if e["kind"].endswith("_START")}
        for start in sorted(range(horizon), key=lambda t: (abs(t - original), t)):
            if start in used:
                continue
            trial = [dict(e) for e in placed] + [event | {"t": start}, end | {"t": start + duration}]
            trial_ends = {e["event"]: e for e in trial if e["kind"].endswith("_END")}
            halts = halting_intervals(layout, trial)
            for fault in trial:
                if fault["kind"] in FAULT_STARTS:
                    fault_end = trial_ends[fault["event"]]
                    if any(fault["t"] < b and fault_end["t"] > a for a, b in halts):
                        fault_end["t"] = fault["t"] + min(
                            durations[fault["event"]], fault_end["t"] - fault["t"]
                        )
            if trial_ends[event["event"]]["t"] >= horizon:
                continue
            if max_window_union(halting_intervals(layout, trial), window) <= cap:
                # Commit only the chosen trial, including shortened prior faults.
                by_key = {(e["event"], e["kind"]): e for e in trial}
                for actual in placed + [event, end]:
                    actual["t"] = by_key[actual["event"], actual["kind"]]["t"]
                placed.extend([event, end])
                break
        else:
            raise ValueError("induction halt budget cannot fit fault schedule")
