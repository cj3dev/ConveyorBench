"""Cross-vendor round-3 regressions; contract checks precede semantic checks."""

from __future__ import annotations

import copy
import gzip
import sys
import tracemalloc

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.engine import Engine, ReplayWriter, ScenarioError, iter_replay, load_scenario
from conveyorbench.engine.transport import apply_moves, resolve_moves

from conftest import arrival, make_scenario


def engine_with_item():
    engine = Engine(load_scenario(make_scenario(events=[arrival(1)])), controller_seed=1)
    engine.reset()
    return engine


def test_bin_entry_drops_all_routes_before_departure():
    engine = engine_with_item()
    state = engine.state
    state.queues["IN1"].clear()
    state.belts["schute"][0] = 1
    state._obs_items[1]["at"] = {"seg": "schute", "slot": 0}
    state.routes.update({(1, "DV1"): 0, (1, "later"): 1})
    apply_moves(state, resolve_moves(state))
    assert state.bins["C1"] == [1]
    assert state.routes == {}


def test_stuck_crossing_consumes_instruction():
    engine = engine_with_item()
    state = engine.state
    state.queues["IN1"].clear()
    state.belts["s2"][-1] = 1
    state._obs_items[1]["at"] = {"seg": "s2", "slot": 1}
    state.routes[(1, "DV1")] = 0
    state.stuck["DV1"]["F1"] = 1
    moves = resolve_moves(state)
    assert moves.transfers == [(1, "s2", "schute", "DIVERT:STUCK")]
    apply_moves(state, moves)
    assert state.routes == {}


def test_cleared_table_is_absent():
    engine = engine_with_item()
    engine.step([{"op": "set_table", "node": "DV1", "table": {"D1": 1}}])
    engine.step([{"op": "set_table", "node": "DV1", "table": {}}])
    assert engine.state.tables == {}
    assert engine.keyframe_state()["ctrl"]["tables"] == {}


@pytest.mark.parametrize(
    "action,code",
    [
        (None, "E_SCHEMA"),
        ({"op": 1}, "E_SCHEMA"),
        ({"op": "unknown", "node": ""}, "E_UNKNOWN_OP"),
        ({"op": "route", "item": 1, "node": "DV1", "exit": -1}, "E_SCHEMA"),
        ({"op": "set_table", "node": "DV1", "table": {"D1": -1}}, "E_SCHEMA"),
        ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": []}, "E_SCHEMA"),
        ({"op": "merge_policy", "node": "DV1", "policy": "PRIORITY", "order": 5}, "E_SCHEMA"),
        ({"op": "segment", "seg": "", "run": True}, "E_SCHEMA"),
        ({"op": "route", "item": 1, "node": "dv 1", "exit": 0}, "E_SCHEMA"),
        ({"op": "set_table", "node": "IN1", "table": {"D9": 0}}, "E_UNKNOWN_DEST"),
        ({"op": "route", "item": 999, "node": "NOPE", "exit": 0}, "E_UNKNOWN_ITEM"),
        ({"op": "route", "item": 1, "node": "NOPE", "exit": 0}, "E_UNKNOWN_NODE"),
        ({"op": "segment", "seg": "NOPE", "run": True}, "E_UNKNOWN_SEGMENT"),
        ({"op": "set_table", "node": "NOPE", "table": {"D9": 0}}, "E_UNKNOWN_NODE"),
        ({"op": "route", "item": 1, "node": "M1", "exit": 99}, "E_NODE_KIND"),
        ({"op": "route", "item": 1, "node": "DV1", "exit": 2**53 - 1}, "E_EXIT_RANGE"),
        ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "s1"]}, "E_BAD_ORDER"),
        ({"op": "note", "text": "x" * 201}, "E_NOTE_LIMIT"),
        ({"op": "note", "text": "\n"}, "E_SCHEMA"),
        ({"op": "route", "item": 0, "node": "DV1", "exit": 0}, "E_SCHEMA"),
        ({"op": "route", "item": 2**53, "node": "DV1", "exit": 0}, "E_SCHEMA"),
        ({"op": "set_table", "node": "DV1", "table": {"bad\n": 0}}, "E_UNKNOWN_DEST"),
        ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1"]}, "E_SCHEMA"),
        ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "bad\n"]}, "E_SCHEMA"),
        ({"op": "unroute", "item": 1, "node": "DV1", "extra": 1}, "E_SCHEMA"),
    ],
)
def test_action_check_order(action, code):
    engine = engine_with_item()
    obs = engine.step([action])
    assert obs["feedback"][0]["code"] == code


