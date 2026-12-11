from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import jsonschema
import pytest
from conveyorbench.sdk import Controller, rng
from conveyorbench.sdk.types import Observation, StaticInfo

ROOT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((ROOT / "schemas/conveyorbench-0.1.schema.json").read_text())


def validate(definition: str, value: object) -> None:
    jsonschema.Draft202012Validator({"$ref": f"#/$defs/{definition}", "$defs": SCHEMA["$defs"]}).validate(
        value
    )


def static_wire() -> dict:
    return {
        "horizon": 3,
        "tick_seconds": 1,
        "controller_seed": 42,
        "layout": {
            "nodes": [
                {"id": "IN1", "kind": "INDUCT", "out": "s1", "queue_capacity": 4, "xy": [0, 0]},
                {
                    "id": "DV1",
                    "kind": "DIVERT",
                    "in": "s1",
                    "exits": ["s2", "s3"],
                    "default_exit": 0,
                    "xy": [1, 0],
                },
                {"id": "C1", "kind": "CHUTE", "in": "s2", "capacity": 4, "dest": "D1", "xy": [2, 0]},
                {"id": "C2", "kind": "CHUTE", "in": "s3", "capacity": 4, "dest": "D2", "xy": [2, 1]},
            ],
            "segments": [
                {"id": "s1", "from": "IN1", "to": "DV1", "length": 2, "zone": "Z1", "tags": [], "power": 1},
                {
                    "id": "s2",
                    "from": "DV1",
                    "to": "C1",
                    "length": 1,
                    "zone": "Z1",
                    "tags": [],
                    "power": 1,
                    "path": [[1, 0], [2, 0]],
                },
                {
                    "id": "s3",
                    "from": "DV1",
                    "to": "C2",
                    "length": 1,
                    "zone": "Z1",
                    "tags": ["no_hazmat"],
                    "power": 1,
                },
            ],
            "zones": [{"id": "Z1", "name": "floor", "tags": []}],
        },
        "destinations": [{"id": "D1", "chutes": ["C1"]}, {"id": "D2", "chutes": ["C2"]}],
        "trucks": [{"dest": "D1", "index": 0, "departs_at": 2}],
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
        "limits": {
            "reset_ms": 1000,
            "step_ms": 200,
            "episode_ms": 2000,
            "max_actions_per_tick": 100,
            "memory_mb": 1024,
        },
    }


def observation_wire() -> dict:
    return {
        "tick": 0,
        "items": [
            {
                "id": 1,
                "at": {"seg": "s1", "slot": 1},
                "dest": "D1",
                "prio": "EXPRESS",
                "hazmat": False,
                "weight": "L",
                "arrival": 0,
                "due_truck": 0,
                "due_tick": 2,
            },
            {
                "id": 2,
                "at": {"queue": "IN1", "pos": 0},
                "dest": "D2",
                "prio": "STANDARD",
                "hazmat": True,
                "weight": "H",
                "arrival": 0,
                "due_truck": 0,
                "due_tick": 2,
            },
        ],
        "decisions": [
            {"item": 1, "node": "DV1", "exits": ["s2", "s3"], "pending": {"exit": 0, "source": "DEFAULT"}}
        ],
        "segments": [{"id": "s3", "state": "STOPPED", "ctrl_run": False, "fault": False, "lockout": False}],
        "nodes": [
            {"id": "DV1", "health": "STUCK", "stuck_exit": 1},
            {"id": "M1", "policy": "PRIORITY", "order": ["s1", "s3"]},
        ],
        "chutes": [{"id": "C1", "fill": 0, "capacity": 4, "status": "OK"}],
        "queues": [{"dock": "IN1", "len": 1, "capacity": 4}],
        "trucks": [{"dest": "D1", "index": 0, "departs_at": 2}],
        "announcements": [
            {
                "kind": "MAINTENANCE",
                "event": "EV1",
                "segments": ["s3"],
                "start": 1,
                "end": 2,
                "announced_at": 0,
            }
        ],
        "feedback": [{"tick": 0, "index": 0, "code": "E_EXIT_RANGE", "detail": "bad exit"}],
        "counters": {"arrived": 2, "on_time": 0, "late": 0, "missorted": 0, "refused": 0, "s1": 0, "s2": 0},
    }


