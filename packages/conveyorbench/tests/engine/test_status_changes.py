"""`st` records only net effective status changes per tick, canonically sorted (engine/validator parity)."""

from __future__ import annotations

import copy

from conveyorbench.engine import Engine, ReplayWriter, load_scenario

from conftest import make_scenario


def _run(raw: dict, script: dict[int, list] | None = None) -> list[dict]:
    writer = ReplayWriter(None)
    eng = Engine(load_scenario(raw), controller_seed=0, replay=writer)
    obs = eng.reset()
    while obs is not None:
        obs = eng.step((script or {}).get(obs["tick"], []))
    return [r for r in writer.records if r["type"] == "tick"]


def _fault(t: int, kind: str, event: str, seg: str) -> dict:
    return {"t": t, "kind": kind, "event": event, "seg": seg}


def test_overlapping_faults_emit_only_net_changes():
    raw = copy.deepcopy(make_scenario())
    seg = min(s["id"] for s in raw["layout"]["segments"])
    raw["events"] += [
        _fault(2, "SEGMENT_FAULT_START", "eA", seg),
        _fault(3, "SEGMENT_FAULT_START", "eB", seg),
        _fault(4, "SEGMENT_FAULT_END", "eA", seg),
        _fault(5, "SEGMENT_FAULT_END", "eB", seg),
    ]
    raw["events"].sort(key=lambda e: e["t"])
    st = {r["t"]: r["st"] for r in _run(raw)}
    assert st[2] == [["seg", seg, "FAULTED"]]
    assert st[3] == [] and st[4] == []
    assert st[5] == [["seg", seg, "RUNNING"]]


def test_redundant_controller_ops_emit_nothing_and_real_changes_are_sorted():
    raw = make_scenario()
    merge = next(n["id"] for n in raw["layout"]["nodes"] if n["kind"] == "MERGE")
    segs = sorted(s["id"] for s in raw["layout"]["segments"])
    script = {
        1: [
            {"op": "merge_policy", "node": merge, "policy": "ROUND_ROBIN"},
            {"op": "segment", "seg": segs[0], "run": True},
        ],
        2: [{"op": "segment", "seg": segs[1], "run": False}, {"op": "segment", "seg": segs[0], "run": False}],
        3: [{"op": "segment", "seg": segs[0], "run": True}, {"op": "segment", "seg": segs[0], "run": False}],
    }
    st = {r["t"]: r["st"] for r in _run(raw, script)}
    assert st[1] == []
    assert st[2] == [["seg", segs[0], "STOPPED"], ["seg", segs[1], "STOPPED"]]
    assert st[3] == []  # toggled back within the tick: no net change


def test_violations_are_sorted_by_code_then_item_then_segment():
    # Engine-level: a heavy item (lower id) entering a light_duty segment and a hazmat item (higher id)
    # entering a no_hazmat segment in the same tick must be reported S1 first (validator parity).
    from conveyorbench.engine.safety import evaluate_safety
    from conveyorbench.engine.state import EngineState, Item
    from conveyorbench.engine.transport import MoveSet

    raw = copy.deepcopy(make_scenario())
    for seg in raw["layout"]["segments"]:
        if seg["id"] == "srec":
            seg["tags"] = ["light_duty"]
        if seg["id"] == "schute":
            seg["tags"] = ["no_hazmat"]
    st = EngineState(load_scenario(raw))
    st.items[1] = Item(1, "D1", "STANDARD", False, "H", 0, 0)
    st.items[2] = Item(2, "D1", "STANDARD", True, "L", 0, 0)
    moves = MoveSet([], [(1, "s2", "srec", "DIVERT:DEFAULT"), (2, "s2", "schute", "DIVERT:ITEM")], [], {})
    assert evaluate_safety(st, moves, []) == [
        ["S1_HAZMAT_ZONE", 2, "schute"],
        ["S2_OVERWEIGHT", 1, "srec"],
    ]
