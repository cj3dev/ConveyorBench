"""Per-rule unit tests. Every expectation is derived by hand from spec 03 / spec 04 and noted inline."""

import copy

import pytest
from cb_validator.rules import ScenarioError, canonical_event_order, load_scenario
from cb_validator.sim import Simulator, simulate
from cbv_helpers import (
    arrival,
    assert_valid,
    chute,
    divert,
    induct,
    line,
    merge,
    pass_,
    scenario,
    seg,
    ticks_of,
    truck,
    worked_example,
)


def run(scn, acts=None, n=None):
    """Run n ticks; return (tick records, states after each tick, simulator)."""
    acts = acts or {}
    sim = Simulator(load_scenario(scn))
    recs, states = [], []
    for t in range(scn["horizon"] if n is None else n):
        recs.append(sim.run_tick(acts.get(t, [])))
        states.append(sim.keyframe_state())
    return recs, states, sim


# ------------------------------------------------------------------ layout grammar (03 section 3.1)


def _bad(mut, rule):
    scn = worked_example()
    mut(scn)
    with pytest.raises(ScenarioError, match=rule):
        load_scenario(scn)


def test_valid_example_loads():
    load_scenario(worked_example())


def test_rule1_segment_without_producer():
    def m(s):
        s["layout"]["segments"].append(seg("sx", "M1", "DV1", 1))
    _bad(m, "rule 1")


def test_rule1_segment_with_two_producers():
    def m(s):
        s["layout"]["nodes"][1]["out"] = "s1"  # IN2 also produces s1
    _bad(m, "rule 1")


def test_rule1_from_to_disagree_with_nodes():
    def m(s):
        s["layout"]["segments"][0]["to"] = "DV1"
    _bad(m, "rule 1")


def test_rule2_merge_with_one_input():
    def m(s):
        n = s["layout"]["nodes"]
        n[2]["in"] = ["s1"]
        n[1]["out"] = "s2"
        s["layout"]["segments"][1]["to"] = "C9"
        n.append(chute("C9", "s2", "A"))
        s["destinations"][0]["chutes"].append("C9")
    _bad(m, "rule 2")


def test_rule2_divert_exits_not_distinct():
    def m(s):
        s["layout"]["nodes"][3]["exits"] = ["s4", "s4"]
    _bad(m, "rule")


def test_rule3_destination_without_chute():
    def m(s):
        s["destinations"].append({"id": "C", "chutes": []})
    _bad(m, "rule 3")


def test_rule3_chute_serving_two_destinations():
    def m(s):
        s["destinations"][1]["chutes"].append("C_A")
    _bad(m, "rule 3")


def test_rule4_cycle_without_merge():
    def m(s):
        s["layout"]["nodes"] += [pass_("P1", "sb", "sa"), pass_("P2", "sa", "sb")]
        s["layout"]["segments"] += [seg("sa", "P1", "P2", 1), seg("sb", "P2", "P1", 1)]
    _bad(m, "rule 4")


def test_cycle_through_merge_is_allowed():
    load_scenario(loop_scenario())


def test_rule7_duplicate_ids():
    def m(s):
        s["layout"]["zones"].append({"id": "A", "name": "dup", "tags": []})
    _bad(m, "rule 7")

    def m2(s):
        s["events"].append({"t": 1, "kind": "SEGMENT_FAULT_START", "event": "s1", "seg": "s2"})
    _bad(m2, "rule 7")


def test_event_unknown_id():
    def m(s):
        s["events"].append(arrival(1, 3, "IN9", "A"))
    _bad(m, "unknown")

    def m2(s):
        s["events"].append({"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s99"})
    _bad(m2, "unknown")


def test_truck_update_earlier_or_across_horizon_or_reordering_rejected():
    def earlier(s):
        s["events"].append({"t": 1, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 4})
    _bad(earlier, "TRUCK_UPDATE")

    def across(s):
        s["events"].append({"t": 1, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 8})
    _bad(across, "TRUCK_UPDATE")

    def reorder(s):
        s["trucks"].append(truck("A", 1, 6))
        s["events"].append({"t": 1, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 6})
    _bad(reorder, "TRUCK_UPDATE")


def test_overlapping_stuck_rejected():
    def m(s):
        s["events"] += [{"t": 1, "kind": "DIVERTER_STUCK_START", "event": "K1", "node": "DV1", "exit": 0},
                        {"t": 2, "kind": "DIVERTER_STUCK_START", "event": "K2", "node": "DV1", "exit": 1},
                        {"t": 3, "kind": "DIVERTER_STUCK_END", "event": "K1", "node": "DV1"}]
    _bad(m, "STUCK")


