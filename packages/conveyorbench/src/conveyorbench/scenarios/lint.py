"""Engine-independent graph and schedule checks for generated scenarios."""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from itertools import pairwise
from typing import Any

from .generated_checks import generated_errors
from .validation import validate_scenario


def _indexes(layout: dict[str, Any]):
    nodes = {node.get("id"): node for node in layout.get("nodes", []) if isinstance(node, dict)}
    segments = {seg.get("id"): seg for seg in layout.get("segments", []) if isinstance(seg, dict)}
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    for seg_id, seg in segments.items():
        outgoing[seg.get("from")].append(seg_id)
        incoming[seg.get("to")].append(seg_id)
    return nodes, segments, outgoing, incoming


def _safe(seg: dict[str, Any], item_flags: dict[str, Any]) -> bool:
    tags = seg.get("tags", [])
    return not (item_flags.get("hazmat") and "no_hazmat" in tags) and not (
        item_flags.get("weight") == "H" and "light_duty" in tags
    )


def free_flow_transit(
    layout: dict[str, Any], src_node: str, dst_chute: str, item_flags: dict[str, Any]
) -> int | None:
    """Shortest safe free-flow transit, accepting a chute id or destination id."""

    if any(type(seg.get("length")) is not int or seg["length"] < 1 for seg in layout.get("segments", [])):
        raise ValueError("segment length must be an integer >= 1")
    nodes, segments, outgoing, _ = _indexes(layout)
    if src_node not in nodes:
        return None
    targets = {
        node_id
        for node_id, node in nodes.items()
        if node.get("kind") == "CHUTE" and (node_id == dst_chute or node.get("dest") == dst_chute)
    }
    if not targets:
        return None
    queue: list[tuple[int, str]] = [(0, src_node)]
    best = {src_node: 0}
    while queue:
        distance, node_id = heapq.heappop(queue)
        if distance != best[node_id]:
            continue
        if node_id in targets:
            return distance
        for seg_id in sorted(outgoing.get(node_id, [])):
            seg = segments[seg_id]
            if not _safe(seg, item_flags):
                continue
            target = seg.get("to")
            if target not in nodes:
                continue
            candidate = distance + seg.get("length", 0)
            if target not in best or candidate < best[target]:
                best[target] = candidate
                heapq.heappush(queue, (candidate, target))
    return None


def longest_free_flow_transit(layout: dict[str, Any], destinations: list[dict[str, Any]]) -> int:
    docks = [node["id"] for node in layout.get("nodes", []) if node.get("kind") == "INDUCT"]
    values = []
    for dock in docks:
        for dest in destinations:
            for flags in ({"hazmat": False, "weight": "L"}, {"hazmat": True, "weight": "H"}):
                value = free_flow_transit(layout, dock, dest["id"], flags)
                if value is not None:
                    values.append(value)
    return max(values, default=0)


def _default_walk(start_seg: str, nodes: dict, segments: dict) -> tuple[list[str], bool]:
    walked: list[str] = []
    seen: set[str] = set()
    seg_id = start_seg
    while seg_id in segments and seg_id not in seen:
        seen.add(seg_id)
        walked.append(seg_id)
        node = nodes.get(segments[seg_id].get("to"), {})
        kind = node.get("kind")
        if kind in {"PASS", "MERGE"}:
            seg_id = node.get("out")
        elif kind == "DIVERT":
            exits = node.get("exits", [])
            index = node.get("default_exit", -1)
            seg_id = exits[index] if isinstance(index, int) and 0 <= index < len(exits) else ""
        else:
            return walked, False
    return walked, seg_id in seen


def _downstream(
    start_segments: list[str], nodes: dict, segments: dict, outgoing: dict
) -> tuple[set[str], set[str]]:
    found_segments: set[str] = set()
    found_nodes: set[str] = set()
    pending = list(start_segments)
    while pending:
        seg_id = pending.pop()
        if seg_id in found_segments or seg_id not in segments:
            continue
        found_segments.add(seg_id)
        node_id = segments[seg_id].get("to")
        if node_id in found_nodes:
            continue
        found_nodes.add(node_id)
        pending.extend(outgoing.get(node_id, []))
    return found_segments, found_nodes


