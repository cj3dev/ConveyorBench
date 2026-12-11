"""Fairness rules: regressions for halts, bookings, FIFO and physical storage."""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.feasibility import feasibility_lower_bounds
from conveyorbench.scenarios.generated_checks import generated_errors

ROOT = Path(__file__).resolve().parents[4]


def dev(family, index=1):
    return json.loads((ROOT / f"scenarios/dev/dev-{family}-{index:03d}.json").read_bytes())


def test_halt_detection_is_structural_and_class_safe():
    rules = importlib.import_module("conveyorbench.scenarios.fairness")
    s = dev("disrupt")
    layout = deepcopy(s["layout"])
    # Renaming every entity must preserve the classification.
    event = {"kind": "SEGMENT_FAULT_START", "seg": "SMain0"}
    assert rules.is_induction_halt(layout, event)
    renamed = json.loads(json.dumps(layout).replace('"SMain0"', '"renamed_segment"'))
    assert rules.is_induction_halt(renamed, event | {"seg": "renamed_segment"})
    first = next(n for n in layout["nodes"] if n["id"] == "DV1")
    feed = next(i for i, seg in enumerate(first["exits"]) if seg.startswith("SC"))
    assert rules.is_induction_halt(layout, {"kind": "DIVERTER_STUCK_START", "node": "DV1", "exit": feed})
    assert not rules.is_induction_halt(layout, {"kind": "CHUTE_BLOCK_START", "chute": "C01"})


def test_generated_halts_fit_minimum_slack_and_rolling_recovery_budget():
    s = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=2)
    ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
    # This public draw had a >230-tick first-diverter chute halt.
    first = next(n for n in s["layout"]["nodes"] if n["id"] == "DV1")
    for e in s["events"]:
        halt = e["kind"] == "SEGMENT_FAULT_START" and e["seg"] == "SMain0"
        halt |= (
            e["kind"] == "DIVERTER_STUCK_START"
            and e["node"] == "DV1"
            and first["exits"][e["exit"]].startswith("SC")
        )
        if halt:
            assert ends[e["event"]] - e["t"] <= 120
    rules = importlib.import_module("conveyorbench.scenarios.fairness")
    cap, window = rules.halt_limits(s["layout"], s["provenance"]["params"]["base_rate"])
    intervals = rules.halting_intervals(s["layout"], s["events"])
    assert cap <= 120
    assert rules.max_window_union(intervals, window) <= cap


def test_surge_uses_original_slack_bookings():
    s = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=12)
    from conveyorbench.scenarios.lint import free_flow_transit

    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in s["trucks"]}
    for e in s["events"]:
        if e["kind"] != "ARRIVAL":
            continue
        transit = free_flow_transit(s["layout"], e["dock"], e["dest"], e)
        assert trucks[e["dest"], e["due_truck"]] >= e["t"] + transit + 120
        assert trucks.get((e["dest"], e["due_truck"] - 1), -1) < e["t"] + transit + 240


def test_linter_rejects_excess_halt_union_and_booking_caps():
    s = dev("disrupt", 2)
    s["events"] = [
        e for e in s["events"] if not e["kind"].startswith(("SEGMENT_FAULT", "DIVERTER_STUCK", "CHUTE_BLOCK"))
    ]
    s["provenance"]["params"]["faults"] = 2
    for i, start in enumerate((500, 621)):
        s["events"].extend(
            [
                {"kind": "SEGMENT_FAULT_START", "t": start, "event": f"F{i}", "seg": "SMain0"},
                {"kind": "SEGMENT_FAULT_END", "t": start + 120, "event": f"F{i}", "seg": "SMain0"},
            ]
        )
    assert any("halting union" in e for e in generated_errors(s))
    for e in s["events"]:
        if e.get("event") == "F0" and e["kind"].endswith("END"):
            e["t"] += 1
    assert any("halting duration" in e for e in generated_errors(s))
    s = dev("disrupt")
    arrivals = [e for e in s["events"] if e["kind"] == "ARRIVAL"]
    dest = next(d["id"] for d in s["destinations"] if len(d["chutes"]) == 1)
    for e in arrivals[:101]:
        e.update(dest=dest, due_truck=1)
    assert any("booking capacity" in e for e in generated_errors(s))


def tiny():
    return {
        "horizon": 400,
        "objectives": {
            "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
            "refused_max_per_mille": 10,
            "missort_max_per_mille": 5,
        },
        "layout": {
            "nodes": [
                {"id": "I", "kind": "INDUCT", "queue_capacity": 2, "out": "in"},
                {"id": "M", "kind": "MERGE", "out": "main", "in": ["in", "loop"]},
                {"id": "V", "kind": "DIVERT", "in": "main", "exits": ["feed", "loop"], "default_exit": 1},
                {"id": "C", "kind": "CHUTE", "dest": "D", "in": "feed", "capacity": 1},
            ],
            "segments": [
                {"id": "in", "from": "I", "to": "M", "length": 1},
                {"id": "main", "from": "M", "to": "V", "length": 1},
                {"id": "feed", "from": "V", "to": "C", "length": 1},
                {"id": "loop", "from": "V", "to": "M", "length": 2},
            ],
        },
        "trucks": [{"dest": "D", "index": 0, "departs_at": 300}],
        "events": [],
    }


