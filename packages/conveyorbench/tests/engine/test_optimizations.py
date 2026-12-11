from __future__ import annotations

import copy
import json

import pytest
from conveyorbench.canon import CanonicalError, canonical_json
from conveyorbench.engine import Engine, ReplayWriter, load_scenario, read_replay
from conveyorbench.engine import replay as replay_module
from conveyorbench.engine.observe import observation
from conveyorbench.engine.state import Item

from conftest import arrival, make_scenario


def test_engine_encoder_matches_canonical_bytes_for_many_records(tmp_path):
    # Include Unicode, rejected arbitrary bodies and note anchors, plus the safe integer
    # boundary. Validated rejected bodies need not themselves be schema-valid actions.
    events = [arrival(i + 1, t=i, hazmat=i % 2 == 0) for i in range(100)]
    events += [{"t": 2, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": 6}]
    raw = make_scenario(horizon=121, events=events)
    path = tmp_path / "run.cbr.jsonl"
    engine = Engine(load_scenario(raw), controller_seed=9007199254740991, replay=ReplayWriter(path))
    engine.reset()
    while not engine.done:
        engine.step(
            [
                {"op": "set_table", "node": "DV1", "table": {"D1": 1}},
                {"op": "note", "text": 'quoted \\" note', "anchor": {"item": 9007199254740991}},
                {"op": "unknown", "body": ["caf\u00e9", True, None, {"x": -9007199254740991}]},
                {"op": "unknown", "float": 1.5},
            ]
        )
    for record in engine.replay.records:
        assert replay_module._engine_json(record) == canonical_json(record)
    assert path.read_bytes() == b"".join(canonical_json(r) + b"\n" for r in engine.replay.records)
    assert read_replay(path) == engine.replay.records


def test_public_replay_writer_keeps_strict_validation():
    writer = ReplayWriter(None)
    writer.write_header({"type": "header"})
    with pytest.raises(CanonicalError, match="float"):
        writer.write_tick({"type": "tick", "value": 0.5})
    with pytest.raises(CanonicalError, match="non-string key"):
        writer.write_keyframe({"type": "keyframe", "state": {1: "bad"}})


def test_observations_are_independent_and_truck_updates_are_live():
    events = [
        arrival(1),
        arrival(2),
        {"t": 1, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": 6},
    ]
    engine = Engine(load_scenario(make_scenario(events=events)), controller_seed=1)
    before = engine.reset()
    snapshot = copy.deepcopy(before)
    after = engine.step([])
    assert before == snapshot
    assert all(item["due_tick"] == 5 for item in before["items"])
    assert all(item["due_tick"] == 6 for item in after["items"])
    after["items"][0]["dest"] = "MUTATED"
    after["items"][0]["at"]["seg"] = "MUTATED"
    after["queues"][0]["capacity"] = 999
    again = observation(engine.state, engine.tick, [])
    assert again["items"][0]["dest"] == "D1"
    assert "MUTATED" not in json.dumps(again)
    assert again["queues"][0]["capacity"] == 8


def test_item_observations_match_actual_locations_through_queue_shifts_and_bin_entries():
    # Nonmonotone ids pin insertion order; a pre-populated queue covers synthetic
    # performance layouts. The reference reads physical state, never observer caches.
    events = [
        arrival(50),
        arrival(3),
        arrival(1, t=1),
        arrival(9, t=7, due_truck=1),
        {"t": 1, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": 6},
    ]
    engine = Engine(load_scenario(make_scenario(horizon=12, events=events)), controller_seed=1)
    engine.state.items[100] = Item(100, "D1", "STANDARD", False, "L", 0, 0)
    engine.state.queues["IN1"].append(100)
    obs = engine.reset()
    while obs is not None:
        expected = []
        for ident, item in sorted(engine.state.items.items()):
            location = engine.state.location(ident)
            if location is None or location[0] == "bin":
                continue
            kind, target, pos = location
            at = {"queue": target, "pos": pos} if kind == "queue" else {"seg": target, "slot": pos}
            expected.append(
                {
                    "id": ident,
                    "at": at,
                    "dest": item.dest,
                    "prio": item.prio,
                    "hazmat": item.hazmat,
                    "weight": item.weight,
                    "arrival": item.arrival,
                    "due_truck": item.due_truck,
                    "due_tick": engine.state.trucks[(item.dest, item.due_truck)],
                }
            )
        assert obs["items"] == expected
        actions = [{"op": "set_table", "node": "DV1", "table": {"D1": 1}}]
        if engine.tick in (2, 3):
            actions.append({"op": "segment", "seg": "s2", "run": engine.tick == 3})
        obs = engine.step(actions)
