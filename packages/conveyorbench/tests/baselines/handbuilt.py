"""Small hand-built scenarios for the baseline tests (plain dicts, valid for the engine and the schema).

The 24 dev scenarios show whether a baseline works at scale. These show *why*: each layout is small
enough to check by hand, and nothing here comes from a controller or from the generator, so a test
built on them cannot inherit a mistake from the code it checks.

``express_scenario`` is a one-destination sorter with two shortcuts, each carrying exactly one
restriction, and a recirculation loop. Nodes in flow order::

    IN1 -> M0 -> DV1 -> MX1 -> DV2 -> MX2 -> DV3 -> C1 (destination D1)

    DV1 to MX1:  exit 0 = s_a (3 slots, free)      exit 1 = s_hz (1 slot, tagged no_hazmat)
    DV2 to MX2:  exit 0 = s_c (3 slots, free)      exit 1 = s_ld (1 slot, tagged light_duty)
    DV3:         exit 0 = s_loop (back to M0 through P1 and s_back: the recirculation loop)
                 exit 1 = s_chute (into C1)

Every diverter's exit 0 is its default exit, as in the generated layouts. Which exit each kind
of parcel must take (the whole point of the layout):

=============  =====================  =====================  ==========
parcel         DV1 (exit 0 / exit 1)  DV2 (exit 0 / exit 1)  DV3
=============  =====================  =====================  ==========
ordinary       1 (s_hz, shortcut)     1 (s_ld, shortcut)     1 (chute)
hazmat         0 (s_a, main line)     1 (s_ld is allowed)    1
heavy (H)      1 (s_hz is allowed)    0 (s_c, main line)     1
hazmat+heavy   0                      0                      1
=============  =====================  =====================  ==========

Cost in slots from the dock's segment to the chute: ordinary 7, hazmat 9, heavy 9, both 11.

``gate_scenario`` is the opposite case: the only way to the one destination is through a segment
that hazmat parcels may not enter, so no path is safe for every parcel class. Nodes in flow order::

    IN1 -> M0 -> DV1 -> DV2 -> C1 (destination D1)

    DV1:  exit 0 = s_l1 (loop, default)    exit 1 = s_mid (on to DV2)
    DV2:  exit 0 = s_l2 (loop, default)    exit 1 = s_gate (1 slot, tagged no_hazmat, into C1)
    both loops meet at ML and return to M0 through s_back (the recirculation loop)
"""

from __future__ import annotations

import json

import jsonschema

from .helpers import ROOT

# The two segment tags, spelled as in the schema's ``Tag`` enum (spec 03 section 3.7).
NO_HAZMAT = "no_hazmat"
LIGHT_DUTY = "light_duty"


def arrival(
    item: int,
    t: int = 0,
    *,
    dest: str = "D1",
    hazmat: bool = False,
    weight: str = "L",
    prio: str = "STANDARD",
    dock: str = "IN1",
    due_truck: int = 0,
) -> dict:
    return {
        "t": t,
        "kind": "ARRIVAL",
        "item": item,
        "dock": dock,
        "dest": dest,
        "prio": prio,
        "hazmat": hazmat,
        "weight": weight,
        "due_truck": due_truck,
    }


def mixed_arrivals() -> list[dict]:
    """One parcel of each kind, spaced far enough apart that they never meet.

    Item 1 is hazmat (arrives at tick 0), item 2 is ordinary (10), item 3 is heavy (20) and
    item 4 is both (30). All go to D1.
    """
    return [
        arrival(1, 0, hazmat=True),
        arrival(2, 10),
        arrival(3, 20, weight="H"),
        arrival(4, 30, hazmat=True, weight="H"),
    ]


def stuck(node: str, exit_index: int, start: int, end: int, event: str = "Stuck1") -> list[dict]:
    """A diverter stuck on one exit during ``[start, end)``."""
    return [
        {"t": start, "kind": "DIVERTER_STUCK_START", "event": event, "node": node, "exit": exit_index},
        {"t": end, "kind": "DIVERTER_STUCK_END", "event": event, "node": node},
    ]


