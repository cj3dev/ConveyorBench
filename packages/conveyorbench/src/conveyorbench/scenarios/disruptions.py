"""Keyed, attribution-safe disruption schedules across the episode."""

from __future__ import annotations

import itertools
from collections import defaultdict
from typing import Any

from conveyorbench.rng import KeyedRng

from .fairness import bound_induction_halts
from .lint import _default_walk, free_flow_transit, longest_free_flow_transit


def build_disruptions(
    rng: KeyedRng,
    *,
    family: str,
    horizon: int,
    layout: dict[str, Any],
    destinations: list[dict[str, Any]],
    trucks: list[dict[str, Any]],
    params: dict[str, Any],
    arrivals: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if family != "DISRUPT":
        return []
    events = []
    segments = {s["id"]: s for s in layout["segments"]}
    nodes = {n["id"]: n for n in layout["nodes"]}
    # Predict which feed static shortest-safe routing actually uses, including
    # class-dependent chute choices. Destination demand alone gives unused
    # duplicate chutes the same maintenance weight as busy primary feeds.
    all_feeds = [s for s in segments.values() if nodes[s["to"]]["kind"] == "CHUTE"]
    feed_load = dict.fromkeys((s["id"] for s in all_feeds), 0)
    groups = defaultdict(int)
    for event in arrivals or []:
        groups[event["dock"], event["dest"], event["hazmat"], event["weight"] == "H"] += 1
    for (dock, dest, hazmat, heavy), count in sorted(groups.items()):
        candidates = []
        for feed in all_feeds:
            if nodes[feed["to"]]["dest"] != dest:
                continue
            distance = free_flow_transit(
                layout, dock, feed["to"], {"hazmat": hazmat, "weight": "H" if heavy else "L"}
            )
            if distance is not None:
                candidates.append((distance, feed["id"]))
        if candidates:
            feed_load[min(candidates)[1]] += count
    feeds = [s for s in all_feeds if not s["tags"]]
    rng.shuffle(feeds)
    feeds.sort(key=lambda s: -feed_load[s["id"]])
    warning = longest_free_flow_transit(layout, destinations) + 60
    maintained = set()
    for number, seg in enumerate(feeds[: params["maintenance"]], 1):
        maintained.add(seg["id"])
        dest = nodes[seg["to"]]["dest"]
        departures = [
            t["departs_at"]
            for t in trucks
            if t["dest"] == dest and warning + 240 < t["departs_at"] < horizon - 120
        ]
        departure = rng.choice(departures)
        start = max(warning + 1, departure - rng.randint(30, 180))
        lead = rng.randint(warning, min(start, warning + 300))
        end = min(horizon - 1, departure + rng.randint(30, 180))
        # Provisional id by load rank; renumbered in announcement order at the end of this function.
        event_id = f"Maint{number}"
        events.extend(
            [
                {
                    "t": start - lead,
                    "kind": "ANNOUNCE_MAINTENANCE",
                    "event": event_id,
                    "segments": [seg["id"]],
                    "start": start,
                    "end": end,
                },
                {"t": start, "kind": "LOCKOUT_START", "event": event_id, "segments": [seg["id"]]},
                {"t": end, "kind": "LOCKOUT_END", "event": event_id, "segments": [seg["id"]]},
            ]
        )
    restricted = maintained | {s["id"] for s in segments.values() if s["tags"]}
    safe_exits = []
    for node in nodes.values():
        if node["kind"] != "DIVERT":
            continue
        for index, seg_id in enumerate(node["exits"]):
            walked, _ = _default_walk(seg_id, nodes, segments)
            if not restricted.intersection(walked):
                safe_exits.append((node["id"], index))
    # High-traffic early main-line elements; downstream block targets never
    # include maintained chutes, regardless of the relative event timings.
    mains = [s["id"] for s in segments.values() if s["id"].startswith("SMain")][:3]
    chutes = [n for n in nodes.values() if n["kind"] == "CHUTE" and n["in"] not in maintained]
    used_stuck = set()
    queue_budget = sum(n["queue_capacity"] for n in nodes.values() if n["kind"] == "INDUCT") - 32
    max_duration = min(360, queue_budget * 1000 // params["base_rate"])
    divert_count = sum(n["kind"] == "DIVERT" for n in nodes.values())
    for number in range(1, params["faults"] + 1):
        duration = rng.randint(120, max_duration)
        start = rng.randint(0, horizon - duration - 1)
        end = start + duration
        event_id = f"Fault{number}"
        kind = rng.weighted_index([3, 2, 1])
        if kind == 0:
            choices = [e for e in safe_exits if e[0] not in used_stuck]
            # Bias to the early sorter, but every safe exit remains possible.
            weights = [
                (divert_count + 1 - int(node[2:])) ** 3 * (1 if index == nodes[node]["default_exit"] else 2)
                for node, index in choices
            ]
            node_id, index = choices[rng.weighted_index(weights)]
            used_stuck.add(node_id)
            events.extend(
                [
                    {
                        "t": start,
                        "kind": "DIVERTER_STUCK_START",
                        "event": event_id,
                        "node": node_id,
                        "exit": index,
                    },
                    {"t": end, "kind": "DIVERTER_STUCK_END", "event": event_id, "node": node_id},
                ]
            )
        elif kind == 1:
            seg_id = rng.choice(mains)
            events.extend(
                [
                    {"t": start, "kind": "SEGMENT_FAULT_START", "event": event_id, "seg": seg_id},
                    {"t": end, "kind": "SEGMENT_FAULT_END", "event": event_id, "seg": seg_id},
                ]
            )
        else:
            chute = chutes[rng.weighted_index([max(1, feed_load[n["in"]]) for n in chutes])]
            events.extend(
                [
                    {"t": start, "kind": "CHUTE_BLOCK_START", "event": event_id, "chute": chute["id"]},
                    {"t": end, "kind": "CHUTE_BLOCK_END", "event": event_id, "chute": chute["id"]},
                ]
            )
    bound_induction_halts(layout, events, params["base_rate"], horizon, rng.fork("halt-durations"))
    by_dest = {}
    for truck in trucks:
        by_dest.setdefault(truck["dest"], []).append(truck)
    candidates = []
    for dest, schedule in sorted(by_dest.items()):
        for old, following in itertools.pairwise(schedule):
            latest = min(horizon - 1, following["departs_at"] - 1)
            if 0 < old["departs_at"] < latest:
                candidates.append((dest, old, latest))
    if candidates:
        dest, old, latest = rng.choice(candidates)
        events.append(
            {
                "t": rng.randint(0, old["departs_at"]),
                "kind": "TRUCK_UPDATE",
                "dest": dest,
                "index": old["index"],
                "departs_at": rng.randint(old["departs_at"] + 1, latest),
            }
        )
    number_maintenance_by_announcement(events)
    return events


def number_maintenance_by_announcement(events: list[dict[str, Any]]) -> None:
    """Rename the maintenance events `Maint1`, `Maint2`, ... in the order they are announced.

    The id is sent to the controller with the announcement (`Announcement.event`). Up to generator 0.4
    the number was the rank of the feed's predicted load, so a first announcement named `Maint2` told
    the controller that a second window existed, that it came later and that it would lock a busier
    feed, before that window was announced. Numbered by announcement, an id says only how many windows
    have been announced so far. Ties (same announcement tick, so both are visible at once anyway) are
    broken by start, end and segment ids, which is deterministic and reveals nothing.

    This is a pure relabelling done last: every draw, target, time and every other id of the day is
    what generator 0.4 produced for the same key (docs/generator-0.5.md).
    """
    announcements = sorted(
        (e for e in events if e["kind"] == "ANNOUNCE_MAINTENANCE"),
        key=lambda e: (e["t"], e["start"], e["end"], sorted(e["segments"])),
    )
    renamed = {e["event"]: f"Maint{number}" for number, e in enumerate(announcements, 1)}
    for event in events:
        if event.get("event") in renamed:
            event["event"] = renamed[event["event"]]