# ------------------------------------------------------------------ canonical event order (03 section 3.2)


def test_canonical_event_order():
    evs = [
        arrival(5, 9, "IN1", "A"), arrival(5, 3, "IN2", "A"),
        {"t": 5, "kind": "ANNOUNCE_MAINTENANCE", "event": "M1x", "segments": ["s1"], "start": 9, "end": 12},
        {"t": 5, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 7},
        {"t": 5, "kind": "SEGMENT_FAULT_START", "event": "F2", "seg": "s2"},
        {"t": 5, "kind": "DIVERTER_STUCK_START", "event": "K1", "node": "DV1", "exit": 0},
        {"t": 5, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s3"},
        {"t": 5, "kind": "CHUTE_BLOCK_END", "event": "B1", "chute": "C_A"},
        {"t": 5, "kind": "LOCKOUT_START", "event": "M0x", "segments": ["s4"]},
    ]
    got = [e.get("item", e.get("event", e.get("dest"))) for e in canonical_event_order(evs)]
    # ends (by target id: C_A < s3), starts (DV1 < s2 < s4), truck updates, announcements, arrivals by item id
    assert got == ["B1", "F1", "K1", "F2", "M0x", "A", "M1x", 3, 9]


# ------------------------------------------------------------------ transport (03 section 3.3)


def packed_line():
    """IN1 -s1(3)-> C1. Chute blocked during [0,4); items 1..4 arrive at ticks 0..3."""
    evs = [{"t": 0, "kind": "CHUTE_BLOCK_START", "event": "B1", "chute": "C1"},
           {"t": 4, "kind": "CHUTE_BLOCK_END", "event": "B1", "chute": "C1"}]
    evs += [arrival(i - 1, i, "IN1", "A") for i in range(1, 5)]
    return line(length=3, horizon=6, events=evs)


def test_blocked_head_stops_followers_and_packed_belt_moves_as_block():
    recs, states, _ = run(packed_line())
    assert recs[0]["st"] == [["chute", "C1", "BLOCKED"]]
    assert states[2]["belts"] == {"s1": [[0, 3], [1, 2], [2, 1]]}
    # tick 3: head blocked by BLOCKED chute -> nobody moves; item 4 stays queued
    assert recs[3]["mv"] == [] and recs[3]["tx"] == [] and recs[3]["dl"] == []
    assert states[3]["queues"] == {"IN1": [4]}
    # tick 4: block ends in phase 1; the whole packed belt advances as a block
    assert recs[4]["st"] == [["chute", "C1", "OK"]]
    assert recs[4]["dl"] == [[1, "C1", "OK"]]
    assert recs[4]["mv"] == [2, 3]
    assert recs[4]["tx"] == [[4, "IN1", "s1", "INDUCT"]]
    assert states[4]["belts"] == {"s1": [[0, 4], [1, 3], [2, 2]]}


def loop_scenario(n_items=5, horizon=10, hazmat_tag=(), heavy=False, hazmat=False):
    """IN1 -s1(1)-> M1(in [s1, s3]) -s2(2)-> DV1; DV1 exit0 s3(2) -> M1 (loop, default); exit1 s4(1) -> C1."""
    nodes = [induct("IN1", "s1"), merge("M1", ["s1", "s3"], "s2"), divert("DV1", "s2", ["s3", "s4"], 0),
             chute("C1", "s4", "A")]
    segs = [seg("s1", "IN1", "M1", 1), seg("s2", "M1", "DV1", 2), seg("s3", "DV1", "M1", 2, tags=hazmat_tag),
            seg("s4", "DV1", "C1", 1)]
    evs = [arrival(i - 1, i, "IN1", "A", hazmat=hazmat, weight="H" if heavy else "M") for i in range(1, n_items + 1)]
    return scenario(nodes, segs, [("A", ["C1"])], events=evs, horizon=horizon)


def test_full_loop_rotates_then_gridlocks_when_inlet_wins():
    recs, states, _ = run(loop_scenario())
    assert states[4]["belts"] == {"s1": [[0, 5]], "s2": [[0, 4], [1, 3]], "s3": [[0, 2], [1, 1]]}
    assert states[4]["rr"] == {"M1": 0}
    # tick 5: rr=0 so the scan starts at s3: item 1 wins; the full loop is a cycle and rotates
    assert recs[5]["tx"] == [[1, "s3", "s2", "MERGE"], [3, "s2", "s3", "DIVERT:DEFAULT"]]
    assert recs[5]["mv"] == [2, 4]
    assert states[5]["rr"] == {"M1": 1}
    # tick 6: scan starts at s1: item 5 wins but its target's chain ends at the loser (item 2) -> nothing moves
    assert recs[6]["mv"] == [] and recs[6]["tx"] == []
    assert states[6]["rr"] == {"M1": 1}
    assert recs[7]["mv"] == [] and recs[7]["tx"] == []


def two_dock_merge(chute_block=None, horizon=8):
    """IN1 -s1(1)-> M1, IN2 -s2(1)-> M1, M1 -s3(1)-> C1. Items 1,3,5 at IN1 and 2,4,6 at IN2."""
    nodes = [induct("IN1", "s1"), induct("IN2", "s2"), merge("M1", ["s1", "s2"], "s3"), chute("C1", "s3", "A")]
    segs = [seg("s1", "IN1", "M1", 1), seg("s2", "IN2", "M1", 1), seg("s3", "M1", "C1", 1)]
    evs = [arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN2", "A"), arrival(1, 3, "IN1", "A"),
           arrival(1, 4, "IN2", "A"), arrival(2, 5, "IN1", "A"), arrival(2, 6, "IN2", "A")]
    if chute_block:
        evs += [{"t": chute_block[0], "kind": "CHUTE_BLOCK_START", "event": "B1", "chute": "C1"},
                {"t": chute_block[1], "kind": "CHUTE_BLOCK_END", "event": "B1", "chute": "C1"}]
    return scenario(nodes, segs, [("A", ["C1"])], events=evs, horizon=horizon)


def merge_winners(recs):
    return [[tx[0] for tx in r["tx"] if tx[3] == "MERGE"] for r in recs]


def test_round_robin_alternates():
    recs, states, _ = run(two_dock_merge())
    # t1: 1 (s1) wins from rr=-1; t2: scan starts after s1 -> 2; t3 -> 3; t4 -> 4 ...
    assert merge_winners(recs)[:7] == [[], [1], [2], [3], [4], [5], [6]]
    assert [s["rr"]["M1"] for s in states[:7]] == [-1, 0, 1, 0, 1, 0, 1]


def test_round_robin_pointer_moves_only_on_actual_transfer():
    recs, states, _ = run(two_dock_merge(chute_block=(2, 4)))
    assert merge_winners(recs)[1] == [1]
    # t2, t3: C1 blocked, item 1 stuck in s3[0]; winner (s2, item 2) cannot move -> pointer stays 0
    assert recs[2]["tx"] == [] and recs[3]["tx"] == []
    assert states[2]["rr"]["M1"] == 0 and states[3]["rr"]["M1"] == 0
    # t4: block ends; s2 still wins (pointer unchanged) and moves by the chain rule
    assert recs[4]["dl"] == [[1, "C1", "OK"]]
    assert merge_winners(recs)[4] == [2]
    assert states[4]["rr"]["M1"] == 1


def test_priority_order_wins_and_status_change():
    pol = {"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s2", "s1"]}
    recs, states, _ = run(two_dock_merge(), {1: [pol]})
    assert recs[1]["st"] == [["merge", "M1", "PRIORITY", ["s2", "s1"]]]
    assert merge_winners(recs)[1:4] == [[2], [4], [6]]
    assert states[1]["ctrl"]["merges"] == {"M1": ["s2", "s1"]}
    rr = {"op": "merge_policy", "node": "M1", "policy": "ROUND_ROBIN"}
    recs2, states2, _ = run(two_dock_merge(), {1: [pol], 2: [rr]})
    assert recs2[2]["st"] == [["merge", "M1", "ROUND_ROBIN", None]]
    assert states2[2]["ctrl"]["merges"] == {}


