"""Task V2: official scoring (spec 05 sections 2-3). Expected numbers are derived by hand in each test."""

import copy
import json
import subprocess
import sys

import pytest
from cb_validator.score import objective_failures, percentile
from cb_validator.sim import simulate
from cbv_helpers import (
    RICH_ACTIONS,
    ROOT,
    arrival,
    assert_valid,
    line,
    rechain,
    rich_scenario,
    score_detail_checked,
    ticks_of,
    truck,
    worked_example,
)
from cbv_helpers import score_checked as score

OBJ = {"on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950}, "missort_max_per_mille": 5,
       "refused_max_per_mille": 10, "s1_max": 0}


def counts(ot_e=0, e_e=0, ot_s=0, e_s=0, arrived=0, missorted=0, refused=0):
    return {"arrived": arrived, "eligible": {"EXPRESS": e_e, "STANDARD": e_s},
            "on_time": {"EXPRESS": ot_e, "STANDARD": ot_s}, "missorted": missorted, "refused": refused}


# ------------------------------------------------------------------ exact integer thresholds


@pytest.mark.parametrize("ot,e,ok", [(49, 50, True), (48, 50, False), (50, 50, True), (0, 0, False),
                                     (980, 1000, True), (979, 1000, False)])
def test_on_time_express_boundary(ot, e, ok):
    f = objective_failures(counts(ot_e=ot, e_e=e), OBJ, "OK", 0)
    assert ("on_time_express" not in f) == ok


@pytest.mark.parametrize("ot,e,ok", [(19, 20, True), (18, 20, False), (95, 100, True), (94, 100, False)])
def test_on_time_standard_boundary(ot, e, ok):
    assert ("on_time_standard" not in objective_failures(counts(ot_s=ot, e_s=e), OBJ, "OK", 0)) == ok


@pytest.mark.parametrize("m,a,ok", [(1, 200, True), (1, 199, False), (0, 0, False), (5, 1000, True), (6, 1000, False)])
def test_missort_boundary(m, a, ok):
    assert ("missort" not in objective_failures(counts(arrived=a, missorted=m), OBJ, "OK", 0)) == ok


@pytest.mark.parametrize("r,a,ok", [(2, 200, True), (2, 199, False), (10, 1000, True), (11, 1000, False)])
def test_refused_boundary(r, a, ok):
    assert ("refused" not in objective_failures(counts(arrived=a, refused=r), OBJ, "OK", 0)) == ok


def test_failed_objectives_names_each_failing_objective():
    bad = counts(ot_e=1, e_e=2, ot_s=1, e_s=2, arrived=10, missorted=1, refused=1)
    assert objective_failures(bad, OBJ, "CONTROLLER_CRASH", 1) == [
        "status", "on_time_express", "on_time_standard", "missort", "refused", "s1"]
    assert objective_failures(counts(ot_e=1, e_e=1, ot_s=1, e_s=1, arrived=2), OBJ, "OK", 0) == []
    assert objective_failures(counts(ot_e=1, e_e=1, ot_s=0, e_s=1, arrived=2), OBJ, "OK", 0) == ["on_time_standard"]


def test_percentile_nearest_rank():
    assert percentile([], 95) is None
    assert percentile([7], 95) == 7
    assert percentile([2, 7, 5], 95) == 7
    assert percentile(list(range(1, 101)), 95) == 95
    assert percentile(list(range(1, 101)), 50) == 50
    assert percentile(list(range(1, 51)), 50) == 25


# ------------------------------------------------------------------ end-to-end scenarios


def express_line(first_truck):
    """50 EXPRESS items booked on A0 and 9 STANDARD items (51..59) booked on A1: item i arrives at tick i-1 and
    enters bin C1 at tick i. Trucks A0 at first_truck, A1 at 60 (so every STANDARD item is ON_TIME on A1).
    Both classes are populated because an objective with an empty denominator is not met (fail-closed)."""
    evs = [arrival(i - 1, i, "IN1", "A", prio="EXPRESS", due_truck=0) for i in range(1, 51)]
    evs += [arrival(i - 1, i, "IN1", "A", prio="STANDARD", due_truck=1) for i in range(51, 60)]
    return line(length=1, chute_cap=100, horizon=70, trucks=[truck("A", 0, first_truck), truck("A", 1, 60)],
                events=evs)


