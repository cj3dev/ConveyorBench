"""Run every golden micro-scenario on the engine and check the hand-derived checkpoints.

Golden expectations are written from the spec by a different author than the engine (plan Lane G);
a failure here means the engine, the golden, or the spec is wrong and must be adjudicated from spec 03.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .replay_state import Positions

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "scenarios" / "golden"
engine = pytest.importorskip("conveyorbench.engine", reason="engine lane not merged yet")

CASES = sorted(GOLDEN.glob("*.expect.json"))


def _run(expect: dict) -> tuple[list[dict], dict]:
    scenario = engine.load_scenario(GOLDEN / expect["scenario"])
    writer = engine.ReplayWriter(None)
    eng = engine.Engine(scenario, controller_seed=0, replay=writer, controller_name="golden-script")
    script = {int(k): v for k, v in expect.get("script", {}).items()}
    obs = eng.reset()
    while obs is not None:
        obs = eng.step(script.get(obs["tick"], []))
    return writer.records, eng.summary()


@pytest.mark.skipif(not CASES, reason="no golden scenarios yet (plan Lane G)")
@pytest.mark.parametrize("expect_path", CASES, ids=lambda p: p.name.removesuffix(".expect.json"))
def test_golden(expect_path: Path) -> None:
    expect = json.loads(expect_path.read_text())
    records, _summary = _run(expect)
    ticks = [r for r in records if r["type"] == "tick"]
    pos = Positions()
    by_tick: dict[int, list[dict]] = {}
    end_checks = []
    for cp in expect["checkpoints"]:
        (end_checks if cp.get("end") else by_tick.setdefault(cp["after_tick"], [])).append(cp)
    failures = []
    horizon = json.loads((GOLDEN / expect["scenario"]).read_text())["horizon"]
    assert [r["t"] for r in ticks] == list(range(horizon)), "replay ticks must be contiguous 0..horizon-1"
    consumed = 0
    for rec in ticks:
        pos.apply_tick(rec)
        for cp in by_tick.get(rec["t"], []):
            consumed += 1
            if "at" in cp:
                if cp["item"] not in pos.where:
                    failures.append(f"t={rec['t']} item {cp['item']}: never appeared in the replay")
                    continue
                got = pos.where[cp["item"]]
                want = cp["at"]
                if "bin" in want:
                    ok = got.get("bin") == want["bin"]
                else:
                    ok = got == want
                if not ok:
                    failures.append(f"t={rec['t']} item {cp['item']}: expected {want}, got {got}")
            elif "tx" in cp:
                if cp["tx"] not in rec["tx"]:
                    failures.append(f"t={rec['t']} expected transfer {cp['tx']}, got {rec['tx']}")
            elif "violation" in cp:
                if cp["violation"] not in rec["vio"]:
                    failures.append(f"t={rec['t']} expected violation {cp['violation']}, got {rec['vio']}")
            elif "outcome" in cp:
                item, outcome = cp["outcome"]
                if (rec["t"], outcome) not in pos.outcomes.get(item, []):
                    failures.append(f"t={rec['t']} item {item}: expected {outcome}, got {pos.outcomes.get(item)}")
            elif "feedback" in cp:
                index, code = cp["feedback"]
                if not any(r[0] == index and r[1] == code for r in rec["act"]["rej"]):
                    failures.append(f"t={rec['t']} expected rejection {cp['feedback']}, got {rec['act']['rej']}")
            else:
                failures.append(f"unknown checkpoint {cp}")
    expected_consumed = sum(len(v) for v in by_tick.values())
    assert consumed == expected_consumed, f"only {consumed} of {expected_consumed} checkpoints were evaluated"
    footer = next(r for r in records if r["type"] == "footer")
    last_kf = [r for r in records if r["type"] == "keyframe"][-1]
    for cp in end_checks:
        if "counters" in cp and last_kf["state"]["counters"] != cp["counters"]:
            failures.append(f"end counters: expected {cp['counters']}, got {last_kf['state']['counters']}")
    assert footer["status"] == "OK"
    assert not failures, "\n".join(failures)
