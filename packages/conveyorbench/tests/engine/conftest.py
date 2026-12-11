from __future__ import annotations

import copy

import pytest


def make_scenario(*, horizon: int = 8, events: list[dict] | None = None) -> dict:
    """Small valid sorter: one induction, a recirculation merge, diverter and chute."""
    return {
        "format": "fb-scenario/0.1",
        "id": "tiny",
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
        "layout": {
            "nodes": [
                {"id": "IN1", "kind": "INDUCT", "out": "s1", "queue_capacity": 8, "xy": [0, 0]},
                {"id": "M1", "kind": "MERGE", "in": ["sloop", "s1"], "out": "s2", "xy": [1, 0]},
                {
                    "id": "DV1",
                    "kind": "DIVERT",
                    "in": "s2",
                    "exits": ["srec", "schute"],
                    "default_exit": 0,
                    "xy": [2, 0],
                },
                {"id": "P1", "kind": "PASS", "in": "srec", "out": "sloop", "xy": [2, 1]},
                {"id": "C1", "kind": "CHUTE", "in": "schute", "capacity": 4, "dest": "D1", "xy": [3, 0]},
            ],
            "segments": [
                {"id": "s1", "from": "IN1", "to": "M1", "length": 2, "zone": "Z1", "tags": [], "power": 1},
                {"id": "s2", "from": "M1", "to": "DV1", "length": 2, "zone": "Z1", "tags": [], "power": 1},
                {"id": "srec", "from": "DV1", "to": "P1", "length": 1, "zone": "Z1", "tags": [], "power": 1},
                {"id": "sloop", "from": "P1", "to": "M1", "length": 1, "zone": "Z1", "tags": [], "power": 1},
                {
                    "id": "schute",
                    "from": "DV1",
                    "to": "C1",
                    "length": 1,
                    "zone": "Z1",
                    "tags": [],
                    "power": 1,
                },
            ],
            "zones": [{"id": "Z1", "name": "floor", "tags": []}],
        },
        "destinations": [{"id": "D1", "chutes": ["C1"]}],
        "trucks": [
            {"dest": "D1", "index": 0, "departs_at": 5},
            {"dest": "D1", "index": 1, "departs_at": 7},
        ],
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
            "hazmat_per_mille": 0,
            "heavy_per_mille": 0,
            "express_per_mille": 100,
        },
        "events": copy.deepcopy(events or []),
    }


def arrival(item: int, t: int = 0, **overrides: object) -> dict:
    event = {
        "t": t,
        "kind": "ARRIVAL",
        "item": item,
        "dock": "IN1",
        "dest": "D1",
        "prio": "STANDARD",
        "hazmat": False,
        "weight": "L",
        "due_truck": 0,
    }
    event.update(overrides)
    return event


@pytest.fixture
def scenario_dict() -> dict:
    return make_scenario()