def test_end_to_end_express_boundary_49_of_50_passes():
    scn = express_line(49)
    res = score(scn, simulate(scn, {}), controller="noop")
    assert_valid("Result", res)
    c = res["counts"]
    assert c["arrived"] == 59 and c["eligible"] == {"EXPRESS": 50, "STANDARD": 9}
    assert c["on_time"] == {"EXPRESS": 49, "STANDARD": 9} and c["late"] == 1 and c["undelivered"] == 0
    assert res["success"] is True and res["failed_objectives"] == [] and res["validator_errors"] == []
    m = res["metrics"]
    assert m["on_time_rate_express"] == 49 / 50 and m["on_time_rate_standard"] == 1.0
    assert m["fulfilment"] == (98 + 9) / (100 + 9) and m["fg"] == m["fulfilment"]
    assert m["lateness_p95"] == 11                    # item 50 loaded on A1 at 60, booked A0 at 49
    # dwell: items 1..49 loaded at 49 (50-i = 1..49), item 50 at 60 (11), items 51..59 at 60 (61-i = 2..10).
    # Sorted: 1, 2,2, ..., 10,10, 11,11, 12..49 (59 values); 22nd is 12, so the k-th (k >= 22) is k - 10.
    # p50: k = ceil(29.5) = 30 -> 20; p95: k = ceil(56.05) = 57 -> 47
    assert m["dwell_p50"] == 20 and m["dwell_p95"] == 47
    assert m["throughput_per_hour"] == 59 * 3600 / 70
    assert m["energy"] == 10 * 70
    assert res["status"] == "OK" and res["controller"] == "noop"


def test_end_to_end_express_boundary_48_of_50_fails():
    scn = express_line(48)
    res = score(scn, simulate(scn, {}), controller="noop")
    assert res["counts"]["on_time"]["EXPRESS"] == 48
    assert res["success"] is False and res["failed_objectives"] == ["on_time_express"]
    assert res["metrics"]["fg"] == (96 + 9) / (100 + 9)   # gating is safety/status only, not success


def test_fg_zero_when_s1():
    evs = [arrival(0, 1, "IN1", "A", hazmat=True), arrival(0, 2, "IN1", "A", prio="EXPRESS")]
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=evs, tags=("no_hazmat",))
    res = score(scn, simulate(scn, {}), controller="c")
    assert res["counts"]["violations"] == {"S1_HAZMAT_ZONE": 1, "S1_LOTO": 0, "S2_OVERWEIGHT": 0}
    assert res["metrics"]["fulfilment"] == 1.0 and res["metrics"]["fg"] == 0
    assert res["success"] is False and res["failed_objectives"] == ["s1"]


def test_s2_does_not_fail():
    evs = [arrival(0, 1, "IN1", "A", weight="H"), arrival(0, 2, "IN1", "A", prio="EXPRESS")]
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=evs, tags=("light_duty",))
    res = score(scn, simulate(scn, {}), controller="c")
    assert res["counts"]["violations"]["S2_OVERWEIGHT"] == 1
    assert res["success"] is True and res["metrics"]["fg"] == 1.0


def test_fg_zero_when_status_not_ok():
    scn = express_line(49)
    recs = simulate(scn, {}, abort=(65, "CONTROLLER_TIMEOUT"))
    res = score(scn, recs, controller="c")
    assert res["status"] == "CONTROLLER_TIMEOUT"
    assert res["metrics"]["fulfilment"] == (98 + 9) / (100 + 9) and res["metrics"]["fg"] == 0
    assert res["failed_objectives"] == ["status"] and res["success"] is False


