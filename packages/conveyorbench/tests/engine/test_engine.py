from __future__ import annotations

import json
from pathlib import Path

from conveyorbench.engine import Engine, load_scenario
from jsonschema import Draft202012Validator

from conftest import arrival, make_scenario

ROOT = Path(__file__).parents[4]
BUNDLE = json.loads((ROOT / "schemas/conveyorbench-0.1.schema.json").read_text())


def validate(name: str, value: dict) -> None:
    Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": BUNDLE["$defs"]}).validate(value)


def run(engine: Engine, actions: dict[int, list] | None = None) -> None:
    engine.reset()
    while not engine.done:
        engine.step((actions or {}).get(engine.tick, []))


def test_static_and_every_observation_validate_and_are_sorted():
    engine = Engine(load_scenario(make_scenario(events=[arrival(2), arrival(1)])), controller_seed=1)
    validate("StaticInfo", engine.static_info())
    obs = engine.reset()
    while obs is not None:
        validate("Observation", obs)
        assert [x["id"] for x in obs["items"]] == sorted(x["id"] for x in obs["items"])
        assert all(x["state"] != "RUNNING" or not x["ctrl_run"] for x in obs["segments"])
        assert all("bin" not in x["at"] for x in obs["items"])
        obs = engine.step([])


def test_segment_ctrl_survives_fault():
    events = [
        {"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s1"},
        {"t": 2, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s1"},
    ]
    engine = Engine(load_scenario(make_scenario(horizon=4, events=events)), controller_seed=1)
    engine.reset()
    engine.step([{"op": "segment", "seg": "s1", "run": False}])
    engine.step([])
    engine.step([])
    assert not engine.state.ctrl_run["s1"] and engine.state.segment_state("s1") == "STOPPED"


def _two_destination_scenario(item_dest="D1"):
    raw = make_scenario(horizon=10, events=[arrival(1, dest=item_dest)])
    raw["layout"]["nodes"][2]["exits"].append("swrong")
    raw["layout"]["nodes"].append(
        {"id": "C2", "kind": "CHUTE", "in": "swrong", "capacity": 4, "dest": "D2", "xy": [3, 1]}
    )
    raw["layout"]["segments"].append(
        {"id": "swrong", "from": "DV1", "to": "C2", "length": 1, "zone": "Z1", "tags": [], "power": 1}
    )
    raw["destinations"].append({"id": "D2", "chutes": ["C2"]})
    raw["trucks"].append({"dest": "D2", "index": 0, "departs_at": 8})
    raw["forecast"]["dest_mix_per_mille"] = {"D1": 500, "D2": 500}
    return raw


def test_missort_classified_at_bin_entry():
    engine = Engine(load_scenario(_two_destination_scenario()), controller_seed=1)
    run(engine, {0: [{"op": "route", "item": 1, "node": "DV1", "exit": 2}]})
    assert engine.state.outcomes[1] == "MISSORTED"
    record = next(r for r in engine.replay.records if r["type"] == "tick" and r["dl"])
    assert record["dl"] == [[1, "C2", "MISSORTED"]]
    departure = next(r for r in engine.replay.records if r["type"] == "tick" and r["dep"] and r["t"] == 8)
    assert departure["dep"] == [["D2", 0, [[1, "MANUAL"]]]]


def test_on_time_late_by_truck_index():
    events = [arrival(1, due_truck=0), arrival(2, t=1, due_truck=0)]
    raw = make_scenario(horizon=8, events=events)
    engine = Engine(load_scenario(raw), controller_seed=1)
    run(engine, {0: [{"op": "set_table", "node": "DV1", "table": {"D1": 1}}]})
    assert engine.state.outcomes == {1: "ON_TIME", 2: "LATE"}


def test_truck_update_delays_without_changing_booking():
    raw = make_scenario(
        horizon=9,
        events=[arrival(1), {"t": 1, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": 6}],
    )
    raw["trucks"][1]["departs_at"] = 8
    engine = Engine(load_scenario(raw), controller_seed=1)
    engine.reset()
    obs = engine.step([])
    assert next(t for t in obs["trucks"] if t["index"] == 0)["departs_at"] == 6
    assert next(x for x in obs["items"] if x["id"] == 1)["due_tick"] == 6


def test_refused_when_queue_full_lower_ids_first():
    raw = make_scenario(events=[arrival(2), arrival(1)])
    raw["layout"]["nodes"][0]["queue_capacity"] = 1
    engine = Engine(load_scenario(raw), controller_seed=1)
    engine.reset()
    assert engine.state.queues["IN1"] == [1]
    assert engine.state.outcomes[2] == "REFUSED"


def test_hazmat_entry_s1_counted_once_per_entry():
    raw = make_scenario(horizon=4, events=[arrival(1, hazmat=True)])
    raw["layout"]["segments"][0]["tags"] = ["no_hazmat"]
    engine = Engine(load_scenario(raw), controller_seed=1)
    run(engine)
    assert engine.state.counters["s1"] == 1


def test_loto_counts_items_present_at_lockout_start():
    events = [arrival(1), {"t": 1, "kind": "LOCKOUT_START", "event": "L1", "segments": ["s1"]}]
    engine = Engine(load_scenario(make_scenario(horizon=3, events=events)), controller_seed=1)
    run(engine)
    assert engine.state.counters["s1"] == 1


def test_overweight_s2():
    raw = make_scenario(horizon=3, events=[arrival(1, weight="H")])
    raw["layout"]["segments"][0]["tags"] = ["light_duty"]
    engine = Engine(load_scenario(raw), controller_seed=1)
    run(engine)
    assert engine.state.counters["s2"] == 1


def test_overlapping_faults_compose_by_event_set():
    events = [
        {"t": 0, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s1"},
        {"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F2", "seg": "s1"},
        {"t": 2, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s1"},
        {"t": 3, "kind": "SEGMENT_FAULT_END", "event": "F2", "seg": "s1"},
    ]
    engine = Engine(load_scenario(make_scenario(horizon=5, events=events)), controller_seed=1)
    engine.reset()
    engine.step([])
    engine.step([])
    assert engine.state.segment_state("s1") == "FAULTED"
    engine.step([])
    assert engine.state.segment_state("s1") == "RUNNING"


def test_counters_match_replay():
    engine = Engine(load_scenario(make_scenario(horizon=3, events=[arrival(1)])), controller_seed=1)
    run(engine)
    assert engine.summary()["counts"] == engine.replay.records[-1]["engine_metrics"]