def _has_cycle_without_merge(nodes: dict, segments: dict, outgoing: dict) -> bool:
    state: dict[str, int] = {}

    def visit(node_id: str) -> bool:
        if nodes.get(node_id, {}).get("kind") == "MERGE":
            return False
        if state.get(node_id) == 1:
            return True
        if state.get(node_id) == 2:
            return False
        state[node_id] = 1
        for seg_id in outgoing.get(node_id, []):
            target = segments[seg_id].get("to")
            if target in nodes and visit(target):
                return True
        state[node_id] = 2
        return False

    return any(visit(node_id) for node_id in sorted(nodes) if state.get(node_id) is None)


def _intervals(events: list[dict], start_kind: str, end_kind: str, target_key: str, horizon: int):
    starts = {e["event"]: e for e in events if e["kind"] == start_kind}
    ends = {e["event"]: e for e in events if e["kind"] == end_kind}
    return [
        (e["t"], ends.get(event_id, {"t": horizon})["t"], e[target_key], event_id)
        for event_id, e in sorted(starts.items())
    ]


def _pair_errors(events: list[dict]) -> list[str]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        if "event" in event:
            groups[event["event"]].append(event)
    errors = []
    for event_id, group in sorted(groups.items()):
        by_kind: dict[str, list[dict]] = defaultdict(list)
        for event in group:
            by_kind[event["kind"]].append(event)
        lockout = any("LOCKOUT" in kind or kind == "ANNOUNCE_MAINTENANCE" for kind in by_kind)
        if lockout:
            expected = ("ANNOUNCE_MAINTENANCE", "LOCKOUT_START", "LOCKOUT_END")
            if set(by_kind) != set(expected) or any(len(by_kind[k]) != 1 for k in expected):
                errors.append(f"lockout event {event_id} needs exactly one announcement, start and end")
                continue
            announce, start, end = (by_kind[k][0] for k in expected)
            if (
                start["t"] != announce["start"]
                or end["t"] != announce["end"]
                or set(start["segments"]) != set(announce["segments"])
                or set(end["segments"]) != set(start["segments"])
                or not announce["t"] < start["t"] < end["t"]
            ):
                errors.append(f"lockout event {event_id} does not match its announcement")
        else:
            starts = [e for e in group if e["kind"].endswith("_START")]
            ends = [e for e in group if e["kind"].endswith("_END")]
            if len(starts) != 1 or len(ends) > 1:
                errors.append(f"event {event_id}: duplicate id or END without START")
                continue
            start = starts[0]
            if ends:
                end = ends[0]
                field = next(k for k in ("node", "seg", "chute") if k in start)
                if (
                    end["kind"] != start["kind"].replace("_START", "_END")
                    or end.get(field) != start[field]
                    or end["t"] <= start["t"]
                ):
                    errors.append(f"event {event_id}: END does not match START")
    return errors


def _event_sort_key(event: dict[str, Any]) -> tuple[int, int, str, str, int]:
    kind = event.get("kind", "")
    group = 0 if kind.endswith("_END") else 1 if kind.endswith("_START") else 2
    if kind == "ANNOUNCE_MAINTENANCE":
        group = 3
    elif kind == "ARRIVAL":
        group = 4
    if kind == "ARRIVAL":
        return event.get("t", -1), group, "", "", event.get("item", -1)
    target = str(event.get("node", event.get("seg", event.get("chute", event.get("dest", "")))))
    return event.get("t", -1), group, target, str(event.get("event", "")), 0