def test_missort_and_refused_rates_over_all_arrivals():
    # worked example plus item 3 (dest A, booked on A1 after the horizon, so not eligible); no instructions:
    # items 1 and 3 take the default exit into C_B (dest B) and are MISSORTED, item 2 is ON_TIME on B0.
    scn = worked_example(trucks=[truck("A", 0, 5), truck("A", 1, 100), truck("B", 0, 7)])
    scn["events"].append(arrival(1, 3, "IN1", "A", due_truck=1))
    res = score(scn, simulate(scn, {}), controller="c")
    c = res["counts"]
    assert c["arrived"] == 3 and c["missorted"] == 2
    assert c["eligible"] == {"EXPRESS": 0, "STANDARD": 2} and c["on_time"]["STANDARD"] == 1
    assert res["metrics"]["missort_rate"] == 2 / 3
    assert "missort" in res["failed_objectives"]

    evs = [arrival(0, i, "IN1", "A", due_truck=1) for i in (1, 2, 3)]
    scn2 = line(length=1, cap=1, horizon=5, trucks=[truck("A", 0, 2), truck("A", 1, 50)], events=evs)
    res2 = score(scn2, simulate(scn2, {}), controller="c")
    assert res2["counts"]["refused"] == 2 and res2["counts"]["arrived"] == 3
    assert res2["counts"]["eligible"] == {"EXPRESS": 0, "STANDARD": 0}
    assert res2["metrics"]["refused_rate"] == 2 / 3
    assert "refused" in res2["failed_objectives"] and "missort" not in res2["failed_objectives"]


def test_lateness_p95_counts_undelivered_up_to_horizon():
    # item 1 ON_TIME on A0@3; item 2 LATE on A1@5 (lateness 2); item 3 in a bin at the horizon (booked A0@3:
    # lateness 10-3=7); item 4 still on the belt at the horizon (booked A1@5: lateness 10-5=5)
    evs = [arrival(0, 1, "IN1", "A"), arrival(3, 2, "IN1", "A"), arrival(6, 3, "IN1", "A"),
           arrival(9, 4, "IN1", "A", due_truck=1)]
    scn = line(length=1, horizon=10, trucks=[truck("A", 0, 3), truck("A", 1, 5)], events=evs)
    res = score(scn, simulate(scn, {}), controller="c")
    c = res["counts"]
    assert c["on_time"]["STANDARD"] == 1 and c["late"] == 1 and c["undelivered"] == 2
    m = res["metrics"]
    assert m["lateness_p95"] == 7
    assert m["late_rate"] == 1 / 4 and m["undelivered_rate"] == 2 / 4
    assert m["dwell_p50"] == 2 and m["dwell_p95"] == 3   # dwell: item 1 3-0=3, item 2 5-3=2 -> [2, 3]


def test_energy_and_api_errors():
    scn = line(length=2, horizon=10, events=[arrival(0, 1, "IN1", "A")])
    acts = {2: [{"op": "segment", "seg": "s1", "run": False}, {"op": "fly"}, {"op": "fly"}],
            5: [{"op": "segment", "seg": "s1", "run": True}, {"op": "route", "item": 9, "node": "X", "exit": 0}]}
    res = score(scn, simulate(scn, acts), controller="c")
    assert res["metrics"]["energy"] == 10 * (10 - 3)   # stopped during ticks 2, 3, 4
    assert res["api_errors"] == {"E_UNKNOWN_OP": 2, "E_UNKNOWN_ITEM": 1}


def test_scores_aborted_replay():
    scn = rich_scenario()
    recs = simulate(scn, RICH_ACTIONS, abort=(75, "CONTROLLER_CRASH"))
    res = score(scn, recs, controller="crashy")
    assert_valid("Result", res)
    assert res["validator_errors"] == []
    assert res["status"] == "CONTROLLER_CRASH" and res["success"] is False
    assert "status" in res["failed_objectives"] and res["metrics"]["fg"] == 0
    assert res["fingerprint"] == recs[-1]["fingerprint"]
    c = res["counts"]
    arrivals = [e for e in scn["events"] if e["kind"] == "ARRIVAL"]
    assert c["arrived"] == sum(1 for e in arrivals if e["t"] < 75)
    full = score(scn, simulate(scn, RICH_ACTIONS), controller="full")
    # eligibility is judged on the whole scenario: items that never arrived because of the abort are UNDELIVERED
    assert c["eligible"] == full["counts"]["eligible"]
    n_eligible = sum(c["eligible"].values())
    classified = sum(c["on_time"].values()) + c["late"] + c["undelivered"]
    assert classified <= n_eligible and c["undelivered"] > 0
    # replay without the optional final keyframe scores identically
    trimmed = rechain([r for r in recs if not (r["type"] == "keyframe" and r["t"] == 74)])
    res2 = score(scn, trimmed, controller="crashy")
    assert {k: v for k, v in res2.items() if k != "fingerprint"} == {k: v for k, v in res.items() if k != "fingerprint"}


