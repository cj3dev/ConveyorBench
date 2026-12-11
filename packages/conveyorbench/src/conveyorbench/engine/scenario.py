from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from conveyorbench.canon import canonical_hash

from .errors import ScenarioError
from .layout import Layout, build_layout


@dataclass(frozen=True)
class Scenario:
    raw: dict
    sha256: str
    id: str
    horizon: int
    layout: Layout
    events_by_tick: dict[int, tuple[dict, ...]]
    trucks: tuple[tuple[str, int, int], ...]
    objectives: dict
    forecast: dict
    destinations: dict[str, tuple[str, ...]]


_EVENT_KINDS = frozenset(
    {
        "ARRIVAL",
        "DIVERTER_STUCK_START",
        "DIVERTER_STUCK_END",
        "SEGMENT_FAULT_START",
        "SEGMENT_FAULT_END",
        "CHUTE_BLOCK_START",
        "CHUTE_BLOCK_END",
        "ANNOUNCE_MAINTENANCE",
        "LOCKOUT_START",
        "LOCKOUT_END",
        "TRUCK_UPDATE",
    }
)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _event_target(event: dict) -> str:
    """Target id for the phase-1 tie-break (spec 03 section 3.2).

    The event's node, segment or chute; the destination for a truck update; for an event that names a list
    of segments, the smallest segment id. The validator states the same rule in its own words
    (cb_validator.rules.event_target); tests/engine/test_loader_parity.py feeds both.
    """
    for key in ("node", "seg", "chute", "dest"):
        if key in event:
            return str(event[key])
    segments = event.get("segments")
    if isinstance(segments, list) and segments:
        return min(str(seg) for seg in segments)
    return ""


def _event_key(event: dict) -> tuple:
    kind = event["kind"]
    if kind.endswith("_END"):
        phase = 0
    elif kind.endswith("_START"):
        phase = 1
    elif kind == "TRUCK_UPDATE":
        phase = 2
    elif kind == "ANNOUNCE_MAINTENANCE":
        phase = 3
    else:
        phase = 4
    arrival = event.get("item", -1) if kind == "ARRIVAL" else -1
    # A truck update has no event id: after its destination it orders by truck index.
    index = event["index"] if kind == "TRUCK_UPDATE" else -1
    return (event["t"], phase, arrival, _event_target(event), index, str(event.get("event", "")))


def _check_event_shapes(events: object, horizon: object) -> None:
    """What the canonical sort itself relies on, checked before sorting so a malformed file is a
    ScenarioError and never a TypeError from comparing unlike values."""
    if not _is_int(horizon) or horizon < 1:
        raise ScenarioError("scenario horizon must be a positive integer")
    if not isinstance(events, list):
        raise ScenarioError("scenario events must be an array")
    for event in events:
        if not isinstance(event, dict):
            raise ScenarioError("malformed event: not an object")
        kind = event.get("kind")
        if not isinstance(kind, str) or kind not in _EVENT_KINDS:
            raise ScenarioError(f"unknown event kind {kind}")
        tick = event.get("t")
        if not _is_int(tick) or not 0 <= tick < horizon:
            raise ScenarioError("event tick is outside the horizon")
        if kind == "ARRIVAL" and not _is_int(event.get("item")):
            raise ScenarioError("malformed ARRIVAL: item must be an integer")
        if kind == "TRUCK_UPDATE" and not (
            _is_int(event.get("index"))
            and event["index"] >= 0
            and _is_int(event.get("departs_at"))
            and event["departs_at"] >= 0
        ):
            raise ScenarioError("malformed TRUCK_UPDATE: index and departs_at must be non-negative integers")


def _is_per_mille(value: object) -> bool:
    return _is_int(value) and 0 <= value <= 1000