def test_action_count_code_is_uninspected():
    engine = engine_with_item()
    engine.limits["max_actions_per_tick"] = 0
    engine.step([object()])
    assert engine.replay.records[1]["act"]["rej"] == [[0, "E_TOO_MANY_ACTIONS", None]]


@pytest.mark.parametrize("during", ["reset", "step", "closed"])
def test_failed_writer_abort_only_records_status(during, tmp_path, monkeypatch):
    writer = ReplayWriter(tmp_path / "missing" / "run.jsonl" if during == "reset" else tmp_path / "run.jsonl")
    engine = Engine(
        load_scenario(make_scenario(events=[arrival(1), arrival(2, 2)])), controller_seed=1, replay=writer
    )
    if during == "reset":
        operation = engine.reset
    else:
        engine.reset()
        engine.step([])
        engine.step([])
        if during == "closed":
            writer.closed = True
        else:
            original = writer._stream

            class Full:
                def write(self, data):
                    raise OSError(28, "disk full")

                def close(self):
                    original.close()

            writer._stream = Full()
        operation = lambda: engine.step([])
    if during != "closed":
        with pytest.raises(OSError) as error:
            operation()
        assert type(error.value).__name__ == "ReplayWriteError"
        assert engine._broken
    before = copy.deepcopy(engine.state.belts)
    count = writer.record_count
    monkeypatch.setattr(engine, "_recorded_prefix_state", lambda: pytest.fail("rebuilt broken state"))
    engine.abort("EVAL_INFRA_ERROR")
    assert engine.done and engine.status == "EVAL_INFRA_ERROR"
    assert engine.state.belts == before and writer.record_count == count
    if writer._raw is not None:
        writer._raw.close()


@pytest.mark.parametrize("during", ["reset", "step"])
def test_any_exception_leaving_reset_or_step_marks_broken(during, monkeypatch):
    engine = Engine(load_scenario(make_scenario()), controller_seed=1)
    if during == "step":
        engine.reset()
        monkeypatch.setattr(engine, "_net_status_changes", lambda: 1 / 0)
        operation = lambda: engine.step([])
    else:
        monkeypatch.setattr(engine, "_begin_tick", lambda tick: 1 / 0)
        operation = engine.reset
    with pytest.raises(ZeroDivisionError):
        operation()
    assert engine._broken
    engine.abort("EVAL_INFRA_ERROR")
    assert engine.done


def nested_action(levels):
    value = None
    for _ in range(levels - 1):
        value = [value]
    return {"op": "unknown", "junk": value}


@pytest.mark.parametrize("levels,retained", [(64, True), (65, False), (350, False)])
def test_retention_independent_of_stack_depth(levels, retained):
    action = nested_action(levels)

    def invoke(frames):
        if frames:
            return invoke(frames - 1)
        engine = engine_with_item()
        engine.step([action])
        body = engine.replay.records[1]["act"]["rej"][0][2]
        return body is not None

    assert [invoke(n) for n in (0, 100, 300)] == [retained] * 3


@pytest.mark.parametrize("value", [2**53, -(2**53)])
def test_unsafe_integer_anywhere_is_unretained(value):
    engine = engine_with_item()
    engine.step([{"op": "unknown", "junk": [{"nested": value}]}])
    assert engine.replay.records[1]["act"]["rej"][0][2] is None