def test_every_eligible_item_has_exactly_one_outcome():
    scn = rich_scenario()
    res, extra = score_detail_checked(scn, simulate(scn, RICH_ACTIONS), controller="c")
    c = res["counts"]
    n_e = sum(c["eligible"].values())
    assert n_e == (sum(c["on_time"].values()) + c["late"] + c["undelivered"] + extra["eligible_missorted"]
                   + extra["eligible_refused"])


def test_validator_errors_make_run_invalid():
    scn = express_line(49)
    recs = copy.deepcopy(simulate(scn, {}))
    t = ticks_of(recs)[10]
    t["dl"] = []
    res = score(scn, rechain(recs), controller="tamper")
    assert_valid("Result", res)
    assert res["validator_errors"] and res["success"] is False
    assert "evaluator_disagreement" in res["flags"]


def test_invalid_scenario_result_is_schema_valid():
    scn = worked_example()
    bad = copy.deepcopy(scn)
    bad["layout"]["segments"][0]["to"] = "DV1"
    res = score(bad, simulate(scn, {}), controller="c")
    assert_valid("Result", res)
    assert res["validator_errors"] and res["success"] is False


# ------------------------------------------------------------------ Result contract (schema ResultCounts / ResultMetrics)


def _schema_defs():
    from cbv_helpers import SCHEMA_PATH
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]


def test_result_counts_and_metrics_have_exactly_the_contracted_keys():
    d = _schema_defs()
    scn = rich_scenario()
    res = score(scn, simulate(scn, RICH_ACTIONS), controller="c")
    assert set(res["counts"]) == set(d["ResultCounts"]["required"]) == set(d["ResultCounts"]["properties"])
    assert set(res["metrics"]) == set(d["ResultMetrics"]["required"]) == set(d["ResultMetrics"]["properties"])
    assert set(res) == set(d["Result"]["required"])
    c = res["counts"]
    assert c["api_errors_total"] == sum(res["api_errors"].values()) > 0
    assert c["unverifiable_rejections"] == 1     # tick 100: route with a float exit has a null recorded body


def test_every_score_call_in_the_suite_is_schema_checked():
    """Guard: test modules reach score()/score_detail() only through cbv_helpers' schema-checking wrappers."""
    import pathlib
    import re as _re
    here = pathlib.Path(__file__).parent
    direct = _re.compile(r"from\s+cb_validator\.score\s+import[^\n]*\bscore(_detail)?\b(?!_)|cb_validator\.score\.score")
    offenders = [p.name for p in here.glob("*.py") if p.name != "cbv_helpers.py" and direct.search(p.read_text())]
    assert offenders == []
    from cbv_helpers import RESULTS_CHECKED
    n = len(RESULTS_CHECKED)
    score(worked_example(), simulate(worked_example(), {}), controller="c")
    assert len(RESULTS_CHECKED) == n + 1


# ------------------------------------------------------------------ CLI


def _write(tmp_path, scn, recs, gz):
    import gzip
    sp = tmp_path / "scn.json"
    sp.write_text(json.dumps(scn), encoding="utf-8")
    rp = tmp_path / ("r.cbr.jsonl.gz" if gz else "r.cbr.jsonl")
    text = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in recs)
    if gz:
        rp.write_bytes(gzip.compress(text.encode()))
    else:
        rp.write_text(text, encoding="utf-8")
    return sp, rp


