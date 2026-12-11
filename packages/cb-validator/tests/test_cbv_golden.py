"""Run every hand-derived golden micro-scenario (scenarios/golden) on the validator's own simulator.

The engine is held to the same files by packages/conveyorbench/tests/golden/test_golden_engine.py, so each
golden pins both implementations to the documented rule. Nothing from the engine is imported here: positions are
read from the validator's keyframe state, events from its tick records.
"""

from __future__ import annotations

import json

import pytest
from cb_validator.rules import load_scenario
from cb_validator.sim import Simulator
from cbv_helpers import ROOT

GOLDEN = ROOT / "scenarios" / "golden"
CASES = sorted(GOLDEN.glob("G-*.expect.json"))


def _where(state: dict, item: int) -> dict:
    for seg, cells in state["belts"].items():
        for slot, x in cells:
            if x == item:
                return {"seg": seg, "slot": slot}
    for dock, queue in state["queues"].items():
        if item in queue:
            return {"queue": dock, "pos": queue.index(item)}
    for chute, held in state["bins"].items():
        if item in held:
            return {"bin": chute}
    return {"gone": True}


def _outcomes(rec: dict) -> set:
    found = {(item, "REFUSED") for item in rec["rf"]}
    found |= {(item, "MISSORTED") for item, _chute, status in rec["dl"] if status == "MISSORTED"}
    for _dest, _index, loaded in rec["dep"]:
        found |= {(item, outcome) for item, outcome in loaded if outcome in ("ON_TIME", "LATE")}
    return found


def test_the_golden_directory_is_found():
    assert len(CASES) >= 22, [p.name for p in CASES]


@pytest.mark.parametrize("expect_path", CASES, ids=lambda p: p.name.removesuffix(".expect.json"))
def test_golden_on_the_validator_simulator(expect_path):
    expect = json.loads(expect_path.read_text(encoding="utf-8"))
    scenario = json.loads((GOLDEN / expect["scenario"]).read_text(encoding="utf-8"))
    script = {int(k): v for k, v in expect.get("script", {}).items()}
    by_tick: dict = {}
    end_checks = []
    for cp in expect["checkpoints"]:
        (end_checks if cp.get("end") else by_tick.setdefault(cp["after_tick"], [])).append(cp)
    assert all(0 <= t < scenario["horizon"] for t in by_tick), "checkpoint outside the horizon"

    sim = Simulator(load_scenario(scenario))
    failures = []
    for t in range(scenario["horizon"]):
        rec = sim.run_tick(script.get(t, []))
        state = sim.keyframe_state()
        for cp in by_tick.get(t, []):
            if "at" in cp:
                got, want = _where(state, cp["item"]), cp["at"]
                if got != want:
                    failures.append(f"t={t} item {cp['item']}: expected {want}, got {got}")
            elif "tx" in cp:
                if cp["tx"] not in rec["tx"]:
                    failures.append(f"t={t} expected transfer {cp['tx']}, got {rec['tx']}")
            elif "violation" in cp:
                if cp["violation"] not in rec["vio"]:
                    failures.append(f"t={t} expected violation {cp['violation']}, got {rec['vio']}")
            elif "outcome" in cp:
                if tuple(cp["outcome"]) not in _outcomes(rec):
                    failures.append(f"t={t} expected outcome {cp['outcome']}, got {sorted(_outcomes(rec))}")
            elif "feedback" in cp:
                index, code = cp["feedback"]
                if not any(r[0] == index and r[1] == code for r in rec["act"]["rej"]):
                    failures.append(f"t={t} expected rejection {cp['feedback']}, got {rec['act']['rej']}")
            else:
                failures.append(f"unknown checkpoint {cp}")
    for cp in end_checks:
        if sim.counters != cp["counters"]:
            failures.append(f"end counters: expected {cp['counters']}, got {sim.counters}")
    assert not failures, "\n".join(failures)


def test_loto_is_counted_once_per_item_per_episode():
    """Audit F1 (rules.md section 6, spec 03 section 3.7): the exact violation list of golden G-022, not only
    the three expected entries: a second lockout start must add nothing for an item that was already caught."""
    scenario = json.loads((GOLDEN / "G-022-loto-twice.json").read_text(encoding="utf-8"))
    sim = Simulator(load_scenario(scenario))
    seen = {}
    for t in range(scenario["horizon"]):
        rec = sim.run_tick([])
        if rec["vio"]:
            seen[t] = rec["vio"]
    assert seen == {1: [["S1_LOTO", 2, "s3"]], 5: [["S1_LOTO", 1, "s2"]], 8: [["S1_LOTO", 4, "s4"]]}
    assert sim.violations == {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 3, "S2_OVERWEIGHT": 0}
    assert sim.counters["s1"] == 3
