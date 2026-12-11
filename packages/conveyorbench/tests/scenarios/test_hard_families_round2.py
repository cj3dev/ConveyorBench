"""Independent graph regressions from Opus's round-one review (public key)."""

import itertools
from collections import Counter
from copy import deepcopy

import pytest
from conveyorbench.scenarios import generate
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.fairness import halting_intervals, max_window_union
from conveyorbench.scenarios.generated_checks import generated_errors

FAULTS = {"SEGMENT_FAULT_START", "DIVERTER_STUCK_START", "CHUTE_BLOCK_START"}


def unreachable(layout, active):
    """Independent fixed-point reachability, returning worst class destination cut."""
    nodes = {n["id"]: n for n in layout["nodes"]}
    segments = {s["id"]: s for s in layout["segments"]}
    roots = {segments[n["out"]]["to"] for n in nodes.values() if n["kind"] == "INDUCT"}
    destinations = {n["dest"] for n in nodes.values() if n["kind"] == "CHUTE"}
    removed = {e["seg"] for e in active if e["kind"] == "SEGMENT_FAULT_START"}
    removed.update(s for e in active if e["kind"] == "LOCKOUT_START" for s in e["segments"])
    blocked = {e["chute"] for e in active if e["kind"] == "CHUTE_BLOCK_START"}
    forced = {
        e["node"]: nodes[e["node"]]["exits"][e["exit"]] for e in active if e["kind"] == "DIVERTER_STUCK_START"
    }
    worst = 0
    for hazmat, heavy in ((False, False), (True, False), (False, True), (True, True)):
        reached = set(roots)
        while True:
            following = reached | {
                s["to"]
                for s in segments.values()
                if s["from"] in reached
                and s["id"] not in removed
                and (s["from"] not in forced or forced[s["from"]] == s["id"])
                and not (hazmat and "no_hazmat" in s.get("tags", []))
                and not (heavy and "light_duty" in s.get("tags", []))
            }
            if following == reached:
                break
            reached = following
        served = {
            n["dest"]
            for n in nodes.values()
            if n["kind"] == "CHUTE" and n["id"] in reached and n["id"] not in blocked
        }
        worst = max(worst, len(destinations - served))
    return worst, len(destinations)


def independent_halts(s):
    ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
    starts = [e for e in s["events"] if e["kind"] in FAULTS | {"LOCKOUT_START"}]
    edges = sorted({e["t"] for e in starts} | {ends[e["event"]] for e in starts})
    intervals = []
    for a, b in itertools.pairwise(edges):
        active = [e for e in starts if e["t"] <= a < ends[e["event"]]]
        cut, total = unreachable(s["layout"], active)
        if 2 * cut >= total:
            if intervals and intervals[-1][1] == a:
                intervals[-1] = intervals[-1][0], b
            else:
                intervals.append((a, b))
    return intervals


def draw(split, index):
    return generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index, public_practice=split != "dev")


@pytest.mark.parametrize("split,index", [("dev", 480), ("hidden-shift", 683), ("hidden-shift", 579)])
def test_reviewed_combined_and_half_cuts_are_capped(split, index):
    s = draw(split, index)
    actual = independent_halts(s)
    assert max((b - a for a, b in actual), default=0) <= 120
    assert halting_intervals(s["layout"], s["events"]) == actual
    base = s["provenance"]["params"]["base_rate"]
    recovery = (120000 + 999 - base) // (1000 - base)
    assert max_window_union(actual, recovery) <= 120


def exact_half_layout():
    return {
        "nodes": [
            {"kind": "INDUCT", "id": "I", "out": "in", "queue_capacity": 160},
            {"kind": "MERGE", "id": "M"},
            {"kind": "CHUTE", "id": "C1", "dest": "D1"},
            {"kind": "CHUTE", "id": "C2", "dest": "D2"},
        ],
        "segments": [
            {"id": "in", "from": "I", "to": "M"},
            {"id": "one", "from": "M", "to": "C1"},
            {"id": "two", "from": "M", "to": "C2"},
        ],
    }


def test_exact_half_cut_counts_and_end_start_boundary_is_half_open():
    layout = exact_half_layout()
    events = [
        {"kind": "LOCKOUT_START", "event": "M1", "t": 10, "segments": ["one"]},
        {"kind": "LOCKOUT_END", "event": "M1", "t": 50},
        {"kind": "CHUTE_BLOCK_START", "event": "F", "t": 50, "chute": "C2"},
        {"kind": "CHUTE_BLOCK_END", "event": "F", "t": 80},
    ]
    assert halting_intervals(layout, events) == [(10, 80)]


def test_halt_durations_have_spread_and_fault_starts_are_distinct():
    durations = []
    for split, index in (("dev", 2), ("dev", 19), ("hidden-shift", 683), ("hidden-shift", 579)):
        s = draw(split, index)
        ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
        halts = independent_halts(s)
        faults = [e for e in s["events"] if e["kind"] in FAULTS]
        assert len({e["t"] for e in faults}) == len(faults)
        for e in faults:
            if any(e["t"] < b and ends[e["event"]] > a for a, b in halts):
                durations.append(ends[e["event"]] - e["t"])
    assert durations and all(60 <= d <= 120 for d in durations)
    assert len(set(durations)) > 1


