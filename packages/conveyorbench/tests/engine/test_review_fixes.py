"""Regression cases for the independent engine review (2026-10-22)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from conveyorbench.canon import canonical_hash, canonical_json, chain_hash
from conveyorbench.engine import Engine, ReplayWriter, load_scenario
from conveyorbench.engine import actions as actions_module
from conveyorbench.engine.observe import observation
from conveyorbench.engine.state import EngineState, Item
from conveyorbench.engine.transport import apply_moves, resolve_moves
from jsonschema import Draft202012Validator

from conftest import arrival, make_scenario

BUNDLE = json.loads((Path(__file__).parents[4] / "schemas/conveyorbench-0.1.schema.json").read_text())
REPLAY_VALIDATOR = Draft202012Validator({"$ref": "#/$defs/ReplayRecord", "$defs": BUNDLE["$defs"]})
MAX_SAFE = 2**53 - 1


def make_engine(**kwargs):
    return Engine(load_scenario(make_scenario(events=[arrival(1)])), controller_seed=1, **kwargs)


def assert_chain(records):
    previous = canonical_hash(records[0])
    for record in records[1:-1]:
        assert record["h"] == chain_hash(previous, {k: v for k, v in record.items() if k != "h"})
        previous = record["h"]
    assert records[-1]["fingerprint"] == previous


@pytest.mark.parametrize("policy", [[], {}, None, True, 1])
def test_c1_merge_policy_wrong_type(policy):
    engine = make_engine()
    engine.reset()
    obs = engine.step([{"op": "merge_policy", "node": "M1", "policy": policy, "order": []}])
    assert obs["feedback"][0]["code"] == "E_SCHEMA"


@pytest.mark.parametrize("order", [None, "s1", ["s1", []], ["s1", False]])
def test_c1_merge_order_wrong_type(order):
    engine = make_engine()
    engine.reset()
    obs = engine.step([{"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": order}])
    assert obs["feedback"][0]["code"] == "E_SCHEMA"


@pytest.mark.parametrize(
    "anchor",
    [{"item": n} for n in (0, -1, MAX_SAFE + 1, True)]
    + [
        {kind: value}
        for kind in ("node", "seg")
        for value in ("", "1bad", "bad id", "é", "\n", "valid\n", "\ud800", "x" * 33, "x" * 500_000)
    ],
    ids=["zero", "negative", "unsafe", "bool"]
    + [
        f"{kind}-{label}"
        for kind in ("node", "seg")
        for label in ("empty", "digit", "space", "unicode", "control", "newline", "surrogate", "long", "huge")
    ],
)
def test_c2_h1_invalid_note_anchors(anchor):
    engine = make_engine()
    engine.reset()
    obs = engine.step([{"op": "note", "text": "hi", "anchor": anchor}])
    assert obs["feedback"][0]["code"] == "E_SCHEMA"
    tick = engine.replay.records[1]
    assert tick["act"]["ok"] == [] and tick["note"] == []
    REPLAY_VALIDATOR.validate(tick)


@pytest.mark.parametrize("kind", ["node", "seg"])
@pytest.mark.parametrize("ident", ["missing", "A", "Z" + "a0_-" * 7 + "xyz"])
def test_note_anchors_are_shape_only(kind, ident):
    engine = make_engine()
    engine.reset()
    action = {"op": "note", "text": "hi", "anchor": {kind: ident}}
    obs = engine.step([action])
    assert obs["feedback"] == []
    tick = engine.replay.records[1]
    assert tick["act"] == {"ok": [[0, action]], "rej": []}
    assert tick["note"] == [["hi", {kind: ident}]]
    REPLAY_VALIDATOR.validate(tick)


def test_action_wire_audit_and_input_snapshot_isolation():
    engine = make_engine()
    engine.reset()
    actions = [
        {"op": "route", "item": 1, "node": "DV1", "exit": 1},
        {"op": "unroute", "item": 1, "node": "DV1"},
        {"op": "set_table", "node": "DV1", "table": {"D1": 0}},
        {"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "sloop"]},
        {"op": "merge_policy", "node": "M1", "policy": "ROUND_ROBIN"},
        {"op": "segment", "seg": "s2", "run": True},
        *[
            {"op": "note", "text": "hi", "anchor": a}
            for a in ({"item": MAX_SAFE}, {"node": "M1"}, {"seg": "s2"})
        ],
    ]
    engine.step(actions)
    tick = engine.replay.records[1]
    assert len(tick["act"]["ok"]) == len(actions)
    REPLAY_VALIDATOR.validate(tick)
    before = copy.deepcopy(tick)
    actions[2]["table"]["D1"] = MAX_SAFE + 1
    actions[-1]["anchor"]["seg"] = "\ud800"
    assert tick == before


def test_h3_excess_actions_are_one_uninspected_rejection(monkeypatch):
    engine = make_engine(limits={"max_actions_per_tick": 2})
    engine.reset()
    excess = {"op": "note", "text": "x" * 500_000}

    def body(action):
        assert action is not excess, "excess action was canonicalized"
        return action

    monkeypatch.setattr(actions_module, "_body", body)
    obs = engine.step([{"op": "note", "text": "a"}] * 2 + [excess] * 20_000)
    assert engine.replay.records[1]["act"]["rej"] == [[2, "E_TOO_MANY_ACTIONS", None]]
    assert len(obs["feedback"]) == 1
    assert "20000" in obs["feedback"][0]["detail"]


def test_nested_rejected_body_is_safe_to_snapshot():
    nested = None
    for _ in range(490):
        nested = [nested]
    engine = make_engine()
    engine.reset()
    obs = engine.step([{"op": "unknown", "junk": nested}])
    assert obs["feedback"][0]["code"] == "E_UNKNOWN_OP"


def test_rejected_body_budget_is_episode_wide_and_stops_at_eight_mib():
    action = {"op": "unknown", "junk": ""}
    action["junk"] = "x" * (1024 - len(canonical_json(action)))
    assert len(canonical_json(action)) == 1024
    engine = make_engine()
    engine.reset()
    for _ in range(3):
        engine.step([action] * 2048)
    engine.step([action] * 2047)
    engine.step([action, action])
    tick = engine.replay.records[5]
    assert tick["act"]["rej"][0][2] == action  # exactly 8 MiB is retained
    assert tick["act"]["rej"][1][2] is None  # the next body would exceed it
    engine.step([{"op": "unknown"}])  # even a smaller later body stays unverifiable
    assert engine.replay.records[6]["act"]["rej"] == [[0, "E_UNKNOWN_OP", None]]
    assert actions_module.RETAINED_REJECT_BODY_BYTES == 8 * 1024 * 1024
    assert engine.state.retained_reject_body_bytes == 8 * 1024 * 1024
    action["junk"] = "changed"
    assert len(engine.replay.records[1]["act"]["rej"][0][2]["junk"]) > 900
    # A fresh episode gets an independent budget.
    fresh = make_engine()
    fresh.reset()
    fresh.step([action])
    assert fresh.replay.records[1]["act"]["rej"][0][2] == action


def test_body_budget_overflow_latches_and_unretained_bodies_spend_nothing(monkeypatch):
    action = {"op": "unknown"}
    size = len(canonical_json(action))
    monkeypatch.setattr(actions_module, "RETAINED_REJECT_BODY_BYTES", 2 * size - 1)
    engine = make_engine()
    engine.reset()
    engine.step([{"op": "unknown", "junk": "x" * 1024}, {"op": "unknown", "float": 0.5}])
    assert engine.state.retained_reject_body_bytes == 0
    engine.step([action, action, {"op": "x"}])
    assert [body for _, _, body in engine.replay.records[2]["act"]["rej"]] == [action, None, None]
    assert engine.state.retained_reject_body_bytes == size


@pytest.mark.parametrize("field", ["item", "exit", "table", "anchor", "junk"])
def test_m3_giant_integers_are_rejected_without_formatting(field):
    giant = 10**5000
    action = {"op": "route", "item": 1, "node": "DV1", "exit": 0}
    if field in ("item", "exit"):
        action[field] = giant
    elif field == "table":
        action = {"op": "set_table", "node": "DV1", "table": {"D1": giant}}
    elif field == "anchor":
        action = {"op": "note", "text": "hi", "anchor": {"item": giant}}
    else:
        action = {"op": "note", "text": "hi", "junk": giant}
    engine = make_engine()
    engine.reset()
    obs = engine.step([action])
    assert obs["feedback"][0]["code"] == "E_SCHEMA"
    assert engine.replay.records[1]["act"]["rej"] == [[0, "E_SCHEMA", None]]


@pytest.mark.parametrize("completed", [0, 1, 60])
def test_h2_abort_uses_only_recorded_phase_one_effects(completed):
    events = [arrival(1, t=0), arrival(2, t=completed)] if completed else [arrival(1)]
    events += [
        {"kind": "SEGMENT_FAULT_START", "t": completed, "event": "F1", "seg": "s2"},
        {
            "kind": "ANNOUNCE_MAINTENANCE",
            "t": completed,
            "event": "A1",
            "segments": ["s1"],
            "start": completed + 1,
            "end": completed + 2,
        },
        {"kind": "LOCKOUT_START", "t": completed, "event": "L1", "segments": ["s1"]},
    ]
    engine = Engine(load_scenario(make_scenario(horizon=65, events=events)), controller_seed=1)
    engine.reset()
    for _ in range(completed):
        engine.step([])
    ticks = [r for r in engine.replay.records if r["type"] == "tick"]
    # Independently reconstruct the recorded prefix by executing only its phase-1 events
    # and accepted actions. Horizon=prefix forces the control engine's final state to
    # precede the unrecorded events; this includes exact belts, pointers and counters.
    expected = None
    if completed:
        prefix = make_scenario(horizon=completed, events=[e for r in ticks for e in r["ev"]])
        control = Engine(load_scenario(prefix), controller_seed=1)
        control.reset()
        for record in ticks:
            control.step([a for _, a in record["act"]["ok"]])
        expected = control.keyframe_state(completed - 1)
    engine.abort("CONTROLLER_CRASH")
    records = engine.replay.records
    footer = records[-1]
    assert footer["ticks"] == completed
    assert footer["engine_metrics"]["arrived"] == (1 if completed else 0)
    assert footer["engine_metrics"]["undelivered"] == (1 if completed else 0)
    frames = [r for r in records if r["type"] == "keyframe"]
    if completed:
        assert frames[-1]["state"] == expected
        assert frames[-1]["state"]["counters"] == {
            k: footer["engine_metrics"][k] for k in expected["counters"]
        }
        assert engine.keyframe_state() == expected
    else:
        assert frames == []
    for record in records:
        REPLAY_VALIDATOR.validate(record)
    assert_chain(records)


def test_abort_prefix_restores_event_ends_refusals_and_truck_updates():
    initial = [
        arrival(1),
        {"kind": "SEGMENT_FAULT_START", "t": 0, "event": "F1", "seg": "s1"},
        {"kind": "DIVERTER_STUCK_START", "t": 0, "event": "S1", "node": "DV1", "exit": 1},
        {"kind": "CHUTE_BLOCK_START", "t": 0, "event": "B1", "chute": "C1"},
        {"kind": "LOCKOUT_START", "t": 0, "event": "L1", "segments": ["s2"]},
        {"kind": "ANNOUNCE_MAINTENANCE", "t": 0, "event": "L1", "segments": ["s2"], "start": 0, "end": 1},
    ]
    pending = [
        {"kind": "SEGMENT_FAULT_END", "t": 1, "event": "F1", "seg": "s1"},
        {"kind": "DIVERTER_STUCK_END", "t": 1, "event": "S1", "node": "DV1"},
        {"kind": "CHUTE_BLOCK_END", "t": 1, "event": "B1", "chute": "C1"},
        {"kind": "LOCKOUT_END", "t": 1, "event": "L1", "segments": ["s2"]},
        {"kind": "SEGMENT_FAULT_START", "t": 1, "event": "F2", "seg": "s1"},
        {"kind": "DIVERTER_STUCK_START", "t": 1, "event": "S2", "node": "DV1", "exit": 0},
        {"kind": "CHUTE_BLOCK_START", "t": 1, "event": "B2", "chute": "C1"},
        {"kind": "LOCKOUT_START", "t": 1, "event": "L2", "segments": ["s2"]},
        {"kind": "ANNOUNCE_MAINTENANCE", "t": 1, "event": "L2", "segments": ["s2"], "start": 1, "end": 4},
        {"kind": "TRUCK_UPDATE", "t": 1, "dest": "D1", "index": 0, "departs_at": 6},
        arrival(2, t=1),
        arrival(3, t=1),
    ]
    raw = make_scenario(events=initial + pending)
    raw["layout"]["nodes"][0]["queue_capacity"] = 1
    engine = Engine(load_scenario(raw), controller_seed=1)
    engine.reset()
    engine.step([])
    control_raw = copy.deepcopy(raw)
    control_raw.update(horizon=1, events=initial)
    control = Engine(load_scenario(control_raw), controller_seed=1)
    control.reset()
    control.step([])
    observed = engine.keyframe_state()
    engine.abort("CONTROLLER_CRASH")
    assert engine.keyframe_state() == control.keyframe_state(0)
    assert engine.summary()["counts"]["arrived"] == 1
    assert engine.summary()["counts"]["refused"] == 0
    # The transient projection is undone; preserve the original abort API's
    # internal observed state, including final outcomes for observed items.
    assert engine.state.counters == observed["counters"]
    assert engine.state.trucks[("D1", 0)] == 6
    assert engine.state.segment_faults["s1"] == {"F2": True}
    assert engine.state.stuck["DV1"] == {"S2": 0}
    assert engine.state.chute_blocks["C1"] == {"B2": True}
    assert engine.state.lockouts["s2"] == {"L2": True}
    assert sorted(engine.state.announcements) == ["L2"]
    assert engine.state.outcomes == {1: "UNDELIVERED", 2: "REFUSED", 3: "REFUSED"}
    assert_chain(engine.replay.records)


def test_observation_feedback_mutation_does_not_rewrite_engine_feedback():
    engine = make_engine()
    engine.reset()
    obs = engine.step([{"op": "unknown"}])
    expected = copy.deepcopy(obs["feedback"])
    obs["feedback"][0]["code"] = "MUTATED"
    obs["feedback"].clear()
    assert observation(engine.state, engine.tick, engine._feedback)["feedback"] == expected


def test_m1_routes_use_constant_cost_location_index_through_bin_departure():
    class CountingList(list):
        scans = 0

        def index(self, *args):
            type(self).scans += len(self)
            return super().index(*args)

    engine = make_engine()
    engine.state.items[2] = Item(2, "D1", "STANDARD", False, "L", 0, 0)
    engine.state.bins["C1"].append(2)
    engine.reset()
    for collection in (engine.state.belts, engine.state.queues, engine.state.bins):
        for ident in collection:
            collection[ident] = CountingList(collection[ident])
    actions = [{"op": "route", "item": i, "node": "DV1", "exit": 1} for i in (1, 2)] * 5000
    act, *_ = actions_module.apply_actions(engine.state, actions, 0, 10000)
    # Item 1 is queued (in the system); item 2 sits in a bin, so it is not (spec 04 section 7.1).
    assert len(act["ok"]) == 5000
    assert {code for _, code, _ in act["rej"]} == {"E_UNKNOWN_ITEM"} and len(act["rej"]) == 5000
    assert CountingList.scans == 0
    assert engine.state.location(2) is None  # bins are outside the active routing index
    while engine.tick < 5:
        engine.step([])
    assert engine.state.location(1) == ("seg", "schute", 0)
    engine.step([])
    assert engine.state.location(1) is None and engine.state.location(2) is None
    assert engine.state.location(999) is None
    assert CountingList.scans == 0


def test_m2_static_info_header_and_announcements_are_isolated():
    event = {"kind": "ANNOUNCE_MAINTENANCE", "t": 0, "event": "A1", "segments": ["s2"], "start": 2, "end": 3}
    engine = Engine(load_scenario(make_scenario(events=[event])), controller_seed=1)
    info = engine.static_info()
    original = copy.deepcopy(info)
    for value in info.values():
        if isinstance(value, (dict, list)):
            value.clear()
    assert engine.static_info() == original
    obs = engine.reset()
    header = copy.deepcopy(engine.replay.records[0])
    obs["announcements"][0]["segments"].clear()
    obs["announcements"][0]["start"] = 999
    again = observation(engine.state, engine.tick, [])
    assert again["announcements"][0]["segments"] == ["s2"]
    assert again["announcements"][0]["start"] == 2
    # A later mutation to the caller-owned Scenario cannot rewrite the hashed header.
    engine.scenario.raw["layout"]["nodes"][0]["xy"][0] = 999
    engine.scenario.objectives["s1_max"] = 99
    assert engine.replay.records[0] == header
    assert engine.replay.previous == canonical_hash(header)


def test_m2_replay_writer_owns_header_snapshot():
    writer = ReplayWriter(None)
    header = {"layout": {"nodes": ["M1"]}}
    writer.write_header(header)
    header["layout"]["nodes"].clear()
    assert writer.previous == canonical_hash(writer.records[0])


@pytest.mark.parametrize("mode", ["empty", "blocked", "cycle"])
def test_l1_transport_chains_exceed_python_recursion_depth(mode):
    raw = make_scenario()
    # 2000-slot segments are legal. Item 1's dependency chain traverses the entire
    # packed segment, exceeding normal Python recursion limits without changing them.
    for seg in raw["layout"]["segments"]:
        if seg["id"] == "s2":
            seg["length"] = 2000
    state = EngineState(load_scenario(raw))
    state.belts["s2"] = list(range(1, 2001))
    state.items = {i: Item(i, "D1", "STANDARD", False, "L", 0, 0) for i in range(1, 2003)}
    if mode == "blocked":
        state.ctrl_run["srec"] = False
    elif mode == "cycle":
        state.belts["srec"] = [2001]
        state.belts["sloop"] = [2002]
    moves = resolve_moves(state)
    assert len(moves.advances) == (0 if mode == "blocked" else 1999)
    assert len(moves.transfers) == {"empty": 1, "blocked": 0, "cycle": 3}[mode]
    assert resolve_moves(state, shuffle_seed=17) == moves
    apply_moves(state, moves)


@pytest.mark.parametrize("op", ["route", "unroute"])
def test_items_in_bins_are_not_in_the_system(op):
    """Spec 04 section 7.1: only queued and on-belt items are in the system (validator agrees)."""
    engine = make_engine()
    engine.state.items[2] = Item(2, "D1", "STANDARD", False, "L", 0, 0)
    engine.state.bins["C1"].append(2)
    engine.reset()
    action = {"op": op, "item": 2, "node": "DV1"} | ({"exit": 1} if op == "route" else {})
    obs = engine.step([action])
    assert [f["code"] for f in obs["feedback"]] == ["E_UNKNOWN_ITEM"]
    assert engine.replay.records[1]["act"] == {"ok": [], "rej": [[0, "E_UNKNOWN_ITEM", action]]}
    # A queued or on-belt item is still in the system.
    assert engine.step([dict(action, item=1)])["feedback"] == []