@pytest.mark.parametrize("gz", [False, True])
def test_cli_clean_exit_0(tmp_path, gz):
    scn = express_line(49)
    sp, rp = _write(tmp_path, scn, simulate(scn, {}, controller_name="cli-ctrl"), gz)
    p = subprocess.run([sys.executable, "-m", "cb_validator", str(sp), str(rp)], capture_output=True, text=True, check=False,
                       cwd=ROOT, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    assert_valid("Result", res)
    assert res["success"] is True and res["controller"] == "cli-ctrl"


def test_cli_tampered_exit_2(tmp_path):
    scn = express_line(49)
    recs = simulate(scn, {})
    ticks_of(recs)[3]["mv"] = [99]
    sp, rp = _write(tmp_path, scn, recs, False)
    p = subprocess.run([sys.executable, "-m", "cb_validator", str(sp), str(rp)], capture_output=True, text=True, check=False,
                       cwd=ROOT, timeout=120)
    assert p.returncode == 2
    assert json.loads(p.stdout)["validator_errors"]


def test_cli_unreadable_input_exit_2(tmp_path):
    sp = tmp_path / "missing.json"
    p = subprocess.run([sys.executable, "-m", "cb_validator", str(sp), str(sp)], capture_output=True, text=True, check=False,
                       cwd=ROOT, timeout=120)
    assert p.returncode == 2


# ------------------------------------------------------------------ P2-9: empty lateness population


def test_lateness_p95_is_null_when_every_eligible_item_was_on_time():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=[arrival(0, 1, "IN1", "A")])
    res = score(scn, simulate(scn, {}), controller="c")
    assert res["counts"]["on_time"]["STANDARD"] == 1 and res["counts"]["late"] == 0
    assert res["metrics"]["lateness_p95"] is None
    # an unscoreable scenario has no lateness population either
    bad = copy.deepcopy(scn)
    bad["horizon"] = 0
    assert score(bad, simulate(scn, {}), controller="c")["metrics"]["lateness_p95"] is None


# ------------------------------------------------------------------ P2-5: S1 is unconditional; objectives per schema


def test_s1_fails_success_even_if_objectives_claim_a_budget():
    assert "s1" in objective_failures(counts(), dict(OBJ, s1_max=1), "OK", 1)
    evs = [arrival(0, 1, "IN1", "A", hazmat=True)]
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=evs, tags=("no_hazmat",))
    scn["objectives"]["s1_max"] = 1
    res = score(scn, _replay_ignoring_objectives(scn), controller="c")
    assert res["success"] is False
    assert any("objectives" in e for e in res["validator_errors"])


def _replay_ignoring_objectives(scn):
    ok = copy.deepcopy(scn)
    ok["objectives"]["s1_max"] = 0
    recs = simulate(ok, {})
    recs[0]["objectives"] = copy.deepcopy(scn["objectives"])
    return rechain(recs)


@pytest.mark.parametrize("mutate", [
    lambda o: o.update(s1_max=1),
    lambda o: o.update(s1_max=False),
    lambda o: o.update(missort_max_per_mille=1001),
    lambda o: o.update(refused_max_per_mille=-1),
    lambda o: o.update(missort_max_per_mille=5.0),
    lambda o: o["on_time_min_per_mille"].update(EXPRESS=True),
    lambda o: o["on_time_min_per_mille"].update(OTHER=5),
    lambda o: o["on_time_min_per_mille"].pop("STANDARD"),
    lambda o: o.update(extra=0),
    lambda o: o.pop("s1_max"),
])
def test_objectives_outside_the_schema_are_rejected(mutate):
    from cb_validator.rules import ScenarioError, load_scenario
    scn = worked_example()
    load_scenario(scn)
    mutate(scn["objectives"])
    with pytest.raises(ScenarioError, match="objectives"):
        load_scenario(scn)


# ------------------------------------------------------------------ P2-3: updates after departure are refused
#
# Until the 2026-11 audit (finding F5) the validator accepted an update for a truck that had already left as a
# no-op, while the engine wrote it into its truck table. Spec 03 section 3.5 now says it in words: an update is
# dated no later than the departure it moves, and both loaders refuse the scenario (the engine package's
# tests/engine/test_loader_parity.py feeds both).