def test_tick_retention_cap_resets_without_latching_episode(tmp_path):
    action = {"op": "unknown", "junk": ""}
    action["junk"] = "x" * (1024 - len(canonical_json(action)))
    writer = ReplayWriter(tmp_path / "bounded.jsonl")
    engine = Engine(load_scenario(make_scenario()), controller_seed=1, replay=writer)
    engine.reset()
    engine.step([action] * 8191)
    bodies = [body for _, _, body in writer.records[1]["act"]["rej"]]
    assert sum(body is not None for body in bodies) == 2048
    assert engine.state.retained_reject_body_bytes == 2 * 1024 * 1024
    engine.step([action])
    assert writer.records[2]["act"]["rej"][0][2] == action
    engine.abort("CONTROLLER_CRASH")
    assert list(iter_replay(writer.path)) == writer.records


def test_abort_repeated_event_keys_restores_prefix_and_pending_state():
    initial = [{"kind": "SEGMENT_FAULT_START", "t": 0, "event": "F1", "seg": "s1"}]
    pending = [
        {"kind": "SEGMENT_FAULT_END", "t": 1, "event": "F1", "seg": "s1"},
        {"kind": "SEGMENT_FAULT_START", "t": 1, "event": "F1", "seg": "s1"},
        # Two updates in one tick, one per truck: a truck may be updated at most once per tick
        # (spec 03 section 3.5; refused at load, see test_loader_parity.py). The repeated key
        # this test is about is the fault id F1 above, ended and restarted in the same tick.
        {"kind": "TRUCK_UPDATE", "t": 1, "dest": "D1", "index": 0, "departs_at": 7},
        {"kind": "TRUCK_UPDATE", "t": 1, "dest": "D1", "index": 1, "departs_at": 10},
    ]
    raw = make_scenario(events=initial + pending)
    raw["trucks"][1]["departs_at"] = 9
    twice = copy.deepcopy(raw)
    twice["events"].append({"kind": "TRUCK_UPDATE", "t": 1, "dest": "D1", "index": 0, "departs_at": 8})
    with pytest.raises(ScenarioError, match="at most once per tick"):
        load_scenario(twice)
    engine = Engine(load_scenario(raw), controller_seed=1)
    engine.reset()
    engine.step([])
    observed = engine.keyframe_state()
    control_raw = copy.deepcopy(raw)
    control_raw.update(horizon=1, events=initial)
    control = Engine(load_scenario(control_raw), controller_seed=1)
    control.reset()
    control.step([])
    engine.abort("CONTROLLER_CRASH")
    assert engine.keyframe_state() == control.keyframe_state(0)
    assert engine.state.segment_faults["s1"] == {"F1": True}
    assert observed["faults"]["seg"] == {"s1": ["F1"]}
    assert engine.state.trucks[("D1", 0)] == 7


def test_bin_location_cache_is_removed():
    assert not hasattr(engine_with_item().state, "_bin_locations")


@pytest.mark.parametrize("compressed", [False, True])
def test_reader_memory_bounded_on_long_line(compressed, tmp_path):
    path = tmp_path / ("long.gz" if compressed else "long.jsonl")
    opener = gzip.open if compressed else open
    with opener(path, "wb") as handle:
        for _ in range(32):
            handle.write(b"x" * (1024 * 1024))
        handle.write(b"\n")
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="4 MiB"):
            next(iter_replay(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 12 * 1024 * 1024, peak


def test_reader_translates_deep_json_recursion(tmp_path):
    path = tmp_path / "deep.jsonl"
    path.write_text("[" * 10000 + "0" + "]" * 10000 + "\n")
    previous_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(1000)
        with pytest.raises(ValueError, match="invalid JSON on line 1"):
            next(iter_replay(path))
    finally:
        sys.setrecursionlimit(previous_limit)
