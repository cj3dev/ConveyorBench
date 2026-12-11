from __future__ import annotations

from conveyorbench.engine import load_scenario
from conveyorbench.engine.state import EngineState, Item
from conveyorbench.engine.transport import apply_moves, resolve_moves

from conftest import make_scenario


def item(i: int, dest: str = "D1") -> Item:
    return Item(i, dest, "STANDARD", False, "L", 0, 0)


def state() -> EngineState:
    return EngineState(load_scenario(make_scenario()))


def put(st: EngineState, seg: str, slot: int, ident: int) -> None:
    st.items[ident] = item(ident)
    st.belts[seg][slot] = ident


def test_packed_belt_moves_as_block():
    st = state()
    put(st, "s2", 0, 1)
    put(st, "s2", 1, 2)
    moves = resolve_moves(st)
    assert moves.advances == [1]
    assert moves.transfers == [(2, "s2", "srec", "DIVERT:DEFAULT")]
    apply_moves(st, moves)
    assert st.belts["s2"] == [None, 1]
    assert st.belts["srec"] == [2]


def test_blocked_head_stops_followers():
    st = state()
    put(st, "s2", 0, 1)
    put(st, "s2", 1, 2)
    st.ctrl_run["srec"] = False
    assert resolve_moves(st).advances == []


def test_chain_into_vacated_cell():
    raw = make_scenario(horizon=8)
    raw["layout"]["nodes"].insert(
        1, {"id": "IN2", "kind": "INDUCT", "out": "sx", "queue_capacity": 8, "xy": [0, 1]}
    )
    raw["layout"]["segments"].insert(
        1, {"id": "sx", "from": "IN2", "to": "M1", "length": 2, "zone": "Z1", "tags": [], "power": 1}
    )
    raw["layout"]["nodes"][2]["in"] = ["s1", "sx", "sloop"]
    st = EngineState(load_scenario(raw))
    st.items = {1: item(1), 2: item(2)}
    st.queues["IN1"] = [1]
    st.queues["IN2"] = [2]
    expected = [
        ("s1", 0, "sx", 0),
        ("s1", 1, "sx", 1),
        ("s2", 0, "sx", 1),
        ("s2", 1, "s2", 0),
    ]
    for tick, positions in enumerate(expected):
        moves = resolve_moves(st)
        apply_moves(st, moves)
        assert st.belts[positions[0]][positions[1]] == 1, tick
        assert st.belts[positions[2]][positions[3]] == 2, tick
    st.routes[(1, "DV1")] = 1
    apply_moves(st, resolve_moves(st))
    assert st.belts["schute"][0] == 1
    assert st.belts["s2"][1] == 2
    moves = resolve_moves(st)
    apply_moves(st, moves)
    assert moves.bins == [(1, "C1")]
    assert st.belts["srec"][0] == 2


def test_full_loop_rotates():
    st = state()
    for ident, (seg, slot) in enumerate((("s2", 0), ("s2", 1), ("srec", 0), ("sloop", 0)), 1):
        put(st, seg, slot, ident)
    moves = resolve_moves(st)
    assert set(moves.advances) == {1}
    assert {x[0] for x in moves.transfers} == {2, 3, 4}
    apply_moves(st, moves)
    assert all(x is not None for seg in ("s2", "srec", "sloop") for x in st.belts[seg])


def test_round_robin_alternates_and_pointer_moves_only_on_transfer():
    st = state()
    put(st, "s1", 1, 1)
    put(st, "sloop", 0, 2)
    first = resolve_moves(st)
    assert [x[0] for x in first.transfers] == [2]
    apply_moves(st, first)
    assert st.rr["M1"] == 0
    # Block the merge output completely: a full s2 whose head cannot leave (srec stopped).
    st.belts["s2"] = [99, 98]
    st.items[99] = item(99)
    st.items[98] = item(98)
    st.ctrl_run["srec"] = False
    blocked = resolve_moves(st)
    assert blocked.transfers == [] and blocked.rr_updates == {}
    st.belts["s2"] = [None, None]
    st.ctrl_run["srec"] = True
    second = resolve_moves(st)
    assert [x[0] for x in second.transfers] == [1]
    assert second.rr_updates == {"M1": list(st.layout.nodes["M1"]["in"]).index("s1")}


def test_uncontested_merge_transfer_moves_round_robin_pointer():
    # Spec 03 section 3.3: the scan starts after "the last input that actually transferred",
    # contested or not (golden G-020 depends on this).
    st = state()
    put(st, "s1", 1, 1)
    alone = resolve_moves(st)
    assert [x[0] for x in alone.transfers] == [1]
    apply_moves(st, alone)
    m1_inputs = list(st.layout.nodes["M1"]["in"])
    assert st.rr["M1"] == m1_inputs.index("s1")


def test_in_segment_advance_after_merge_does_not_touch_pointer():
    st = state()
    put(st, "s2", 0, 7)
    before = dict(st.rr)
    apply_moves(st, resolve_moves(st))
    assert st.rr == before


def test_priority_order_wins():
    st = state()
    put(st, "s1", 1, 1)
    put(st, "sloop", 0, 2)
    st.merge_policy["M1"] = ("PRIORITY", ("s1", "sloop"))
    assert [x[0] for x in resolve_moves(st).transfers] == [1]


def test_chute_accepts_one_per_tick_and_respects_capacity():
    st = state()
    put(st, "schute", 0, 1)
    moves = resolve_moves(st)
    assert moves.bins == [(1, "C1")]
    apply_moves(st, moves)
    st.layout.nodes["C1"]["capacity"] = 1
    put(st, "schute", 0, 2)
    assert resolve_moves(st).bins == []


def test_blocked_chute_blocks_head():
    st = state()
    put(st, "schute", 0, 1)
    st.chute_blocks["C1"]["B1"] = True
    assert resolve_moves(st).bins == []


def test_nonrunning_segment_freezes_and_refuses_entry():
    st = state()
    put(st, "s2", 0, 1)
    st.ctrl_run["s2"] = False
    assert resolve_moves(st).advances == []
    other = state()
    other.items[2] = item(2)
    other.queues["IN1"] = [2]
    other.ctrl_run["s1"] = False
    assert resolve_moves(other).transfers == []


def test_divert_precedence_stuck_item_table_default():
    st = state()
    put(st, "s2", 1, 1)
    st.routes[(1, "DV1")] = 1
    st.tables["DV1"] = {"D1": 0}
    st.stuck["DV1"]["F1"] = 0
    assert resolve_moves(st).transfers[0][3] == "DIVERT:STUCK"
    st.stuck["DV1"].clear()
    assert resolve_moves(st).transfers[0][3] == "DIVERT:ITEM"
    st.routes.clear()
    assert resolve_moves(st).transfers[0][3] == "DIVERT:TABLE"
    st.tables.clear()
    assert resolve_moves(st).transfers[0][3] == "DIVERT:DEFAULT"


def test_chosen_exit_not_running_waits_no_fallback():
    st = state()
    put(st, "s2", 1, 1)
    st.routes[(1, "DV1")] = 1
    st.ctrl_run["schute"] = False
    assert resolve_moves(st).transfers == []


def test_shuffled_visit_order_identical():
    for seed in range(50):
        st = state()
        put(st, "s2", 0, 1)
        put(st, "s2", 1, 2)
        assert resolve_moves(st, shuffle_seed=seed) == resolve_moves(st)