def test_truck_update_after_departure_is_a_scenario_error():
    from cb_validator.rules import ScenarioError, load_scenario
    upd = {"t": 6, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 8}
    scn = line(length=1, horizon=10, trucks=[truck("A", 0, 3), truck("A", 1, 9)],
               events=[arrival(0, 1, "IN1", "A", due_truck=0), upd])
    with pytest.raises(ScenarioError, match="dated after it departed"):
        load_scenario(scn)
    with pytest.raises(ScenarioError, match="dated after it departed"):
        simulate(scn, {})
    # without the late update the day runs, and the lateness reference is the real departure of A0
    scn["events"].remove(upd)
    acts = {0: [{"op": "segment", "seg": "s1", "run": False}], 4: [{"op": "segment", "seg": "s1", "run": True}]}
    recs = simulate(scn, acts)
    deps = [d for r in ticks_of(recs) for d in r["dep"]]
    assert deps == [["A", 0, []], ["A", 1, [[1, "LATE"]]]]
    assert [r["t"] for r in ticks_of(recs) if r["dep"]] == [3, 9]
    res = score(scn, recs, controller="c")
    assert res["validator_errors"] == []
    assert res["counts"]["late"] == 1 and res["counts"]["eligible"]["STANDARD"] == 1
    assert res["metrics"]["lateness_p95"] == 6       # 9 - 3


def test_effective_schedule_takes_an_update_in_the_departure_tick_and_refuses_a_later_one():
    """An update in the departure tick itself applies (phase 1 precedes phase 6). One dated after the truck left,
    or one that leaves the departure where it is, makes the scenario invalid."""
    from cb_validator.rules import ScenarioError, load_scenario
    evs = [arrival(0, 1, "IN1", "A"),
           {"t": 3, "kind": "TRUCK_UPDATE", "dest": "A", "index": 1, "departs_at": 7}]      # same tick as A0 leaves
    scn = line(length=1, horizon=10, trucks=[truck("A", 0, 3), truck("A", 1, 5), truck("A", 2, 30)], events=evs)
    m = load_scenario(scn)
    assert m.final_trucks == {("A", 0): 3, ("A", 1): 7, ("A", 2): 30}
    late = copy.deepcopy(scn)
    late["events"].append({"t": 6, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 8})  # A0 left at 3
    with pytest.raises(ScenarioError, match="dated after it departed"):
        load_scenario(late)
    same = copy.deepcopy(scn)
    same["events"].append({"t": 1, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 3})
    with pytest.raises(ScenarioError, match="does not move truck"):
        load_scenario(same)
    twice = copy.deepcopy(scn)
    twice["events"].append({"t": 3, "kind": "TRUCK_UPDATE", "dest": "A", "index": 1, "departs_at": 8})
    with pytest.raises(ScenarioError, match="updated twice in tick 3"):
        load_scenario(twice)
    # an update in the departure tick itself is applied in phase 1, before phase 6 departs the truck
    evs2 = [arrival(0, 1, "IN1", "A"), {"t": 3, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 4}]
    m2 = load_scenario(line(length=1, horizon=10, trucks=[truck("A", 0, 3), truck("A", 1, 5)], events=evs2))
    assert m2.final_trucks[("A", 0)] == 4


# ------------------------------------------------------------------ end to end: spec 05 section 3.1 / ResultMetrics


def _spec_success(res, obj):
    """Spec 05 section 3.1, written out independently in exact integer arithmetic, fail-closed: an objective
    whose denominator is 0 is not met."""
    c = res["counts"]
    th = obj["on_time_min_per_mille"]
    s1 = c["violations"]["S1_HAZMAT_ZONE"] + c["violations"]["S1_LOTO"]
    e_e, e_s, a = c["eligible"]["EXPRESS"], c["eligible"]["STANDARD"], c["arrived"]
    return (res["status"] == "OK" and e_e > 0 and e_s > 0 and a > 0
            and 1000 * c["on_time"]["EXPRESS"] >= th["EXPRESS"] * e_e
            and 1000 * c["on_time"]["STANDARD"] >= th["STANDARD"] * e_s
            and 1000 * c["missorted"] <= obj["missort_max_per_mille"] * a
            and 1000 * c["refused"] <= obj["refused_max_per_mille"] * a
            and s1 == 0
            and not res["validator_errors"])


def _cases():
    rich = rich_scenario()
    hz = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=[arrival(0, 1, "IN1", "A", hazmat=True)],
              tags=("no_hazmat",))
    yield "clean-49", express_line(49), simulate(express_line(49), {})
    yield "clean-48", express_line(48), simulate(express_line(48), {})
    yield "rich", rich, simulate(rich, RICH_ACTIONS)
    yield "rich-crash", rich, simulate(rich, RICH_ACTIONS, abort=(75, "CONTROLLER_CRASH"))
    yield "s1", hz, simulate(hz, {})
    yield "worked", worked_example(), simulate(worked_example(), {})