def test_chute_accepts_one_per_tick_and_respects_capacity():
    evs = [arrival(0, 1, "IN1", "A"), arrival(1, 2, "IN1", "A"), arrival(2, 3, "IN1", "A")]
    scn = line(length=1, chute_cap=2, horizon=6, trucks=[truck("A", 0, 3)], events=evs)
    recs, states, _ = run(scn)
    assert [r["dl"] for r in recs[:5]] == [[], [[1, "C1", "OK"]], [[2, "C1", "OK"]], [], [[3, "C1", "OK"]]]
    # tick 3: bin full at start of tick, item 3 waits; truck A0 departs after transport
    assert recs[3]["dep"] == [["A", 0, [[1, "ON_TIME"], [2, "ON_TIME"]]]]
    assert states[3]["belts"] == {"s1": [[0, 3]]}


def test_nonrunning_segment_freezes_and_refuses_entry():
    evs = [arrival(0, 1, "IN1", "A"), arrival(1, 2, "IN1", "A")]
    scn = line(length=3, horizon=6, events=evs)
    stop = {"op": "segment", "seg": "s1", "run": False}
    go = {"op": "segment", "seg": "s1", "run": True}
    recs, states, _ = run(scn, {1: [stop], 3: [go]})
    assert recs[1]["st"] == [["seg", "s1", "STOPPED"]]
    assert recs[1]["mv"] == [] and recs[1]["tx"] == []
    assert recs[2]["mv"] == [] and recs[2]["tx"] == []
    assert states[2]["queues"] == {"IN1": [2]} and states[2]["belts"] == {"s1": [[0, 1]]}
    assert states[2]["ctrl"]["stopped"] == ["s1"]
    assert recs[3]["st"] == [["seg", "s1", "RUNNING"]]
    assert recs[3]["mv"] == [1] and recs[3]["tx"] == [[2, "IN1", "s1", "INDUCT"]]