def _check_objectives(objectives: object) -> None:
    """Schema `Objectives`: exact keys, per-mille integers, s1_max fixed at 0 (as the validator checks)."""
    keys = {"on_time_min_per_mille", "missort_max_per_mille", "refused_max_per_mille", "s1_max"}
    if not isinstance(objectives, dict) or set(objectives) != keys:
        raise ScenarioError("scenario objectives must have exactly " + ", ".join(sorted(keys)))
    on_time = objectives["on_time_min_per_mille"]
    if (
        not isinstance(on_time, dict)
        or set(on_time) != {"EXPRESS", "STANDARD"}
        or not all(_is_per_mille(value) for value in on_time.values())
    ):
        raise ScenarioError(
            "scenario objectives: on_time_min_per_mille must hold EXPRESS and STANDARD per-mille integers"
        )
    for key in ("missort_max_per_mille", "refused_max_per_mille"):
        if not _is_per_mille(objectives[key]):
            raise ScenarioError(f"scenario objectives: {key} must be a per-mille integer")
    if not _is_int(objectives["s1_max"]) or objectives["s1_max"] != 0:
        raise ScenarioError("scenario objectives: s1_max must be 0")


def load_scenario(src: str | os.PathLike[str] | dict) -> Scenario:
    if isinstance(src, dict):
        raw = src
    elif isinstance(src, os.PathLike):
        raw = json.loads(Path(src).read_text(encoding="utf-8"))
    elif isinstance(src, str):
        stripped = src.lstrip()
        raw = (
            json.loads(src) if stripped.startswith("{") else json.loads(Path(src).read_text(encoding="utf-8"))
        )
    else:
        raise ScenarioError("scenario source must be a dict, JSON string or path")
    if not isinstance(raw, dict):
        raise ScenarioError("scenario must be an object")
    try:
        horizon = raw["horizon"]
        layout = build_layout(raw["layout"], raw["destinations"])
    except (KeyError, TypeError) as exc:
        raise ScenarioError(f"malformed scenario: {exc}") from exc
    _check_objectives(raw.get("objectives"))
    destinations = {d["id"]: tuple(sorted(d["chutes"])) for d in raw["destinations"]}
    trucks = tuple(sorted((x["dest"], x["index"], x["departs_at"]) for x in raw.get("trucks", [])))
    _validate_trucks(trucks, horizon, destinations)
    _check_event_shapes(raw.get("events", []), horizon)
    events = sorted(raw.get("events", []), key=_event_key)
    _validate_events(events, horizon, layout, destinations, trucks)
    by_tick: dict[int, list[dict]] = defaultdict(list)
    for event in events:
        by_tick[event["t"]].append(event)
    return Scenario(
        raw=raw,
        sha256=canonical_hash(raw),
        id=raw["id"],
        horizon=horizon,
        layout=layout,
        events_by_tick={tick: tuple(values) for tick, values in sorted(by_tick.items())},
        trucks=trucks,
        objectives=raw["objectives"],
        forecast=raw["forecast"],
        destinations=destinations,
    )


def _validate_trucks(trucks: tuple[tuple[str, int, int], ...], horizon: int, destinations: dict) -> None:
    grouped: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for dest, index, tick in trucks:
        if (
            dest not in destinations
            or not isinstance(index, int)
            or isinstance(index, bool)
            or not isinstance(tick, int)
            or isinstance(tick, bool)
            or tick < 0
        ):
            raise ScenarioError("TRUCK_UPDATE invariant: invalid initial truck schedule")
        grouped[dest].append((index, tick))
    for dest, values in grouped.items():
        if [i for i, _ in values] != list(range(len(values))) or any(
            a[1] >= b[1] for a, b in pairwise(values)
        ):
            raise ScenarioError(f"TRUCK_UPDATE order invariant: invalid schedule for {dest}")