def lint(scenario: dict[str, Any]) -> list[str]:
    """Return all independently detected violations; an empty list means clean."""

    errors = validate_scenario(scenario)
    if errors:
        return errors
    layout = scenario.get("layout", {})
    destinations = scenario.get("destinations", [])
    events = scenario.get("events", [])
    horizon = scenario.get("horizon", 0)
    errors.extend(_pair_errors(events))
    if any(not 0 <= e["t"] < horizon for e in events):
        errors.append("event tick must be within horizon [0, horizon)")
    errors.extend(generated_errors(scenario))
    nodes, segments, outgoing, incoming = _indexes(layout)
    if events != sorted(events, key=_event_sort_key):
        errors.append("events are not in canonical order")

    event_targets = {
        "ARRIVAL": ("dock", nodes, "INDUCT"),
        "DIVERTER_STUCK_START": ("node", nodes, "DIVERT"),
        "DIVERTER_STUCK_END": ("node", nodes, "DIVERT"),
        "SEGMENT_FAULT_START": ("seg", segments, None),
        "SEGMENT_FAULT_END": ("seg", segments, None),
        "CHUTE_BLOCK_START": ("chute", nodes, "CHUTE"),
        "CHUTE_BLOCK_END": ("chute", nodes, "CHUTE"),
    }
    destination_ids = {dest.get("id") for dest in destinations}
    for event in events:
        rule = event_targets.get(event.get("kind"))
        if rule:
            field, collection, expected_kind = rule
            target = event.get(field)
            if target not in collection:
                errors.append(f"{event.get('kind')} references unknown {field} {target}")
            elif expected_kind and collection[target].get("kind") != expected_kind:
                errors.append(f"{event.get('kind')} target {target} is not {expected_kind}")
        if event.get("kind") in {"ARRIVAL", "TRUCK_UPDATE"} and event.get("dest") not in destination_ids:
            errors.append(f"{event.get('kind')} references unknown destination {event.get('dest')}")

    entity_ids: list[str] = []
    entity_ids.extend(node.get("id") for node in layout.get("nodes", []))
    entity_ids.extend(seg.get("id") for seg in layout.get("segments", []))
    entity_ids.extend(zone.get("id") for zone in layout.get("zones", []))
    entity_ids.extend(dest.get("id") for dest in destinations)
    if len(entity_ids) != len(set(entity_ids)):
        errors.append("ids must be globally unique across nodes, segments, zones and destinations")
    base_ids = set(entity_ids)
    for event_id in sorted({event.get("event") for event in events if event.get("event")}):
        if event_id in base_ids:
            errors.append(f"event id {event_id} violates globally unique ids")

    zones = {zone.get("id") for zone in layout.get("zones", [])}
    for seg_id, seg in segments.items():
        if seg.get("from") not in nodes:
            errors.append(f"segment {seg_id} has unknown producer")
        if seg.get("to") not in nodes:
            errors.append(f"segment {seg_id} has unknown consumer")
        if seg.get("zone") not in zones:
            errors.append(f"segment {seg_id} has unknown zone")
        path = seg.get("path")
        if not isinstance(path, list) or len(path) < 2:
            errors.append(f"segment {seg_id} needs a path polyline")
        elif seg.get("from") in nodes and seg.get("to") in nodes:
            if path[0] != nodes[seg["from"]].get("xy") or path[-1] != nodes[seg["to"]].get("xy"):
                errors.append(f"segment {seg_id} path endpoints do not match node xy")
            if any(a[0] != b[0] and a[1] != b[1] for a, b in pairwise(path)):
                errors.append(f"segment {seg_id} path is not axis-aligned")

    expected = {"INDUCT": (0, 1), "PASS": (1, 1), "CHUTE": (1, 0)}
    for node_id, node in nodes.items():
        kind = node.get("kind")
        actual_in = incoming.get(node_id, [])
        actual_out = outgoing.get(node_id, [])
        if kind == "MERGE":
            valid = len(actual_in) >= 2 and len(actual_out) == 1
        elif kind == "DIVERT":
            valid = len(actual_in) == 1 and len(actual_out) >= 2 and len(actual_out) == len(set(actual_out))
        elif kind in expected:
            want_in, want_out = expected[kind]
            valid = len(actual_in) == want_in and len(actual_out) == want_out
        else:
            valid = False
        if not valid:
            errors.append(f"node {node_id} violates {kind} degree rule")
        listed_in = node.get("in")
        if listed_in is not None:
            listed = listed_in if isinstance(listed_in, list) else [listed_in]
            if listed != actual_in:
                errors.append(f"node {node_id} input list disagrees with segments")
        listed_out = node.get("exits", node.get("out"))
        if listed_out is not None:
            listed = listed_out if isinstance(listed_out, list) else [listed_out]
            if listed != actual_out:
                errors.append(f"node {node_id} output list disagrees with segments")
        if kind == "DIVERT" and not (0 <= node.get("default_exit", -1) < len(node.get("exits", []))):
            errors.append(f"node {node_id} default exit is out of range")

    chute_ids = {node_id for node_id, node in nodes.items() if node.get("kind") == "CHUTE"}
    claimed: list[str] = []
    for dest in destinations:
        if not dest.get("chutes"):
            errors.append(f"destination {dest.get('id')} has no chute")
        claimed.extend(dest.get("chutes", []))
        for chute in dest.get("chutes", []):
            if chute not in chute_ids or nodes.get(chute, {}).get("dest") != dest.get("id"):
                errors.append(f"destination {dest.get('id')} references wrong chute {chute}")
    if set(claimed) != chute_ids or len(claimed) != len(set(claimed)):
        errors.append("each chute must serve exactly one destination")
    if _has_cycle_without_merge(nodes, segments, outgoing):
        errors.append("cycle without a MERGE")

    docks = [node_id for node_id, node in nodes.items() if node.get("kind") == "INDUCT"]
    for dock in docks:
        _, reachable_nodes = _downstream(outgoing.get(dock, []), nodes, segments, outgoing)
        missing = sorted(chute_ids - reachable_nodes)
        if missing:
            errors.append(f"chutes unreachable from {dock}: {', '.join(missing)}")
        start = nodes[dock].get("out", "")
        _, cycles = _default_walk(start, nodes, segments)
        if not cycles:
            errors.append(f"default path from {dock} does not end in a cycle")

    maintenance_segments = {
        seg_id
        for event in events
        if event.get("kind") in {"LOCKOUT_START", "LOCKOUT_END"}
        for seg_id in event.get("segments", [])
    }
    restricted = {
        seg_id for seg_id, seg in segments.items() if set(seg.get("tags", [])) & {"no_hazmat", "light_duty"}
    } | maintenance_segments
    for dock in docks:
        walked, _ = _default_walk(nodes[dock].get("out", ""), nodes, segments)
        if set(walked) & restricted:
            errors.append(f"default path from {dock} enters restricted or maintenance segment")
    for event in events:
        if event.get("kind") == "DIVERTER_STUCK_START" and event.get("node") in nodes:
            node = nodes[event["node"]]
            index = event.get("exit", -1)
            if not isinstance(index, int) or not (0 <= index < len(node.get("exits", []))):
                errors.append(f"stuck exit out of range at {event.get('node')}")
            else:
                walked, _ = _default_walk(node["exits"][index], nodes, segments)
                if set(walked) & restricted:
                    errors.append(f"stuck exit at {event['node']} enters restricted or maintenance segment")

    for event in events:
        if event["kind"] in {"LOCKOUT_START", "LOCKOUT_END"}:
            for seg_id in event["segments"]:
                if seg_id not in segments:
                    errors.append(f"lockout references unknown segment {seg_id}")
    longest = longest_free_flow_transit(layout, destinations)
    announcements: dict[str, dict] = {}
    lockout_starts = {e["event"]: e for e in events if e["kind"] == "LOCKOUT_START"}
    for event in events:
        if event.get("kind") == "ANNOUNCE_MAINTENANCE":
            announcements[event.get("event", "")] = event
            if (
                min(event["start"], lockout_starts.get(event["event"], {"t": event["start"]})["t"])
                - event["t"]
                < longest + 60
            ):
                errors.append(f"maintenance warning for {event.get('event')} is shorter than W_min")
            for seg_id in event.get("segments", []):
                if seg_id not in segments:
                    errors.append(f"maintenance references unknown segment {seg_id}")
                elif nodes.get(segments[seg_id].get("to"), {}).get(
                    "kind"
                ) != "CHUTE" and not seg_id.startswith("SX"):
                    errors.append(f"maintenance segment {seg_id} is not express or chute-feed")

    fault_intervals = _intervals(events, "SEGMENT_FAULT_START", "SEGMENT_FAULT_END", "seg", horizon)
    block_intervals = _intervals(events, "CHUTE_BLOCK_START", "CHUTE_BLOCK_END", "chute", horizon)
    for announce in announcements.values():
        down_segments, down_nodes = _downstream(announce.get("segments", []), nodes, segments, outgoing)
        window = (announce.get("t", 0), announce.get("end", 0))
        for start, end, target, _ in fault_intervals:
            if target in down_segments and start < window[1] and end > window[0]:
                errors.append(f"maintenance interference: fault on {target}")
        for start, end, target, _ in block_intervals:
            if target in down_nodes and start < window[1] and end > window[0]:
                errors.append(f"maintenance interference: chute block on {target}")

    arrivals = [event for event in events if event.get("kind") == "ARRIVAL"]
    item_ids = [event.get("item") for event in arrivals]
    if item_ids != list(range(1, len(arrivals) + 1)):
        errors.append("arrival item ids must be 1..N in event order")
    for event in arrivals:
        if (
            event.get("hazmat")
            and free_flow_transit(
                layout,
                event.get("dock", ""),
                event.get("dest", ""),
                {"hazmat": True, "weight": event.get("weight")},
            )
            is None
        ):
            errors.append(f"item {event.get('item')} has no hazmat-safe path")

    initial_trucks = {
        (truck.get("dest"), truck.get("index")): truck.get("departs_at")
        for truck in scenario.get("trucks", [])
    }
    current = dict(initial_trucks)
    by_dest: dict[str, list[int]] = defaultdict(list)
    for dest, index in current:
        by_dest[dest].append(index)
    for dest, indices in by_dest.items():
        ordered_indices = sorted(indices)
        if ordered_indices != list(range(len(ordered_indices))):
            errors.append(f"truck indices for {dest} must start at 0 and be contiguous")
        departures = [current[(dest, index)] for index in ordered_indices]
        if any(a >= b for a, b in pairwise(departures)):
            errors.append(f"initial truck order for {dest} is not strictly increasing")
    for event in sorted(
        (event for event in events if event.get("kind") == "TRUCK_UPDATE"), key=lambda e: e.get("t", -1)
    ):
        key = (event.get("dest"), event.get("index"))
        old = current.get(key)
        new = event.get("departs_at")
        if old is None:
            errors.append(f"TRUCK_UPDATE references unknown truck {key}")
            continue
        if new <= max(old, event["t"]) or event["t"] > old:
            errors.append(f"TRUCK_UPDATE for {key} may only delay")
            continue
        if old < horizon <= new:
            errors.append(f"TRUCK_UPDATE for {key} crosses the horizon")
        current[key] = new
        ordered = [current[(key[0], i)] for i in sorted(by_dest[key[0]])]
        if any(a >= b for a, b in pairwise(ordered)):
            errors.append(f"TRUCK_UPDATE for {key} breaks truck order")

    eligible_counts = {"EXPRESS": 0, "STANDARD": 0}
    transit_cache = {}
    for event in arrivals:
        departure = current.get((event.get("dest"), event.get("due_truck")))
        if departure is None:
            errors.append(f"item {event.get('item')} references unknown due truck")
            continue
        if departure < horizon:
            if event.get("prio") in eligible_counts:
                eligible_counts[event["prio"]] += 1
            transit_key = (event["dock"], event["dest"], event["hazmat"], event["weight"] == "H")
            if transit_key not in transit_cache:
                transit_cache[transit_key] = free_flow_transit(layout, event["dock"], event["dest"], event)
            transit = transit_cache[transit_key]
            if transit is None or departure < event.get("t", 0) + transit + 120:
                errors.append(f"item {event.get('item')} due departure lacks T_min + 120 slack")
    for priority, count in eligible_counts.items():
        if count < 50:
            errors.append(f"eligible {priority} count {count} is below 50")

    stuck = _intervals(events, "DIVERTER_STUCK_START", "DIVERTER_STUCK_END", "node", horizon)
    for i, first in enumerate(stuck):
        for second in stuck[i + 1 :]:
            if first[2] == second[2] and first[0] < second[1] and second[0] < first[1]:
                errors.append(f"overlapping STUCK events on {first[2]}")

    def inspect(value: Any, path: str = "") -> None:
        if isinstance(value, float):
            errors.append(f"float value at {path or '$'}")
        elif isinstance(value, dict):
            for key, child in value.items():
                lowered = key.lower()
                if not (
                    path == ".provenance"
                    and key == "key_id"
                    and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", str(child))
                ) and ("key" in lowered or "seed" in lowered or "secret" in lowered):
                    errors.append(f"key material field at {path}.{key}")
                inspect(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                inspect(child, f"{path}[{index}]")

    inspect(scenario)
    from .feasibility import feasibility_errors

    if not errors:
        errors.extend(feasibility_errors(scenario))
    return sorted(set(errors))