def lockout(segments: list[str], announced: int, start: int, end: int, event: str = "Maint1") -> list[dict]:
    """A maintenance window on ``segments`` during ``[start, end)``, announced at tick ``announced``."""
    return [
        {
            "t": announced,
            "kind": "ANNOUNCE_MAINTENANCE",
            "event": event,
            "segments": segments,
            "start": start,
            "end": end,
        },
        {"t": start, "kind": "LOCKOUT_START", "event": event, "segments": segments},
        {"t": end, "kind": "LOCKOUT_END", "event": event, "segments": segments},
    ]


def _segment(seg_id: str, src: str, dst: str, length: int, *, zone: str = "Z1", tags=()) -> dict:
    return {
        "id": seg_id,
        "from": src,
        "to": dst,
        "length": length,
        "zone": zone,
        "tags": list(tags),
        "power": 1000,
    }


def express_scenario(
    events=(),
    *,
    horizon: int = 80,
    truck_departs_at: int = 70,
    diverters: tuple[str, str, str] = ("DV1", "DV2", "DV3"),
) -> dict:
    """The express layout described in the module docstring.

    ``diverters`` names the three diverters in the order a parcel meets them. Passing
    ``("DV3", "DV2", "DV1")`` numbers them against the flow, which makes the first diverter on
    the line the last one in sorted order (the order the baselines install tables in).
    """
    first, second, third = diverters
    nodes = [
        {"id": "IN1", "kind": "INDUCT", "out": "s_in", "queue_capacity": 8, "xy": [0, 2]},
        {"id": "M0", "kind": "MERGE", "in": ["s_in", "s_back"], "out": "s_m0", "xy": [2, 2]},
        {
            "id": first,
            "kind": "DIVERT",
            "in": "s_m0",
            "exits": ["s_a", "s_hz"],
            "default_exit": 0,
            "xy": [4, 2],
        },
        {"id": "MX1", "kind": "MERGE", "in": ["s_a", "s_hz"], "out": "s_b", "xy": [8, 2]},
        {
            "id": second,
            "kind": "DIVERT",
            "in": "s_b",
            "exits": ["s_c", "s_ld"],
            "default_exit": 0,
            "xy": [9, 2],
        },
        {"id": "MX2", "kind": "MERGE", "in": ["s_c", "s_ld"], "out": "s_d", "xy": [13, 2]},
        {
            "id": third,
            "kind": "DIVERT",
            "in": "s_d",
            "exits": ["s_loop", "s_chute"],
            "default_exit": 0,
            "xy": [14, 2],
        },
        {"id": "P1", "kind": "PASS", "in": "s_loop", "out": "s_back", "xy": [14, 5]},
        {"id": "C1", "kind": "CHUTE", "in": "s_chute", "capacity": 10, "dest": "D1", "xy": [16, 2]},
    ]
    segments = [
        _segment("s_in", "IN1", "M0", 1),
        _segment("s_m0", "M0", first, 1),
        _segment("s_a", first, "MX1", 3),
        _segment("s_hz", first, "MX1", 1, zone="ZH", tags=[NO_HAZMAT]),
        _segment("s_b", "MX1", second, 1),
        _segment("s_c", second, "MX2", 3),
        _segment("s_ld", second, "MX2", 1, zone="ZL", tags=[LIGHT_DUTY]),
        _segment("s_d", "MX2", third, 1),
        _segment("s_loop", third, "P1", 1),
        _segment("s_back", "P1", "M0", 1),
        _segment("s_chute", third, "C1", 1),
    ]
    zones = [
        {"id": "Z1", "name": "Sort floor", "tags": []},
        {"id": "ZH", "name": "Staff canteen bridge", "tags": [NO_HAZMAT]},
        {"id": "ZL", "name": "Light duty conveyor", "tags": [LIGHT_DUTY]},
    ]
    return _single_destination_scenario(
        "hb-express", nodes, segments, zones, events, horizon=horizon, truck_departs_at=truck_departs_at
    )