@pytest.mark.parametrize("index", [3, 480])
def test_disrupt_booking_cap_and_lint_enforcement(index):
    s = draw("dev", index)
    capacity = Counter()
    for n in s["layout"]["nodes"]:
        if n["kind"] == "CHUTE":
            capacity[n["dest"]] += n["capacity"]
    cohorts = Counter((e["dest"], e["due_truck"]) for e in s["events"] if e["kind"] == "ARRIVAL")
    assert all(count <= capacity[dest] for (dest, _), count in cohorts.items())
    mutated = deepcopy(s)
    arrivals = [e for e in mutated["events"] if e["kind"] == "ARRIVAL"]
    dest = next(d for d, cap in capacity.items() if cap == 100)
    for e in arrivals[:101]:
        e.update(dest=dest, due_truck=1)
    assert any("booking capacity" in e for e in generated_errors(mutated))


def test_halting_durations_match_the_new_per_event_keyed_stream():
    from conveyorbench.rng import KeyedRng

    s = draw("hidden-shift", 683)
    root = KeyedRng(DEV_KEY, "factorybench/0.1/hidden-shift/DISRUPT/683")
    attempt = s["provenance"]["params"]["generation_attempt"]
    if attempt:
        root = root.fork(f"retry-{attempt}")
    rng = root.fork("disruptions").fork("halt-durations")
    ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
    halts = independent_halts(s)
    checked = 0
    for e in s["events"]:
        if e["kind"] in FAULTS and any(e["t"] < b and ends[e["event"]] > a for a, b in halts):
            assert ends[e["event"]] - e["t"] == rng.fork(e["event"]).randint(60, 120)
            checked += 1
    assert checked > 1


def test_lint_rejects_reintroduced_combined_maintenance_cut_and_aligned_starts():
    s = draw("dev", 480)
    fault = next(e for e in s["events"] if e["kind"] == "DIVERTER_STUCK_START" and e["node"] == "DV5")
    end = next(e for e in s["events"] if e.get("event") == fault["event"] and e["kind"].endswith("_END"))
    # Original review example: DV5 plus maintenance cut five of nine destinations.
    fault["t"], end["t"] = 2812, 3014
    assert any("halting duration" in e for e in generated_errors(s))
    s = draw("dev", 19)
    faults = [e for e in s["events"] if e["kind"] in FAULTS]
    delta = faults[0]["t"] - faults[1]["t"]
    for e in s["events"]:
        if e.get("event") == faults[1]["event"]:
            e["t"] += delta
    assert any("starts must be distinct" in e for e in generated_errors(s))


def test_exact_half_fault_gets_keyed_cap_and_rolling_budget():
    from conveyorbench.rng import KeyedRng
    from conveyorbench.scenarios.fairness import bound_induction_halts, is_induction_halt

    layout = exact_half_layout()
    events = [
        {"kind": "CHUTE_BLOCK_START", "event": "Half", "t": 50, "chute": "C2"},
        {"kind": "CHUTE_BLOCK_END", "event": "Half", "t": 389, "chute": "C2"},
    ]
    assert is_induction_halt(layout, events[0])  # Fails first on strict-majority classification.
    rng = KeyedRng(DEV_KEY, "review-exact-half")
    expected = rng.fork("Half").randint(60, 120)
    bound_induction_halts(layout, events, 600, 1000, rng)
    assert events[1]["t"] - events[0]["t"] == expected
    assert halting_intervals(layout, events) == independent_halts({"layout": layout, "events": events})
    assert max_window_union(halting_intervals(layout, events), 300) <= 120


def test_combined_subcap_cut_consumes_the_rolling_budget():
    from conveyorbench.rng import KeyedRng
    from conveyorbench.scenarios.fairness import bound_induction_halts

    layout = exact_half_layout()
    layout["nodes"].extend(
        [
            {"kind": "PASS", "id": "P"},
            {"kind": "CHUTE", "id": "C3", "dest": "D3"},
        ]
    )
    layout["segments"].extend(
        [
            {"id": "three", "from": "P", "to": "C3"},
            {"id": "main", "from": "M", "to": "P"},
        ]
    )
    for seg in layout["segments"]:
        if seg["id"] in {"one", "two"}:
            seg["from"] = "P"
    events = [
        {"kind": "LOCKOUT_START", "event": "Maint", "t": 0, "segments": ["one"]},
        {"kind": "LOCKOUT_END", "event": "Maint", "t": 300},
        {"kind": "CHUTE_BLOCK_START", "event": "Together", "t": 50, "chute": "C2"},
        {"kind": "CHUTE_BLOCK_END", "event": "Together", "t": 130, "chute": "C2"},
        {"kind": "SEGMENT_FAULT_START", "event": "Alone", "t": 200, "seg": "main"},
        {"kind": "SEGMENT_FAULT_END", "event": "Alone", "t": 280, "seg": "main"},
    ]
    assert halting_intervals(layout, events) == [(50, 130), (200, 280)]
    assert max_window_union(halting_intervals(layout, events), 300) == 160
    bound_induction_halts(layout, events, 600, 1000, KeyedRng(DEV_KEY, "review-combined-budget"))
    actual = independent_halts({"layout": layout, "events": events})
    assert max_window_union(actual, 300) <= 120
    assert len({e["t"] for e in events if e["kind"] in FAULTS}) == 2