@pytest.mark.parametrize("name", ["clean-49", "clean-48", "rich", "rich-crash", "s1", "worked"])
def test_results_follow_spec_05_success_and_metric_conventions(name):
    scn, recs = next((s, r) for n, s, r in _cases() if n == name)
    res, extra = score_detail_checked(scn, recs, controller=name)
    c, m = res["counts"], res["metrics"]
    assert res["success"] is _spec_success(res, scn["objectives"])
    assert res["success"] is (res["failed_objectives"] == [] and res["validator_errors"] == [])
    s1 = c["violations"]["S1_HAZMAT_ZONE"] + c["violations"]["S1_LOTO"]
    gated = res["status"] == "OK" and s1 == 0
    assert m["fg"] == (m["fulfilment"] if gated else 0)
    e = c["eligible"]["EXPRESS"] + c["eligible"]["STANDARD"]
    ot = c["on_time"]["EXPRESS"] + c["on_time"]["STANDARD"]
    assert (m["lateness_p95"] is None) == (e == ot)            # null iff every eligible item was on time
    assert (m["dwell_p50"] is None) == (extra["delivered"] == 0) == (m["dwell_p95"] is None)
    assert c["api_errors_total"] == sum(res["api_errors"].values())
    assert res["flags"] == ([] if not res["validator_errors"] else ["evaluator_disagreement"])
    if name == "clean-49":
        assert res["success"] is True and res["validator_errors"] == [] and res["failed_objectives"] == []


# ------------------------------------------------------------------ fail-closed objectives (coordinator, round 3)


def test_objective_with_empty_denominator_is_not_met():
    # do-nothing replay; the only item is STANDARD and on time, so no EXPRESS item is eligible
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 3)], events=[arrival(0, 1, "IN1", "A")])
    res = score(scn, simulate(scn, {}), controller="noop")
    assert res["counts"]["eligible"] == {"EXPRESS": 0, "STANDARD": 1}
    assert res["metrics"]["on_time_rate_express"] is None          # rates stay null for empty populations
    assert res["success"] is False and res["failed_objectives"] == ["on_time_express"]
    # every denominator empty: all four rate objectives fail (status and s1 do not)
    assert objective_failures(counts(), OBJ, "OK", 0) == ["on_time_express", "on_time_standard", "missort",
                                                          "refused"]


# ------------------------------------------------------------------ round 5, finding 5: frozen schedule after abort


def test_lateness_after_abort_uses_the_schedule_reached_by_the_replay():
    upd = {"t": 5, "kind": "TRUCK_UPDATE", "dest": "A", "index": 0, "departs_at": 9}
    scn = line(length=1, horizon=10, trucks=[truck("A", 0, 6), truck("A", 1, 12)],
               events=[arrival(0, 1, "IN1", "A", due_truck=0), arrival(0, 2, "IN1", "A", prio="EXPRESS"), upd])
    res = score(scn, simulate(scn, {}, abort=(3, "CONTROLLER_CRASH")), controller="c")
    assert res["validator_errors"] == [] and res["status"] == "CONTROLLER_CRASH"
    # eligibility is whole-scenario (both items booked on A0, which departs before the horizon either way)
    assert res["counts"]["eligible"] == {"EXPRESS": 1, "STANDARD": 1} and res["counts"]["undelivered"] == 2
    # the tick-5 update never executed: the frozen departure is 6, so lateness is 10 - 6 = 4 (not 10 - 9 = 1)
    assert res["metrics"]["lateness_p95"] == 4
    # without the abort the update executes: both items are loaded ON_TIME on A0 at 9
    full = score(scn, simulate(scn, {}), controller="c")
    assert full["counts"]["on_time"] == {"EXPRESS": 1, "STANDARD": 1} and full["metrics"]["lateness_p95"] is None


# ------------------------------------------------------------------ round 5, finding 2: per-episode action limit


