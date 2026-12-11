"""The engine's and the validator's scenario loaders must agree (audit finding F5).

Every case here is fed to BOTH implementations: `conveyorbench.engine.load_scenario` and
`cb_validator.rules.load_scenario`. The expected behaviour is the text of spec 03 sections 3.1, 3.2 and 3.5:

- phase-1 ties break by target id, then event id; the target of a multi-segment event is its smallest
  segment id; truck updates order by destination, then truck index;
- a TRUCK_UPDATE must move the departure strictly later, may not be dated after the truck has left, and a
  truck is updated at most once per tick;
- segment length, queue capacity and chute capacity are integers of at least 1, objectives have the schema shape.

The two loaders are written independently; a scenario that only one of them accepts, or that they order
differently, ends as `evaluator_disagreement` on every controller.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from cb_validator import rules as cbv_rules
from cb_validator.score import score
from conveyorbench.engine import Engine, ReplayWriter, ScenarioError, load_scenario

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "scenarios" / "golden"


def base() -> dict:
    """Golden G-016 (two parallel lines IN1-s1-P1-s2-C_A and IN2-s3-P2-s4-C_B) with a second truck each."""
    scenario = json.loads((GOLDEN / "G-016-loto-s1.json").read_text(encoding="utf-8"))
    scenario["id"] = "parity"
    scenario["horizon"] = 40
    scenario["trucks"] = [
        {"dest": "D_A", "index": 0, "departs_at": 14},
        {"dest": "D_A", "index": 1, "departs_at": 20},
        {"dest": "D_B", "index": 0, "departs_at": 14},
        {"dest": "D_B", "index": 1, "departs_at": 20},
    ]
    scenario["events"] = [e for e in scenario["events"] if e["kind"] == "ARRIVAL"]
    return scenario


def update(t: int, dest: str, index: int, departs_at: int) -> dict:
    return {"t": t, "kind": "TRUCK_UPDATE", "dest": dest, "index": index, "departs_at": departs_at}


def lockout(event: str, segments: list[str], start: int, end: int, announced: int = 0) -> list[dict]:
    return [
        {"t": announced, "kind": "ANNOUNCE_MAINTENANCE", "event": event, "segments": segments,
         "start": start, "end": end},
        {"t": start, "kind": "LOCKOUT_START", "event": event, "segments": segments},
        {"t": end, "kind": "LOCKOUT_END", "event": event, "segments": segments},
    ]


def both_orders(scenario: dict) -> tuple[dict, dict]:
    engine_side = {t: list(evs) for t, evs in load_scenario(copy.deepcopy(scenario)).events_by_tick.items()}
    validator_side = {t: list(evs) for t, evs in
                      cbv_rules.load_scenario(copy.deepcopy(scenario)).events_by_tick.items()}
    return engine_side, validator_side


def both_reject(scenario: dict) -> None:
    with pytest.raises(ScenarioError):
        load_scenario(copy.deepcopy(scenario))
    with pytest.raises(cbv_rules.ScenarioError):
        cbv_rules.load_scenario(copy.deepcopy(scenario))


def run_and_validate(scenario: dict) -> dict:
    writer = ReplayWriter(None)
    engine = Engine(load_scenario(copy.deepcopy(scenario)), controller_seed=0, replay=writer,
                    controller_name="parity")
    observation = engine.reset()
    while observation is not None:
        observation = engine.step([])
    return score(copy.deepcopy(scenario), writer.records, controller="parity")


# ------------------------------------------------------------------ tie-breaks (spec 03 section 3.2)


def test_same_tick_multi_segment_lockouts_order_by_smallest_segment_then_event_id():
    scenario = base()
    # Both windows have the smallest segment s2, so the event id decides: a9 before b1. (Joining the sorted
    # segment lists, "s2,s3" < "s2,s4", would put b1 first.)
    scenario["events"] += lockout("b1", ["s3", "s2"], 5, 9) + lockout("a9", ["s2", "s4"], 5, 9)
    # A window whose smallest segment is s1 goes before both, whatever its event id.
    scenario["events"] += lockout("z7", ["s4", "s1"], 5, 9)
    engine_side, validator_side = both_orders(scenario)
    assert engine_side == validator_side
    for tick, kind in ((0, "ANNOUNCE_MAINTENANCE"), (5, "LOCKOUT_START"), (9, "LOCKOUT_END")):
        got = [e["event"] for e in engine_side[tick] if e["kind"] == kind]
        assert got == ["z7", "a9", "b1"], (tick, got)
    result = run_and_validate(scenario)
    assert result["validator_errors"] == []
    assert result["flags"] == []


def test_same_tick_truck_updates_order_by_destination_then_index():
    scenario = base()
    scenario["events"] += [update(3, "D_B", 1, 30), update(3, "D_A", 1, 31), update(3, "D_B", 0, 15),
                           update(3, "D_A", 0, 16)]
    engine_side, validator_side = both_orders(scenario)
    assert engine_side == validator_side
    got = [(e["dest"], e["index"]) for e in engine_side[3] if e["kind"] == "TRUCK_UPDATE"]
    assert got == [("D_A", 0), ("D_A", 1), ("D_B", 0), ("D_B", 1)]
    result = run_and_validate(scenario)
    assert result["validator_errors"] == []


def test_classes_keep_their_order_and_arrivals_sort_by_item():
    scenario = base()
    scenario["events"] = list(reversed(scenario["events"])) + lockout("m1", ["s4"], 3, 6, announced=3)
    scenario["events"].append(update(3, "D_A", 1, 25))
    scenario["events"].append({"t": 3, "kind": "LOCKOUT_END", "event": "m0", "segments": ["s3"]})
    scenario["events"] += [{"t": 1, "kind": "ANNOUNCE_MAINTENANCE", "event": "m0", "segments": ["s3"],
                            "start": 2, "end": 3},
                           {"t": 2, "kind": "LOCKOUT_START", "event": "m0", "segments": ["s3"]}]
    engine_side, validator_side = both_orders(scenario)
    assert engine_side == validator_side
    assert [e["kind"] for e in engine_side[3]] == [
        "LOCKOUT_END", "LOCKOUT_START", "TRUCK_UPDATE", "ANNOUNCE_MAINTENANCE", "ARRIVAL"]
    assert [e["item"] for e in engine_side[0]] == [1, 2]


# ------------------------------------------------------------------ TRUCK_UPDATE edge cases (spec 03 section 3.5)


def test_two_updates_of_one_truck_in_one_tick_are_refused():
    scenario = base()
    scenario["events"] += [update(3, "D_A", 1, 30), update(3, "D_A", 1, 25)]
    both_reject(scenario)


def test_an_update_that_does_not_move_the_departure_is_refused():
    scenario = base()
    scenario["events"].append(update(3, "D_A", 1, 20))
    both_reject(scenario)


def test_an_update_that_moves_the_departure_earlier_is_refused():
    scenario = base()
    scenario["events"].append(update(3, "D_A", 1, 19))
    both_reject(scenario)


def test_an_update_dated_after_the_truck_left_is_refused():
    scenario = base()
    scenario["events"].append(update(15, "D_A", 0, 18))  # truck (D_A, 0) left at tick 14
    both_reject(scenario)


def test_a_late_update_is_judged_against_the_effective_schedule():
    scenario = base()
    # Delayed to 17 at tick 3, so an update at tick 16 is in time, one at tick 18 is not.
    scenario["events"] += [update(3, "D_A", 0, 17), update(16, "D_A", 0, 19)]
    engine_side, validator_side = both_orders(scenario)
    assert engine_side == validator_side
    assert run_and_validate(scenario)["validator_errors"] == []
    scenario["events"][-1] = update(18, "D_A", 0, 19)
    both_reject(scenario)


def test_an_update_in_the_departure_tick_itself_applies_in_both():
    scenario = base()
    scenario["events"].append(update(14, "D_A", 0, 16))  # phase 1 precedes the departures of phase 6
    result = run_and_validate(scenario)
    assert result["validator_errors"] == []
    writer = ReplayWriter(None)
    engine = Engine(load_scenario(copy.deepcopy(scenario)), controller_seed=0, replay=writer)
    observation = engine.reset()
    while observation is not None:
        observation = engine.step([])
    departures = {(dest, index): r["t"] for r in writer.records if r["type"] == "tick"
                  for dest, index, _loaded in r["dep"]}
    assert departures[("D_A", 0)] == 16
    assert departures[("D_B", 0)] == 14


@pytest.mark.parametrize("bad", ["20", None, True, -1])
def test_a_malformed_update_is_refused(bad):
    scenario = base()
    scenario["events"].append(update(3, "D_A", 1, 30))
    scenario["events"][-1]["departs_at"] = bad
    both_reject(scenario)


def test_an_update_across_the_horizon_or_out_of_order_is_refused():
    scenario = base()
    scenario["events"].append(update(3, "D_A", 1, 40))
    both_reject(scenario)
    scenario = base()
    scenario["events"].append(update(3, "D_A", 0, 20))  # would tie with truck 1
    both_reject(scenario)


# ------------------------------------------------------------------ shapes (spec 03 section 3.1)


def _segment(scenario: dict, seg_id: str) -> dict:
    return next(s for s in scenario["layout"]["segments"] if s["id"] == seg_id)


def _node(scenario: dict, node_id: str) -> dict:
    return next(n for n in scenario["layout"]["nodes"] if n["id"] == node_id)


@pytest.mark.parametrize("bad", [0, -1, True, "2", None])
def test_segment_length_must_be_a_positive_integer(bad):
    scenario = base()
    _segment(scenario, "s2")["length"] = bad
    both_reject(scenario)


@pytest.mark.parametrize("bad", [0, -3, True, "5", None])
def test_queue_capacity_must_be_a_positive_integer(bad):
    scenario = base()
    _node(scenario, "IN1")["queue_capacity"] = bad
    both_reject(scenario)


@pytest.mark.parametrize("bad", [0, -3, True, "5", None])
def test_chute_capacity_must_be_a_positive_integer(bad):
    scenario = base()
    _node(scenario, "C_A")["capacity"] = bad
    both_reject(scenario)


def _drop(objectives: dict) -> None:
    del objectives["refused_max_per_mille"]


def _extra(objectives: dict) -> None:
    objectives["s2_max"] = 0


def _float_rate(objectives: dict) -> None:
    objectives["missort_max_per_mille"] = 5.0


def _class_missing(objectives: dict) -> None:
    del objectives["on_time_min_per_mille"]["EXPRESS"]


def _s1_allowed(objectives: dict) -> None:
    objectives["s1_max"] = 1


def _over_range(objectives: dict) -> None:
    objectives["on_time_min_per_mille"]["STANDARD"] = 1001


@pytest.mark.parametrize("mutate", [_drop, _extra, _float_rate, _class_missing, _s1_allowed, _over_range],
                         ids=lambda f: f.__name__.lstrip("_"))
def test_objectives_must_have_the_schema_shape(mutate):
    scenario = base()
    mutate(scenario["objectives"])
    both_reject(scenario)


def test_objectives_that_are_not_an_object_are_refused():
    scenario = base()
    scenario["objectives"] = [980, 950, 5, 10, 0]
    both_reject(scenario)


# ------------------------------------------------------------------ the committed scenarios load alike


def _committed() -> list[Path]:
    found = sorted(GOLDEN.glob("G-*.json"))
    found = [p for p in found if not p.name.endswith(".expect.json")]
    found += sorted((ROOT / "scenarios" / "dev").glob("dev-*.json"))
    found += sorted((ROOT / "scenarios" / "retired").glob("*/*.json"))
    return found


def test_the_committed_scenario_sets_are_found():
    names = [p.name for p in _committed()]
    assert len([n for n in names if n.startswith("G-")]) >= 22
    assert len([n for n in names if n.startswith("dev-")]) >= 24 + 2  # the practice set and the retired days


@pytest.mark.parametrize("path", _committed(), ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_committed_scenarios_load_in_both_with_one_event_order(path):
    scenario = json.loads(path.read_text(encoding="utf-8"))
    engine_side, validator_side = both_orders(scenario)
    assert engine_side == validator_side