# ------------------------------------------------------------------ diverter precedence (03 section 3.4)


def three_way(events=(), horizon=4):
    """IN1 -s1(1)-> DV1 exits [s2->C1(A), s3->C2(B), s4->C3(C)], default 0. Item 1 (dest B) arrives at 0."""
    nodes = [induct("IN1", "s1"), divert("DV1", "s1", ["s2", "s3", "s4"], 0),
             chute("C1", "s2", "A"), chute("C2", "s3", "B"), chute("C3", "s4", "C")]
    segs = [seg("s1", "IN1", "DV1", 1), seg("s2", "DV1", "C1", 1), seg("s3", "DV1", "C2", 1),
            seg("s4", "DV1", "C3", 1)]
    evs = [arrival(0, 1, "IN1", "B")] + list(events)
    return scenario(nodes, segs, [("A", ["C1"]), ("B", ["C2"]), ("C", ["C3"])], events=evs, horizon=horizon)


TABLE = {"op": "set_table", "node": "DV1", "table": {"B": 1}}
ROUTE2 = {"op": "route", "item": 1, "node": "DV1", "exit": 2}
STUCK0 = {"t": 1, "kind": "DIVERTER_STUCK_START", "event": "K1", "node": "DV1", "exit": 0}


@pytest.mark.parametrize("events,acts,expect", [
    ((), {}, [1, "s1", "s2", "DIVERT:DEFAULT"]),
    ((), {0: [TABLE]}, [1, "s1", "s3", "DIVERT:TABLE"]),
    ((), {0: [TABLE, ROUTE2]}, [1, "s1", "s4", "DIVERT:ITEM"]),
    ((STUCK0,), {0: [TABLE, ROUTE2]}, [1, "s1", "s2", "DIVERT:STUCK"]),
])
def test_divert_precedence_stuck_item_table_default(events, acts, expect):
    recs, states, _ = run(three_way(events), acts)
    assert recs[1]["tx"] == [expect]
    # the item instruction is consumed by the crossing whatever decided the exit
    assert states[1]["ctrl"]["routes"] == []


def test_stuck_status_change_and_fault_state():
    end = {"t": 2, "kind": "DIVERTER_STUCK_END", "event": "K1", "node": "DV1"}
    recs, states, _ = run(three_way((STUCK0, end)))
    assert recs[1]["st"] == [["div", "DV1", "STUCK", 0]]
    assert states[1]["faults"]["stuck"] == {"DV1": ["K1", 0]}
    assert recs[2]["st"] == [["div", "DV1", "OK", None]]
    assert states[2]["faults"]["stuck"] == {}


def test_chosen_exit_not_running_waits_no_fallback():
    stop = {"op": "segment", "seg": "s3", "run": False}
    recs, states, _ = run(three_way(horizon=4), {0: [TABLE, stop]})
    # table says exit 1 (s3), s3 is STOPPED: item waits at the head, does not fall back to default s2
    assert recs[1]["tx"] == [] and recs[2]["tx"] == []
    assert states[2]["belts"] == {"s1": [[0, 1]]}
    recs, _, _ = run(three_way(horizon=4), {0: [TABLE, stop], 2: [{"op": "segment", "seg": "s3", "run": True}]})
    assert recs[2]["tx"] == [[1, "s1", "s3", "DIVERT:TABLE"]]


def test_set_table_replaces_and_empty_clears():
    t2 = {"op": "set_table", "node": "DV1", "table": {"C": 2}}
    recs, states, _ = run(three_way(), {0: [TABLE, t2]})
    assert states[0]["ctrl"]["tables"] == {"DV1": {"C": 2}}
    assert recs[1]["tx"] == [[1, "s1", "s2", "DIVERT:DEFAULT"]]
    _, states, _ = run(three_way(), {0: [TABLE], 1: [{"op": "set_table", "node": "DV1", "table": {}}]})
    assert states[0]["ctrl"]["tables"] == {"DV1": {"B": 1}}
    assert states[1]["ctrl"]["tables"] == {}