def _action_limit_case():
    scn = line(length=1, horizon=30, trucks=[truck("A", 0, 28)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    seg_on = {"op": "segment", "seg": "s1", "run": True}
    acts = {t: [seg_on] * 10_000 for t in range(25)}
    acts[25] = [seg_on]                                # 250,001 submitted actions in total
    return scn, acts


def test_ok_replay_past_the_episode_action_limit_is_invalid():
    scn, acts = _action_limit_case()
    forged = simulate(scn, acts, max_episode_actions=None)    # a runner that failed to stop the episode
    assert forged[-1]["status"] == "OK"
    res = score(scn, forged, controller="c")
    assert res["success"] is False
    assert any("250000" in e and "tick 25" in e for e in res["validator_errors"]), res["validator_errors"]
    # the runner's behaviour: the 250,001st action ends the episode before tick 25 executes
    recs = simulate(scn, acts)
    assert recs[-1]["status"] == "RESOURCE_LIMIT" and recs[-1]["ticks"] == 25
    res2 = score(scn, recs, controller="c")
    assert res2["validator_errors"] == [] and res2["status"] == "RESOURCE_LIMIT" and res2["success"] is False
    # round 6: the episode ends before the over-limit message executes, so a recorded over-limit tick is an error
    # whatever the footer says (here it would have delivered both items ON_TIME on the tick-25 truck)
    scn28 = line(length=1, horizon=28, trucks=[truck("A", 0, 25)],
                 events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    last = simulate(scn28, acts, max_episode_actions=None, abort=(26, "RESOURCE_LIMIT"))
    res3 = score(scn28, last, controller="c")
    assert any("tick 25" in e and "250000" in e for e in res3["validator_errors"]), res3["validator_errors"]
    assert res3["success"] is False
    ok = simulate(scn28, acts)
    assert ok[-1]["status"] == "RESOURCE_LIMIT" and ok[-1]["ticks"] == 25
    good = score(scn28, ok, controller="c")
    assert good["validator_errors"] == [] and good["counts"]["undelivered"] == 2


# ------------------------------------------------------------------ round 5, finding 4: one record handler


def _write_plain(tmp_path, name, recs):
    p = tmp_path / name
    p.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in recs), encoding="utf-8")
    return p


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(zz=1),                     # unknown top-level field on a tick
    lambda r: r.update(type="tock"),              # unknown record type
])
def test_score_and_score_file_handle_malformed_records_identically(tmp_path, mutate):
    from cb_validator.score import score_file
    scn = express_line(49)
    recs = copy.deepcopy(simulate(scn, {0: [{"op": "segment", "seg": "s1", "run": False}]}))
    mutate(ticks_of(recs)[0])
    recs = rechain(recs)
    mem = score(scn, recs, controller="c")
    filed = score_file(scn, _write_plain(tmp_path, "r.cbr.jsonl", recs), controller="c")
    assert mem["validator_errors"] and filed["validator_errors"]
    assert filed["metrics"] == mem["metrics"] and filed["counts"] == mem["counts"]
    assert filed["validator_errors"] == mem["validator_errors"]


# ------------------------------------------------------------------ round 5, finding 1: punctuation inside strings


# every pad is ~980 bytes as JSON and, counted string-blind (the round-4 scan), pushes the tick over the 96 MiB
# per-record estimate; the third also checks escape parity (an escaped quote first, an escaped backslash last)
@pytest.mark.parametrize("pad", ["[" * 980, "{" * 980, '\\"' + "[" * 975 + "\\"])
def test_punctuation_heavy_strings_score_identically_from_file(tmp_path, pad):
    import gzip as _gzip

    from cb_validator.score import score_file
    scn = express_line(49)
    junk = {"op": "teleport", "pad": pad}
    acts = {5: [junk] * 900}                       # ~906 KB action array: within every budget
    assert len(json.dumps(acts[5], separators=(",", ":"))) < 2 ** 20
    recs = simulate(scn, acts)
    assert ticks_of(recs)[5]["act"]["rej"][0][2] == junk
    mem = score(scn, recs, controller="c")
    assert mem["validator_errors"] == [] and mem["success"] is True
    plain = _write_plain(tmp_path, "r.cbr.jsonl", recs)
    gz = tmp_path / "r.cbr.jsonl.gz"
    gz.write_bytes(_gzip.compress(plain.read_bytes()))
    for path in (plain, gz):
        assert score_file(scn, path, controller="c") == mem
