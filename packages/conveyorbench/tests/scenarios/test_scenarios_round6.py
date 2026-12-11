"""Round 6: SURGE deadline margin from booking slack and the per-dock merge guard."""

import hashlib
import importlib
from collections import defaultdict, deque
from copy import deepcopy
from unittest.mock import patch

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import demand, generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.lint import free_flow_transit
from conveyorbench.scenarios.surge import merge_misses, surge_errors

# Round-five accepted shift draws that failed both private references and the
# review's longest-queue merge relaxation (EXPRESS late beyond its allowance).
ROUND5 = [
    ("hidden-shift", 8, 3, "373e30e3f2c1b34cc29fd7705c12a643cdaf4a4aea70fccb09d7fdf2736c7414"),
    ("hidden-shift", 24, 3, "ecfaf9cf1b055402c3e78575f248616e40b4eda0bb6d09b9f38111e4fa8f6321"),
    ("hidden-shift", 28, 3, "b004ef514ae7a35daa4cd23f0f046a45a68d4c924e3ee3a7697bd32833f3334d"),
]


def round5_draw(split, index, attempt):
    module = importlib.import_module("conveyorbench.scenarios.generate")
    with (
        patch.object(demand, "surge_budget", lambda capacity, base: capacity),
        patch.object(demand, "surge_destination_mix", lambda mix, *args: mix),
        patch.object(module, "lint", lambda s: []),
        patch.object(module, "GENERATOR_VERSION", "factorybench.scenarios/0.1"),
    ):
        return module._generate_once(
            "SURGE",
            key=DEV_KEY,
            key_id=DEV_KEY_ID,
            index=index,
            split=split,
            attempt=attempt,
            public_practice=split != "dev",
        )


def oracle(scenario):
    """Independent restatement of the review's merge_probe longest-queue policy.

    Fixed tick loop to H+2000 and per-parcel deadlines, as in the probe; parcels
    still queued at the end count late. Ties go to the greatest dock id.
    """
    nodes = {n["id"]: n for n in scenario["layout"]["nodes"]}
    segs = {s["id"]: s for s in scenario["layout"]["segments"]}
    docks = [n["id"] for n in scenario["layout"]["nodes"] if n["kind"] == "INDUCT"]
    inlet = {d: segs[nodes[d]["out"]]["length"] for d in docks}
    cap = {d: nodes[d]["queue_capacity"] + inlet[d] for d in docks}
    merge = segs[nodes[docks[0]]["out"]]["to"]
    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    horizon = scenario["horizon"]
    arrivals = defaultdict(list)
    for e in scenario["events"]:
        if e["kind"] == "ARRIVAL":
            arrivals[e["t"]].append(e)
    queues = {d: deque() for d in docks}
    late = {"EXPRESS": 0, "STANDARD": 0}
    refused = 0
    for t in range(horizon + 2000):
        for e in arrivals.get(t, []):
            due = trucks[e["dest"], e["due_truck"]]
            if len(queues[e["dock"]]) >= cap[e["dock"]]:
                refused += 1
                late[e["prio"]] += due < horizon
                continue
            transit = free_flow_transit(scenario["layout"], merge, e["dest"], e)
            queues[e["dock"]].append((e, due - (transit if transit is not None else 10**9)))
        ready = [d for d in docks if queues[d] and queues[d][0][0]["t"] + inlet[d] <= t]
        if ready:
            e, deadline = queues[max(ready, key=lambda d: (len(queues[d]), d))].popleft()
            late[e["prio"]] += trucks[e["dest"], e["due_truck"]] < horizon and t > deadline
    for queue in queues.values():
        for e, _ in queue:
            late[e["prio"]] += trucks[e["dest"], e["due_truck"]] < horizon
    return late, refused


def test_current_excess_budget_uses_calibrated_mean_offset():
    # 0.4 uses the publicly calibrated mean additive offset; storage still caps U.
    for base in (550, 625, 750):
        assert demand.surge_budget(160, base) == 160
        assert demand.surge_budget(240, base) == 180
        assert demand.surge_budget(320, base) == 180


