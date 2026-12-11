"""Spec 03 section 10 worked example, hand-encoded from the spec text (the validator's independent anchor).

Every expected field below was written from the rules document, not from simulator output:

| Tick | Exogenous | Controller | Transport result |
| 0 | item 1 (dest A) at IN1; item 2 (dest B) at IN2 | none | 1 -> s1[0], 2 -> s2[0] |
| 1 | - | none | 1 -> s1[1] (head), 2 -> s2[1] (head) |
| 2 | - | none | both claim s3[0]; round robin starts at s1, 1 wins -> s3[0]; 2 waits |
| 3 | - | none | 1 -> s3[1]; s3[0] occupied but its occupant moves, so 2 -> s3[0] (chain rule) |
| 4 | - | route(1, DV1, exit=1) | 1 -> s5[0]; 2 -> s3[1] |
| 5 | - | no instruction for item 2 | 1 -> bin C_A (delivered); 2 takes default exit 0 -> s4[0] |

Extension written by hand from spec 03 sections 3.2 and 3.5 (trucks A0 at tick 5, B0 at tick 7, horizon 8):
tick 5 departure of A0 happens after transport, so item 1 (due_truck 0) loads ON_TIME at tick 5;
tick 6 item 2 enters bin C_B; tick 7 truck B0 loads item 2 ON_TIME.
"""

from cb_validator.canon import chain_step, header_chain, sha256_hex
from cb_validator.resim import resimulate
from cb_validator.rules import load_scenario
from cb_validator.sim import Simulator, simulate
from cbv_helpers import assert_valid, strip_h, ticks_of, worked_example

ROUTE = {"op": "route", "item": 1, "node": "DV1", "exit": 1}
ARR1 = {"t": 0, "kind": "ARRIVAL", "item": 1, "dock": "IN1", "dest": "A", "prio": "STANDARD",
        "hazmat": False, "weight": "M", "due_truck": 0}
ARR2 = {"t": 0, "kind": "ARRIVAL", "item": 2, "dock": "IN2", "dest": "B", "prio": "STANDARD",
        "hazmat": False, "weight": "M", "due_truck": 0}


def _tick(t, **kw):
    rec = {"type": "tick", "t": t, "ev": [], "act": {"ok": [], "rej": []}, "rf": [], "mv": [], "tx": [],
           "dl": [], "dep": [], "st": [], "vio": [], "note": []}
    rec.update(kw)
    return rec


EXPECTED_TICKS = [
    _tick(0, ev=[ARR1, ARR2], tx=[[1, "IN1", "s1", "INDUCT"], [2, "IN2", "s2", "INDUCT"]]),
    _tick(1, mv=[1, 2]),
    _tick(2, tx=[[1, "s1", "s3", "MERGE"]]),
    _tick(3, mv=[1], tx=[[2, "s2", "s3", "MERGE"]]),
    _tick(4, act={"ok": [[0, ROUTE]], "rej": []}, mv=[2], tx=[[1, "s3", "s5", "DIVERT:ITEM"]]),
    _tick(5, tx=[[2, "s3", "s4", "DIVERT:DEFAULT"]], dl=[[1, "C_A", "OK"]],
          dep=[["A", 0, [[1, "ON_TIME"]]]]),
    _tick(6, dl=[[2, "C_B", "OK"]]),
    _tick(7, dep=[["B", 0, [[2, "ON_TIME"]]]]),
]

# Belt / queue / bin positions after each tick (state after all eight phases).
EXPECTED_POSITIONS = [
    ({"s1": [[0, 1]], "s2": [[0, 2]]}, {}),
    ({"s1": [[1, 1]], "s2": [[1, 2]]}, {}),
    ({"s2": [[1, 2]], "s3": [[0, 1]]}, {}),
    ({"s3": [[0, 2], [1, 1]]}, {}),
    ({"s3": [[1, 2]], "s5": [[0, 1]]}, {}),
    ({"s4": [[0, 2]]}, {}),                # C_A emptied by truck A0 at tick 5
    ({}, {"C_B": [2]}),
    ({}, {}),
]

EXPECTED_RR = [-1, -1, 0, 1, 1, 1, 1, 1]

EXPECTED_FINAL_STATE = {
    "t": 7,
    "belts": {}, "queues": {}, "bins": {}, "items": {},
    "ctrl": {"stopped": [], "merges": {}, "routes": [], "tables": {}},
    "faults": {"seg": {}, "stuck": {}, "chute": {}, "lockout": {}},
    "rr": {"M1": 1},
    "trucks": [],
    "announced": [],
    "counters": {"arrived": 2, "on_time": 2, "late": 0, "missorted": 0, "refused": 0, "s1": 0, "s2": 0},
}