def arrival(i, tick=0):
    return {
        "kind": "ARRIVAL",
        "item": i,
        "t": tick,
        "dock": "I",
        "dest": "D",
        "due_truck": 0,
        "prio": "EXPRESS",
        "hazmat": False,
        "weight": "L",
    }


def test_stuck_exit_wait_is_part_of_shortest_path_bound():
    s = tiny()
    s["trucks"][0]["departs_at"] = 20
    s["events"] = [
        arrival(1),
        {"kind": "DIVERTER_STUCK_START", "event": "F", "node": "V", "exit": 1, "t": 0},
        {"kind": "DIVERTER_STUCK_END", "event": "F", "node": "V", "t": 50},
    ]
    assert feasibility_lower_bounds(s)["late_or_lost"]["EXPRESS"] == 1


def test_fifo_bound_includes_preceding_ineligible_items():
    s = tiny()
    s["layout"]["nodes"][0]["queue_capacity"] = 100
    s["layout"]["nodes"][-1]["capacity"] = 100
    s["trucks"] += [{"dest": "D", "index": 1, "departs_at": 450}]
    s["trucks"][0]["departs_at"] = 10
    s["events"] = [arrival(i) | {"due_truck": 1} for i in range(1, 31)] + [arrival(31)]
    assert feasibility_lower_bounds(s)["late_or_lost"]["EXPRESS"] == 1


def test_storage_cannot_be_created_by_zero_transit_or_ineligible_bookings():
    s = tiny()
    # Eight live parcels, one bin slot, five belt slots, two dock slots fit;
    # the ninth forces a refusal or missort even with zero transit.
    s["events"] = [arrival(i, i) for i in range(1, 10)]
    b = feasibility_lower_bounds(s)
    assert b["storage_losses"] == 1
    s["layout"]["segments"][-1]["length"] += 1
    assert feasibility_lower_bounds(s)["storage_losses"] == 0


@pytest.mark.parametrize("index", range(1, 9))
def test_nominal_bytes_unchanged(index):
    s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
    assert canonical_json(s) + b"\n" == (ROOT / f"scenarios/dev/dev-nominal-{index:03d}.json").read_bytes()
    assert lint(s) == []


def test_capacity_spillover_cascades_without_changing_demand():
    from conveyorbench.scenarios.demand import cap_truck_bookings

    s = tiny()
    s["layout"]["nodes"][-1]["capacity"] = 2
    arrivals = [arrival(i, i) for i in range(1, 8)]
    before = deepcopy(arrivals)
    assert cap_truck_bookings(arrivals, s["layout"]) == 5
    assert [e["due_truck"] for e in arrivals] == [0, 0, 1, 1, 2, 2, 3]
    assert [e | {"due_truck": 0} for e in arrivals] == before


def test_dock_local_overflow_cannot_use_another_docks_empty_queue():
    s = tiny()
    s["layout"]["nodes"].append({"id": "J", "kind": "INDUCT", "out": "other", "queue_capacity": 100})
    s["layout"]["segments"].append({"id": "other", "from": "J", "to": "M", "length": 1})
    s["layout"]["nodes"][-2]["capacity"] = 100
    s["events"] = [arrival(i, i) for i in range(1, 11)] + [
        {"kind": "SEGMENT_FAULT_START", "event": "F", "seg": "in", "t": 0},
        {"kind": "SEGMENT_FAULT_END", "event": "F", "seg": "in", "t": 50},
    ]
    assert feasibility_lower_bounds(s)["refused"] == 7


def test_storage_counts_ineligible_inventory_and_allows_dump_budget():
    from conveyorbench.scenarios.feasibility import feasibility_errors

    s = tiny()
    s["trucks"][0]["departs_at"] = 450
    s["events"] = [arrival(i, i) for i in range(1, 10)]
    assert feasibility_lower_bounds(s)["storage_losses"] == 1
    assert any("finite storage" in e for e in feasibility_errors(s))
    s["objectives"]["missort_max_per_mille"] = 112  # floor(9*.112) = 1
    assert not any("finite storage" in e for e in feasibility_errors(s))


def test_window_union_matches_tick_enumeration_including_overlap_and_edges():
    from conveyorbench.scenarios.fairness import max_window_union

    for intervals in ([(0, 4), (2, 6)], [(0, 4), (7, 10)], [(3, 4), (4, 8), (3, 8)]):
        occupied = {t for a, b in intervals for t in range(a, b)}
        for window in range(1, 15):
            exact = max(sum(t in occupied for t in range(a, a + window)) for a in range(-15, 16))
            assert max_window_union(intervals, window) == exact


def test_unknown_destination_cannot_trigger_unbounded_booking_walk():
    s = dev("surge")
    e = next(e for e in s["events"] if e["kind"] == "ARRIVAL")
    e.update(dest="C01", due_truck=10**30)
    s["trucks"].append({"dest": "C01", "index": 10**30, "departs_at": 0})
    assert any("booking rule" in error for error in generated_errors(s))