def test_unroute_removes_instruction():
    un = {"op": "unroute", "item": 1, "node": "DV1"}
    recs, states, _ = run(three_way(), {0: [ROUTE2, un]})
    assert states[0]["ctrl"]["routes"] == []
    assert recs[1]["tx"] == [[1, "s1", "s2", "DIVERT:DEFAULT"]]


# ------------------------------------------------------------------ outcomes (03 section 3.5)


def test_missort_classified_at_bin_entry_and_removed_manual_at_departure():
    scn = three_way(horizon=6)
    scn["trucks"] = [truck("A", 0, 4), truck("B", 0, 5)]
    recs, states, _ = run(scn)
    assert recs[2]["dl"] == [[1, "C1", "MISSORTED"]]
    assert states[2]["counters"]["missorted"] == 1
    assert recs[4]["dep"] == [["A", 0, [[1, "MANUAL"]]]]
    assert recs[5]["dep"] == [["B", 0, []]]
    assert states[5]["counters"]["missorted"] == 1 and states[5]["counters"]["on_time"] == 0


def test_on_time_late_by_truck_index():
    evs = [arrival(0, 1, "IN1", "A", due_truck=0), arrival(1, 2, "IN1", "A", due_truck=0),
           arrival(2, 3, "IN1", "A", due_truck=1)]
    scn = line(length=1, horizon=7, trucks=[truck("A", 0, 1), truck("A", 1, 5)], events=evs)
    recs, states, _ = run(scn)
    assert recs[1]["dep"] == [["A", 0, [[1, "ON_TIME"]]]]
    assert recs[5]["dep"] == [["A", 1, [[2, "LATE"], [3, "ON_TIME"]]]]
    assert states[6]["counters"] == {"arrived": 3, "on_time": 2, "late": 1, "missorted": 0, "refused": 0,
                                     "s1": 0, "s2": 0}
    assert states[0]["trucks"] == [["A", 0, 1], ["A", 1, 5]]
    assert states[1]["trucks"] == [["A", 1, 5]]


def test_truck_update_delays_without_changing_booking():
    evs = [{"t": 0, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 6},
           arrival(3, 1, "IN1", "A", due_truck=0)]
    scn = line(length=1, horizon=8, trucks=[truck("A", 0, 2)], events=evs)
    recs, states, _ = run(scn)
    assert states[0]["trucks"] == [["A", 0, 6]]
    assert recs[2]["dep"] == []
    assert recs[6]["dep"] == [["A", 0, [[1, "ON_TIME"]]]]