def test_static_info_round_trip_and_every_nested_type() -> None:
    wire = static_wire()
    validate("StaticInfo", wire)
    value = StaticInfo.from_wire(wire)
    assert value.to_wire() == wire
    validate("StaticInfo", value.to_wire())

    assert value.layout.successors("DV1") == ["s2", "s3"]
    assert value.layout.segment("s1").id == "s1"
    assert value.layout.node("DV1").kind == "DIVERT"
    assert value.layout.consumer("s1") == "DV1"
    assert value.layout.producer("s1") == "IN1"
    assert value.layout.segments[1].path == ((1, 0), (2, 0))
    with pytest.raises(KeyError):
        value.layout.node("missing")
    with pytest.raises(FrozenInstanceError):
        value.horizon = 4  # type: ignore[misc]
    assert not hasattr(value, "__dict__")


def test_observation_round_trip_and_every_nested_type() -> None:
    wire = observation_wire()
    validate("Observation", wire)
    value = Observation.from_wire(wire)
    assert value.to_wire() == wire
    validate("Observation", value.to_wire())

    assert value.items[0].at.seg == "s1"
    assert value.items[1].at.queue == "IN1"
    assert value.decisions[0].pending == {"exit": 0, "source": "DEFAULT"}
    assert value.nodes[0].stuck_exit == 1
    assert value.nodes[1].order == ("s1", "s3")


def test_controller_defaults_and_rng_are_deterministic() -> None:
    controller = Controller()
    assert controller.reset(StaticInfo.from_wire(static_wire())) is None
    assert controller.step(Observation.from_wire(observation_wire())) == []
    assert [rng(7).randrange(1000) for _ in range(2)] == [331, 331]


def test_unknown_fields_at_every_nested_record_are_ignored():
    def extend(value):
        if isinstance(value, dict):
            return {**{k: extend(v) for k, v in value.items()}, "future_minor_field": True}
        if isinstance(value, list):
            return [extend(v) for v in value]
        return value

    # Dynamic mappings (dest rates, pending, per-class thresholds) are mappings,
    # not dataclass records; their added keys are intentionally retained.
    assert StaticInfo.from_wire(extend(static_wire())).layout.nodes[0].id == "IN1"
    assert Observation.from_wire(extend(observation_wire())).items[0].at.seg == "s1"


def test_documented_public_imports_and_predecessors():
    import conveyorbench
    from conveyorbench.rng import KeyedRng, derive_controller_seed
    from conveyorbench.sdk import Controller, ops
    from conveyorbench.sdk.types import Observation, StaticInfo

    assert Controller().step(Observation.from_wire(observation_wire())) == []
    assert ops.Note("hello").to_wire() == {"op": "note", "text": "hello"}
    assert rng(7).randrange(1000) == 331
    assert KeyedRng and derive_controller_seed and callable(conveyorbench.run)
    layout = StaticInfo.from_wire(static_wire()).layout
    assert layout.predecessors("DV1") == ["s1"]
    assert layout.predecessors("IN1") == []


def test_documented_debug_run(tmp_path):
    import conveyorbench
    from conveyorbench.engine import load_scenario

    scenario = Path(__file__).resolve().parents[4] / "scenarios/golden/G-003-merge-chain.json"
    # Use a real existing golden scenario rather than depending on its filename.
    scenario = next(p for p in scenario.parent.glob("*.json") if not p.name.endswith(".expect.json"))

    class Noop(Controller):
        pass

    with pytest.warns(RuntimeWarning, match="unsafe"):
        result = conveyorbench.run(Noop, scenario)
    assert result.status == "OK"
    assert result.summary["ticks"] == load_scenario(scenario).horizon