def _validate_events(
    events: list[dict], horizon: int, layout: Layout, destinations: dict, trucks: tuple
) -> None:
    schedule = {(d, i): t for d, i, t in trucks}
    stuck: dict[str, str] = {}
    allowed = _EVENT_KINDS
    item_ids: set[int] = set()
    updated: set[tuple[int, str, int]] = set()
    for event in events:
        kind = event.get("kind")
        if kind not in allowed:
            raise ScenarioError(f"unknown event kind {kind}")
        tick = event.get("t")
        if not isinstance(tick, int) or isinstance(tick, bool) or not 0 <= tick < horizon:
            raise ScenarioError("event tick is outside the horizon")
        refs: list[tuple[str, str, dict]] = []
        if "seg" in event:
            refs.append(("seg", event["seg"], layout.segments))
        if "segments" in event:
            refs.extend(("seg", seg, layout.segments) for seg in event["segments"])
        if "node" in event:
            refs.append(("node", event["node"], layout.nodes))
        if "chute" in event:
            refs.append(("chute", event["chute"], layout.nodes))
        if "dock" in event:
            refs.append(("dock", event["dock"], layout.nodes))
        if "dest" in event:
            refs.append(("dest", event["dest"], destinations))
        for label, target, known in refs:
            if target not in known:
                raise ScenarioError(f"event unknown id: {label} {target}")
        if kind == "ARRIVAL":
            item = event.get("item")
            if type(item) is not int or item < 1 or item in item_ids:
                raise ScenarioError(f"duplicate arrival item id {item}")
            if layout.nodes[event["dock"]]["kind"] != "INDUCT":
                raise ScenarioError("event unknown id: arrival dock is not INDUCT")
            if (event["dest"], event.get("due_truck")) not in schedule:
                raise ScenarioError("event unknown id: arrival due_truck does not exist")
            item_ids.add(item)
        elif kind == "DIVERTER_STUCK_START":
            node = event["node"]
            if layout.nodes[node]["kind"] != "DIVERT" or not 0 <= event.get("exit", -1) < len(
                layout.nodes[node]["exits"]
            ):
                raise ScenarioError("event unknown id or exit: invalid DIVERTER_STUCK")
            if node in stuck:
                raise ScenarioError(f"overlapping DIVERTER_STUCK events on {node}")
            stuck[node] = event["event"]
        elif kind == "DIVERTER_STUCK_END":
            node = event["node"]
            if stuck.get(node) != event.get("event"):
                raise ScenarioError(f"DIVERTER_STUCK end without matching start on {node}")
            del stuck[node]
        elif kind == "TRUCK_UPDATE":
            key = (event["dest"], event["index"])
            if key not in schedule:
                raise ScenarioError("TRUCK_UPDATE references an unknown truck")
            new_tick = event["departs_at"]
            old_tick = schedule[key]
            # Spec 03 section 3.5. One update per truck per tick: two would make the result depend on
            # their order, which the canonical order does not define.
            if (tick, *key) in updated:
                raise ScenarioError("TRUCK_UPDATE: a truck may be updated at most once per tick")
            updated.add((tick, *key))
            # The truck left in phase 6 of tick old_tick, so an update dated later has nothing to move.
            # An update in the departure tick itself is in time: phase 1 precedes phase 6.
            if tick > old_tick:
                raise ScenarioError("TRUCK_UPDATE is dated after the truck has departed")
            if new_tick <= old_tick or ((old_tick < horizon) != (new_tick < horizon)):
                raise ScenarioError("TRUCK_UPDATE must delay without crossing the horizon")
            candidate = dict(schedule)
            candidate[key] = new_tick
            ordered = sorted((i, t) for (d, i), t in candidate.items() if d == key[0])
            if any(a[1] >= b[1] for a, b in pairwise(ordered)):
                raise ScenarioError("TRUCK_UPDATE order must remain strictly increasing")
            schedule = candidate
        elif (
            kind in {"CHUTE_BLOCK_START", "CHUTE_BLOCK_END"}
            and layout.nodes[event["chute"]]["kind"] != "CHUTE"
        ):
            raise ScenarioError("event unknown id: chute block target is not CHUTE")
        elif kind == "ANNOUNCE_MAINTENANCE":
            if not event["t"] <= event.get("start", -1) < event.get("end", -1):
                raise ScenarioError("maintenance announcement has invalid start/end")