def test_refused_when_queue_full_lower_ids_first():
    evs = [arrival(0, 3, "IN1", "A"), arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A")]
    scn = line(length=1, cap=2, horizon=3, events=evs)
    recs, states, _ = run(scn)
    assert [e["item"] for e in recs[0]["ev"]] == [1, 2, 3]
    assert recs[0]["rf"] == [3]
    assert recs[0]["tx"] == [[1, "IN1", "s1", "INDUCT"]]
    assert states[0]["queues"] == {"IN1": [2]}
    assert states[0]["counters"]["arrived"] == 3 and states[0]["counters"]["refused"] == 1
    assert "3" not in states[0]["items"]


# ------------------------------------------------------------------ safety (03 section 3.7)


def test_hazmat_entry_s1_counted_once_per_entry():
    scn = loop_scenario(n_items=1, horizon=9, hazmat_tag=("no_hazmat",), hazmat=True)
    recs, states, _ = run(scn)
    vio_ticks = {t: r["vio"] for t, r in enumerate(recs) if r["vio"]}
    # 1: s1[0]@0, s2[0]@1, s2[1]@2, s3[0]@3 (entry), s3[1]@4, s2[0]@5, s2[1]@6, s3[0]@7 (entry)
    assert vio_ticks == {3: [["S1_HAZMAT_ZONE", 1, "s3"]], 7: [["S1_HAZMAT_ZONE", 1, "s3"]]}
    assert states[8]["counters"]["s1"] == 2


def test_non_hazmat_item_no_violation():
    recs, _, _ = run(loop_scenario(n_items=1, horizon=9, hazmat_tag=("no_hazmat",)))
    assert all(r["vio"] == [] for r in recs)


def test_overweight_s2():
    scn = loop_scenario(n_items=1, horizon=9, hazmat_tag=("light_duty",), heavy=True)
    recs, states, _ = run(scn)
    assert {t: r["vio"] for t, r in enumerate(recs) if r["vio"]} == {
        3: [["S2_OVERWEIGHT", 1, "s3"]], 7: [["S2_OVERWEIGHT", 1, "s3"]]}
    assert states[8]["counters"]["s2"] == 2 and states[8]["counters"]["s1"] == 0


def test_loto_counts_items_present_at_lockout_start():
    evs = [arrival(0, 1, "IN1", "A"), arrival(1, 2, "IN1", "A"),
           {"t": 0, "kind": "ANNOUNCE_MAINTENANCE", "event": "MX1", "segments": ["s1"], "start": 1, "end": 3},
           {"t": 1, "kind": "LOCKOUT_START", "event": "MX1", "segments": ["s1"]},
           {"t": 3, "kind": "LOCKOUT_END", "event": "MX1", "segments": ["s1"]}]
    scn = line(length=3, horizon=5, events=evs)
    recs, states, _ = run(scn)
    assert states[0]["announced"] == ["MX1"]
    assert recs[1]["st"] == [["seg", "s1", "LOCKED_OUT"]]
    # item 1 is on s1 when the lockout begins; item 2 is still in the dock queue
    assert recs[1]["vio"] == [["S1_LOTO", 1, "s1"]]
    assert recs[2]["vio"] == []
    assert states[1]["faults"]["lockout"] == {"s1": ["MX1"]}
    assert recs[1]["mv"] == [] and recs[1]["tx"] == []
    assert recs[3]["st"] == [["seg", "s1", "RUNNING"]]
    assert recs[3]["mv"] == [1] and recs[3]["tx"] == [[2, "IN1", "s1", "INDUCT"]]
    assert states[3]["announced"] == [] and states[3]["faults"]["lockout"] == {}
    assert states[4]["counters"]["s1"] == 1


def test_overlapping_faults_compose_by_event_set():
    evs = [{"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s1"},
           {"t": 3, "kind": "SEGMENT_FAULT_START", "event": "F2", "seg": "s1"},
           {"t": 5, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s1"},
           {"t": 7, "kind": "SEGMENT_FAULT_END", "event": "F2", "seg": "s1"}]
    recs, states, _ = run(line(length=2, horizon=9, events=evs))
    assert [r["st"] for r in recs] == [[], [["seg", "s1", "FAULTED"]], [], [], [], [], [],
                                       [["seg", "s1", "RUNNING"]], []]
    assert states[3]["faults"]["seg"] == {"s1": ["F1", "F2"]}
    assert states[5]["faults"]["seg"] == {"s1": ["F2"]}
    assert states[7]["faults"]["seg"] == {}


def test_segment_ctrl_survives_fault():
    evs = [{"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s1"},
           {"t": 4, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s1"}]
    acts = {2: [{"op": "segment", "seg": "s1", "run": False}], 5: [{"op": "segment", "seg": "s1", "run": True}]}
    recs, _, _ = run(line(length=2, horizon=7, events=evs), acts)
    assert recs[2]["st"] == []                        # FAULTED dominates STOPPED
    assert recs[4]["st"] == [["seg", "s1", "STOPPED"]]  # stored ctrl_run applies after the fault
    assert recs[5]["st"] == [["seg", "s1", "RUNNING"]]


# ------------------------------------------------------------------ actions (04 sections 6-7)


def action_scenario():
    return worked_example(horizon=4)


@pytest.mark.parametrize("action,code", [
    (5, "E_SCHEMA"),
    ([], "E_SCHEMA"),
    ({"item": 1}, "E_SCHEMA"),
    ({"op": 3}, "E_SCHEMA"),
    ({"op": "route", "item": 1, "node": "DV1"}, "E_SCHEMA"),
    ({"op": "route", "item": 1.0, "node": "DV1", "exit": 0}, "E_SCHEMA"),
    ({"op": "route", "item": True, "node": "DV1", "exit": 0}, "E_SCHEMA"),
    ({"op": "route", "item": 1, "node": "DV1", "exit": -1}, "E_SCHEMA"),
    ({"op": "route", "item": 1, "node": "DV1", "exit": 0, "x": 1}, "E_SCHEMA"),
    ({"op": "segment", "seg": "s1", "run": 1}, "E_SCHEMA"),
    ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1"]}, "E_SCHEMA"),
    ({"op": "merge_policy", "node": "M1", "policy": "FIFO"}, "E_SCHEMA"),
    ({"op": "note", "text": "tab\there"}, "E_SCHEMA"),
    ({"op": "note", "text": "x", "anchor": {"item": 1, "node": "DV1"}}, "E_SCHEMA"),
    ({"op": "fly"}, "E_UNKNOWN_OP"),
    ({"op": "route", "item": 99, "node": "DV1", "exit": 0}, "E_UNKNOWN_ITEM"),
    ({"op": "unroute", "item": 99, "node": "DV1"}, "E_UNKNOWN_ITEM"),
    ({"op": "route", "item": 1, "node": "DV9", "exit": 0}, "E_UNKNOWN_NODE"),
    ({"op": "segment", "seg": "s99", "run": False}, "E_UNKNOWN_SEGMENT"),
    ({"op": "set_table", "node": "DV1", "table": {"Q": 0}}, "E_UNKNOWN_DEST"),
    ({"op": "route", "item": 1, "node": "M1", "exit": 0}, "E_NODE_KIND"),
    ({"op": "set_table", "node": "M1", "table": {}}, "E_NODE_KIND"),
    ({"op": "merge_policy", "node": "DV1", "policy": "ROUND_ROBIN"}, "E_NODE_KIND"),
    ({"op": "route", "item": 1, "node": "DV1", "exit": 2}, "E_EXIT_RANGE"),
    ({"op": "set_table", "node": "DV1", "table": {"A": 5}}, "E_EXIT_RANGE"),
    ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "s1"]}, "E_BAD_ORDER"),
    ({"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "s3"]}, "E_BAD_ORDER"),
])
def test_every_action_error_code(action, code):
    recs, _, _ = run(action_scenario(), {0: [action]}, n=1)
    assert recs[0]["act"]["ok"] == []
    body = action if not isinstance(action, dict) or not any(isinstance(v, float) for v in action.values()) else None
    assert recs[0]["act"]["rej"] == [[0, code, body]]


def test_valid_actions_accepted_in_list_order():
    acts = [{"op": "route", "item": 1, "node": "DV1", "exit": 1},
            {"op": "route", "item": 1, "node": "DV1", "exit": 0},
            {"op": "note", "text": "hello", "anchor": {"seg": "s1"}},
            {"op": "note", "text": "plain"}]
    recs, states, _ = run(action_scenario(), {0: acts}, n=1)
    assert recs[0]["act"] == {"ok": [[i, a] for i, a in enumerate(acts)], "rej": []}
    assert states[0]["ctrl"]["routes"] == [[1, "DV1", 0]]  # later action overrides
    assert recs[0]["note"] == [["hello", {"seg": "s1"}], ["plain", None]]


def test_note_limit_and_truncation():
    long = "x" * 250
    acts = [{"op": "note", "text": f"n{i}"} for i in range(4)] + [{"op": "note", "text": long},
                                                                 {"op": "note", "text": "six"},
                                                                 {"op": "note", "text": "bad\x01"}]
    recs, _, _ = run(action_scenario(), {0: acts}, n=1)
    r = recs[0]
    assert r["act"]["ok"] == [[i, acts[i]] for i in range(4)]
    assert r["act"]["rej"] == [[4, "E_NOTE_LIMIT", acts[4]], [5, "E_NOTE_LIMIT", acts[5]], [6, "E_SCHEMA", acts[6]]]
    assert r["note"] == [[f"n{i}", None] for i in range(4)] + [["x" * 200, None]]


def test_too_many_actions_excess_dropped():
    acts = [{"op": "segment", "seg": "s1", "run": True}] * 10002
    recs, _, _ = run(action_scenario(), {0: acts}, n=1)
    assert len(recs[0]["act"]["ok"]) == 10000
    # spec 04 section 7.1 (c2ac87c): the excess is dropped uninspected; ONE null-body rejection at index 10000
    assert recs[0]["act"]["rej"] == [[10000, "E_TOO_MANY_ACTIONS", None]]


def test_hostile_action_lists_do_not_crash_or_bloat():
    nested = []
    for _ in range(5000):
        nested = [nested]
    junk = [nested, {"op": "route", "item": 1, "node": "DV1", "exit": 1.5}, "x" * 5000, None, float("nan"),
            {"op": "note", "text": "y" * 3000}, {"op": {"deep": nested}}, 10 ** 40]
    acts = [junk[i % len(junk)] for i in range(20000)]
    scn = action_scenario()
    recs = simulate(scn, {0: acts, 1: [{"op": "note", "text": "still alive"}]})
    t0 = ticks_of(recs)[0]
    assert len(t0["act"]["rej"]) == 10001
    for idx, code, body in t0["act"]["rej"]:
        if body is not None:
            import json
            assert len(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()) <= 1024
    assert t0["act"]["rej"][0][2] is None  # too deep to canonicalize
    assert t0["act"]["rej"][1][2] is None  # contains a float
    assert t0["act"]["rej"][2][2] is None  # over 1024 bytes
    assert t0["act"]["rej"][3] == [3, "E_SCHEMA", None]  # JSON null body is a real null
    assert t0["act"]["rej"][10000:] == [[10000, "E_TOO_MANY_ACTIONS", None]]
    # over-long note within the first five notes is displayed truncated
    assert t0["note"] == [["y" * 200, None]] * 5
    assert ticks_of(recs)[1]["note"] == [["still alive", None]]
    assert recs[-1]["status"] == "OK"
    for r in recs:
        assert_valid("ReplayRecord", r)


def test_route_to_item_in_bin_is_unknown_item():
    # item 1 (dest B) takes the default exit into C1 at tick 2; at tick 3 it is in a bin, not in the system
    route = {"op": "route", "item": 1, "node": "DV1", "exit": 0}
    recs, states, _ = run(three_way(horizon=4), {3: [route]})
    assert states[2]["bins"] == {"C1": [1]}
    assert recs[3]["act"]["rej"] == [[0, "E_UNKNOWN_ITEM", route]]


# ------------------------------------------------------------------ replay structure


def test_keyframes_at_59_119_and_last_tick():
    recs = simulate(line(length=2, horizon=130, events=[arrival(0, 1, "IN1", "A")]), {})
    kfs = [r["t"] for r in recs if r["type"] == "keyframe"]
    assert kfs == [59, 119, 129]
    order = [(r["type"], r.get("t")) for r in recs]
    assert order.index(("keyframe", 59)) == order.index(("tick", 59)) + 1
    for r in recs:
        assert_valid("ReplayRecord", r)


def test_two_runs_identical_fingerprint():
    a = simulate(loop_scenario(horizon=70), {3: [{"op": "note", "text": "hi"}]})
    b = simulate(copy.deepcopy(loop_scenario(horizon=70)), {3: [{"op": "note", "text": "hi"}]})
    assert a == b
    assert a[-1]["fingerprint"] == b[-1]["fingerprint"]


# ------------------------------------------------------------------ P2-4: bookings must reference a real truck


@pytest.mark.parametrize("due,t", [(1, 0), (5, 0), (1, 9)])   # t=9: the last tick; t >= horizon is itself invalid
def test_arrival_booked_on_a_missing_truck_is_rejected(due, t):
    from cb_validator.resim import resimulate
    from cb_validator.rules import ScenarioError, load_scenario
    from cbv_helpers import arrival, line, truck
    ok = line(horizon=10, trucks=[truck("A", 0, 3)], events=[arrival(0, 1, "IN1", "A", due_truck=0)])
    load_scenario(ok)
    bad = line(horizon=10, trucks=[truck("A", 0, 3)], events=[arrival(t, 1, "IN1", "A", due_truck=due)])
    with pytest.raises(ScenarioError, match="missing truck"):
        load_scenario(bad)
    rep = resimulate(bad, [])
    assert rep.errors and rep.errors[0].startswith("scenario:") and "missing truck" in rep.errors[0]


# ------------------------------------------------------------------ P2-8: SafeInt bounds before semantics

BIG = 2 ** 53          # first integer outside the schema's safe range
MAXI = 2 ** 53 - 1


@pytest.mark.parametrize("action,in_range_code", [
    ({"op": "route", "item": BIG, "node": "DV1", "exit": 0}, "E_UNKNOWN_ITEM"),
    ({"op": "unroute", "item": BIG, "node": "DV1"}, "E_UNKNOWN_ITEM"),
    ({"op": "route", "item": 1, "node": "DV1", "exit": BIG}, "E_EXIT_RANGE"),
    ({"op": "set_table", "node": "DV1", "table": {"A": BIG}}, "E_EXIT_RANGE"),
    ({"op": "note", "text": "x", "anchor": {"item": BIG}}, "NOTE"),
    ({"op": "route", "item": -BIG, "node": "DV1", "exit": 0}, None),
    ({"op": "route", "item": 1, "node": "DV1", "exit": -BIG}, None),
])
def test_integer_fields_outside_safe_range_are_schema_errors(action, in_range_code):
    from cb_validator.rules import check_action
    from cbv_helpers import assert_valid, validator
    m = load_scenario(worked_example())
    assert check_action(m, action, {1}) == "E_SCHEMA"
    assert not validator("Action").is_valid(action)
    if in_range_code is None:
        return
    fixed = copy.deepcopy(action)
    for k in ("item", "exit"):
        if fixed.get(k) == BIG:
            fixed[k] = MAXI
    if "table" in fixed:
        fixed["table"] = {"A": MAXI}
    if "anchor" in fixed:
        fixed["anchor"] = {"item": MAXI}
    assert_valid("Action", fixed)
    assert check_action(m, fixed, {1}) == in_range_code