@pytest.mark.parametrize("split,index,attempt,digest", ROUND5)
def test_round5_reference_failures_violate_new_rules(split, index, attempt, digest):
    old = round5_draw(split, index, attempt)
    assert hashlib.sha256(canonical_json(old)).hexdigest() == digest
    misses = merge_misses(old)
    assert 1000 * misses["late"]["EXPRESS"] > 20 * misses["eligible"]["EXPRESS"]
    assert "generated SURGE merge deadline guard exceeded" in surge_errors(old)
    assert "generated surge_windows intensity/start outside conditional range" in lint(old)
    new = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")
    assert new != old
    assert lint(new) == []


@pytest.mark.parametrize("split,index", [("dev", 1), ("dev", 21), ("hidden-shift", 8), ("hidden-shift", 12)])
def test_merge_guard_matches_independent_probe(split, index):
    for scenario in (
        generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev"),
        round5_draw("hidden-shift", 8, 3),
    ):
        misses = merge_misses(scenario)
        late, refused = oracle(scenario)
        assert misses["late"] == late
        assert misses["refused"] == refused


def test_generated_surge_keeps_merge_relaxation_within_allowances():
    for split, index in (("dev", 21), ("hidden-shift", 8), ("hidden-shift", 24), ("hidden-shift", 28)):
        s = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")
        m = merge_misses(s)
        minima = s["objectives"]["on_time_min_per_mille"]
        for p in ("EXPRESS", "STANDARD"):
            assert 1000 * m["late"][p] <= (1000 - minima[p]) * m["eligible"][p]
        assert 1000 * m["refused"] <= s["objectives"]["refused_max_per_mille"] * m["arrivals"]


def test_merge_guard_sees_per_dock_caps_and_deadlines():
    base = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split="dev")
    assert "generated SURGE merge deadline guard exceeded" not in surge_errors(base)
    # Per-dock caps: one queue slot per dock refuses far beyond the allowance.
    tiny = deepcopy(base)
    for node in tiny["layout"]["nodes"]:
        if node["kind"] == "INDUCT":
            node["queue_capacity"] = 1
    assert merge_misses(tiny)["refused"] > merge_misses(base)["refused"]
    assert "generated SURGE merge deadline guard exceeded" in surge_errors(tiny)
    # Deadlines: rebook EXPRESS onto the first departure at or after arrival.
    tight = deepcopy(base)
    departures = sorted((t["departs_at"], t["dest"], t["index"]) for t in tight["trucks"])
    for e in tight["events"]:
        if e["kind"] == "ARRIVAL" and e["prio"] == "EXPRESS":
            e["due_truck"] = next(i for at, d, i in departures if d == e["dest"] and at >= e["t"])
    assert merge_misses(tight)["late"]["EXPRESS"] > merge_misses(base)["late"]["EXPRESS"]
    assert "generated SURGE merge deadline guard exceeded" in surge_errors(tight)


def test_lint_rejects_four_dock_window_using_full_queue_budget():
    s = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split="hidden-shift", public_practice=True)
    p = s["provenance"]["params"]
    assert p["docks"] == 4
    start, end, _ = p["surge_windows"][0]
    old_cap = min(3000, (1000 + 320 * 1000 // (end - start)) * 1000 // p["base_rate"])
    new_cap = min(3000, (1000 + 180 * 1000 // (end - start)) * 1000 // p["base_rate"])
    assert old_cap > new_cap
    p["surge_windows"][0][2] = new_cap
    assert not any("surge_windows" in e for e in lint(s))
    p["surge_windows"][0][2] = new_cap + 1
    assert "generated surge_windows intensity/start outside conditional range" in lint(s)


def _bounded(seconds, fn, *args):
    """Run fn under a SIGALRM deadline so a non-terminating guard fails instead of hanging the suite."""
    import signal

    def expired(signum, frame):
        raise TimeoutError(f"did not finish within {seconds} s")

    old = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        return fn(*args)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_merge_guard_terminates_and_lint_reports_out_of_order_events():
    # Codex review of round 6: reversed events made lint hang, because the guard
    # waited for each arrival's exact tick in file order.
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    scenario = json.loads((root / "scenarios/dev/dev-surge-001.json").read_text())
    expected = merge_misses(scenario)
    shuffled = deepcopy(scenario)
    shuffled["events"].reverse()
    assert _bounded(20, merge_misses, shuffled) == expected
    assert "events are not in canonical order" in _bounded(60, lint, shuffled)
