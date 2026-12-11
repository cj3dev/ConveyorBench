from __future__ import annotations

import pytest
from conveyorbench.engine import Engine, load_scenario

from conftest import arrival, make_scenario


@pytest.mark.parametrize(
    ("action", "code"),
    [
        (7, "E_SCHEMA"),
        ({"op": "wat"}, "E_UNKNOWN_OP"),
        ({"op": "route", "item": 999, "node": "DV1", "exit": 0}, "E_UNKNOWN_ITEM"),
        ({"op": "route", "item": 1, "node": "NOPE", "exit": 0}, "E_UNKNOWN_NODE"),
        ({"op": "segment", "seg": "NOPE", "run": True}, "E_UNKNOWN_SEGMENT"),
        ({"op": "set_table", "node": "DV1", "table": {"NOPE": 0}}, "E_UNKNOWN_DEST"),
        ({"op": "route", "item": 1, "node": "M1", "exit": 0}, "E_NODE_KIND"),
        ({"op": "route", "item": 1, "node": "DV1", "exit": 9}, "E_EXIT_RANGE"),
        ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "s1"]}, "E_BAD_ORDER"),
        ({"op": "note", "text": "x" * 201}, "E_NOTE_LIMIT"),
    ],
)
def test_every_action_error_code(action, code):
    engine = Engine(load_scenario(make_scenario(events=[arrival(1)])), controller_seed=1)
    engine.reset()
    obs = engine.step([action])
    assert obs["feedback"][0]["code"] == code


def test_too_many_actions_error():
    engine = Engine(load_scenario(make_scenario()), controller_seed=1, limits={"max_actions_per_tick": 1})
    engine.reset()
    obs = engine.step([{"op": "note", "text": "a"}, {"op": "note", "text": "b"}])
    assert obs["feedback"][0]["code"] == "E_TOO_MANY_ACTIONS"


def test_hostile_action_lists():
    engine = Engine(load_scenario(make_scenario(horizon=3)), controller_seed=1)
    engine.reset()
    hostile = [{"op": "unknown", "junk": [1, [2, {"x": 3.5}]]}] * 20_000
    obs = engine.step(hostile)
    assert obs is not None and not engine.done
    tick = next(r for r in engine.replay.records if r["type"] == "tick")
    assert any(x[1] == "E_TOO_MANY_ACTIONS" for x in tick["act"]["rej"])
    assert all(
        body is None
        or len(__import__("conveyorbench.canon", fromlist=["canonical_json"]).canonical_json(body)) <= 1024
        for _, _, body in tick["act"]["rej"]
    )


def test_route_persists_until_consumed():
    engine = Engine(load_scenario(make_scenario(horizon=8, events=[arrival(1)])), controller_seed=1)
    engine.reset()
    engine.step([{"op": "route", "item": 1, "node": "DV1", "exit": 1}])
    assert (1, "DV1") in engine.state.routes
    while not engine.done and 1 not in engine.state.bins["C1"]:
        engine.step([])
    assert (1, "DV1") not in engine.state.routes


def test_set_table_replaces():
    engine = Engine(load_scenario(make_scenario()), controller_seed=1)
    engine.reset()
    engine.step([{"op": "set_table", "node": "DV1", "table": {"D1": 1}}])
    engine.step([{"op": "set_table", "node": "DV1", "table": {}}])
    assert "DV1" not in engine.state.tables