def gate_scenario(events=(), *, horizon: int = 80, truck_departs_at: int = 70) -> dict:
    """The gate layout described in the module docstring: D1 is only reachable through ``s_gate``.

    Every path to the chute crosses the one segment tagged ``no_hazmat``, so a hazmat parcel has no
    safe way to D1 and can only be kept on the loop, while an ordinary parcel can be delivered. Both
    diverters have the loop as their default exit (exit 0), as in the generated layouts.
    """
    nodes = [
        {"id": "IN1", "kind": "INDUCT", "out": "s_in", "queue_capacity": 8, "xy": [0, 2]},
        {"id": "M0", "kind": "MERGE", "in": ["s_in", "s_back"], "out": "s_m0", "xy": [2, 2]},
        {
            "id": "DV1",
            "kind": "DIVERT",
            "in": "s_m0",
            "exits": ["s_l1", "s_mid"],
            "default_exit": 0,
            "xy": [4, 2],
        },
        {
            "id": "DV2",
            "kind": "DIVERT",
            "in": "s_mid",
            "exits": ["s_l2", "s_gate"],
            "default_exit": 0,
            "xy": [6, 2],
        },
        {"id": "ML", "kind": "MERGE", "in": ["s_l1", "s_l2"], "out": "s_back", "xy": [5, 5]},
        {"id": "C1", "kind": "CHUTE", "in": "s_gate", "capacity": 10, "dest": "D1", "xy": [9, 2]},
    ]
    segments = [
        _segment("s_in", "IN1", "M0", 1),
        _segment("s_m0", "M0", "DV1", 1),
        _segment("s_l1", "DV1", "ML", 1),
        _segment("s_mid", "DV1", "DV2", 1),
        _segment("s_l2", "DV2", "ML", 1),
        _segment("s_gate", "DV2", "C1", 1, zone="ZH", tags=[NO_HAZMAT]),
        _segment("s_back", "ML", "M0", 1),
    ]
    zones = [
        {"id": "Z1", "name": "Sort floor", "tags": []},
        {"id": "ZH", "name": "Staff canteen bridge", "tags": [NO_HAZMAT]},
    ]
    return _single_destination_scenario(
        "hb-gate", nodes, segments, zones, events, horizon=horizon, truck_departs_at=truck_departs_at
    )


def _single_destination_scenario(
    scenario_id: str, nodes, segments, zones, events, *, horizon: int, truck_departs_at: int
) -> dict:
    """The scenario envelope shared by the hand-built layouts: one dock IN1, one destination D1 at C1."""
    return {
        "format": "fb-scenario/0.1",
        "id": scenario_id,
        "task": "sorthub",
        "rules_version": "0.1.0",
        "provenance": {
            "generator": "tests",
            "family": "NOMINAL",
            "split": "golden",
            "tier": "T1",
            "key_id": "public",
            "index": 0,
            "params": {},
        },
        "horizon": horizon,
        "layout": {"nodes": nodes, "segments": segments, "zones": zones},
        "destinations": [{"id": "D1", "chutes": ["C1"]}],
        "trucks": [{"dest": "D1", "index": 0, "departs_at": truck_departs_at}],
        "objectives": {
            "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
            "missort_max_per_mille": 5,
            "refused_max_per_mille": 10,
            "s1_max": 0,
        },
        "forecast": {
            "family": "NOMINAL",
            "base_rate_per_dock_per_1000_ticks": {"IN1": 100},
            "dest_mix_per_mille": {"D1": 1000},
            "hazmat_per_mille": 100,
            "heavy_per_mille": 100,
            "express_per_mille": 100,
        },
        "events": sorted(events, key=lambda event: event["t"]),
    }


def validate_against_schema(scenario: dict) -> None:
    """Raise if ``scenario`` is not a schema-valid ``Scenario`` (the public file format)."""
    bundle = json.loads((ROOT / "schemas" / "conveyorbench-0.1.schema.json").read_text())
    validator = jsonschema.Draft202012Validator({"$ref": "#/$defs/Scenario", "$defs": bundle["$defs"]})
    validator.validate(scenario)