ACTIONS = {4: [ROUTE]}


def test_worked_example_tick_records_match_hand_encoding():
    recs = simulate(worked_example(), ACTIONS)
    got = [strip_h(r) for r in ticks_of(recs)]
    assert len(got) == len(EXPECTED_TICKS)
    for exp, rec in zip(EXPECTED_TICKS, got):
        assert rec == exp, f"tick {exp['t']}"


def test_worked_example_positions_each_tick():
    sim = Simulator(load_scenario(worked_example()))
    for t in range(8):
        sim.run_tick(ACTIONS.get(t, []))
        st = sim.keyframe_state()
        belts, bins = EXPECTED_POSITIONS[t]
        assert st["t"] == t
        assert st["belts"] == belts, f"belts after tick {t}"
        assert st["bins"] == bins, f"bins after tick {t}"
        assert st["queues"] == {}
        assert st["rr"] == {"M1": EXPECTED_RR[t]}, f"rr after tick {t}"
    # route(1, DV1, 1) was consumed when item 1 crossed DV1 at tick 4
    assert sim.keyframe_state()["ctrl"]["routes"] == []


def test_worked_example_route_pending_until_crossing():
    # Issued at tick 3 instead: persists in state until item 1 crosses at tick 4.
    sim2 = Simulator(load_scenario(worked_example()))
    for t in range(3):
        sim2.run_tick([])
    sim2.run_tick([ROUTE])
    assert sim2.keyframe_state()["ctrl"]["routes"] == [[1, "DV1", 1]]
    rec = sim2.run_tick([])
    assert rec["tx"] == [[1, "s3", "s5", "DIVERT:ITEM"]]
    assert sim2.keyframe_state()["ctrl"]["routes"] == []


def test_worked_example_replay_structure_and_final_keyframe():
    scn = worked_example()
    recs = simulate(scn, ACTIONS, controller_seed=7, controller_name="hand")
    kinds = [r["type"] for r in recs]
    assert kinds == ["header"] + ["tick"] * 8 + ["keyframe", "footer"]
    hdr = recs[0]
    assert hdr["scenario_sha256"] == sha256_hex(scn)
    assert hdr["controller"] == {"name": "hand"} and hdr["controller_seed"] == 7
    assert hdr["horizon"] == 8 and hdr["keyframe_every"] == 60
    kf = recs[9]
    assert kf["t"] == 7
    assert kf["state"] == EXPECTED_FINAL_STATE
    assert kf["state_hash"] == sha256_hex(EXPECTED_FINAL_STATE)
    # hash chain
    prev = header_chain(hdr)
    for r in recs[1:-1]:
        assert r["h"] == chain_step(prev, r)
        prev = r["h"]
    body = {"type": "footer", "ticks": 8, "status": "OK", "fingerprint": prev,
            "engine_metrics": EXPECTED_FINAL_STATE["counters"]}
    # cbr/0.2: the footer is sealed with the chain step applied to its own body (chain_step ignores only "h")
    assert recs[-1] == {**body, "seal": chain_step(prev, body)}
    assert recs[0]["format"] == "cbr/0.2"
    for r in recs:
        assert_valid("ReplayRecord", r)
    assert_valid("Scenario", scn)


def test_worked_example_resim_clean():
    scn = worked_example()
    recs = simulate(scn, ACTIONS)
    rep = resimulate(scn, recs)
    assert rep.errors == []
    assert rep.per_tick_mismatches == 0
    assert rep.final_state == EXPECTED_FINAL_STATE


def test_worked_example_without_route_both_take_default():
    """Without the tick-4 instruction item 1 takes default exit 0 (C_B, dest B) and is MISSORTED."""
    recs = simulate(worked_example(), {})
    t4 = ticks_of(recs)[4]
    assert t4["tx"] == [[1, "s3", "s4", "DIVERT:DEFAULT"]]
    t5 = ticks_of(recs)[5]
    assert t5["dl"] == [[1, "C_B", "MISSORTED"]]
    assert t5["tx"] == [[2, "s3", "s4", "DIVERT:DEFAULT"]]
    t6 = ticks_of(recs)[6]
    assert t6["dl"] == [[2, "C_B", "OK"]]
    t7 = ticks_of(recs)[7]
    assert t7["dep"] == [["B", 0, [[1, "MANUAL"], [2, "ON_TIME"]]]]
