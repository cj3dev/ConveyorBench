from __future__ import annotations

import copy

import pytest
from conveyorbench.engine import ScenarioError, load_scenario


def rejects(raw: dict, rule: str) -> None:
    with pytest.raises(ScenarioError, match=rule):
        load_scenario(raw)


def test_rule_1_segment_producer_and_consumer(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["layout"]["nodes"][0]["out"] = "s2"
    rejects(raw, "rule 1")


def test_rule_2_wrong_node_degrees(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["layout"]["nodes"][1]["in"] = ["s1"]
    rejects(raw, "rule 2")


def test_rule_3_destination_chute_bijection(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["destinations"][0]["chutes"] = []
    rejects(raw, "rule 3")


def test_rule_4_cycle_requires_merge(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["layout"]["nodes"][1] = {"id": "M1", "kind": "PASS", "in": "sloop", "out": "s2", "xy": [1, 0]}
    raw["layout"]["segments"][0]["to"] = "DV1"
    raw["layout"]["nodes"][2]["in"] = "s1"
    rejects(raw, "rule 4|rule 1|rule 2")


def test_rule_5_is_linter_only_and_not_enforced_at_load(scenario_dict):
    # Spec 03 section 3.1: rule 5 (default path ends in a cycle, chutes reachable) is checked by the
    # scenario linter, so the engine must accept a layout whose default path ends at a chute.
    raw = copy.deepcopy(scenario_dict)
    raw["layout"]["nodes"][2]["default_exit"] = 1
    load_scenario(raw)


def test_rule_7_global_duplicate_ids(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["layout"]["zones"][0]["id"] = "s1"
    rejects(raw, "rule 7")


def test_event_unknown_id(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["events"] = [{"t": 1, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "nope"}]
    rejects(raw, "event unknown id")


@pytest.mark.parametrize("new_tick", [4, 8])
def test_truck_update_cannot_move_earlier_or_cross_horizon(scenario_dict, new_tick):
    raw = copy.deepcopy(scenario_dict)
    raw["events"] = [{"t": 1, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": new_tick}]
    rejects(raw, "TRUCK_UPDATE")


def test_truck_update_cannot_reorder(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["events"] = [{"t": 1, "kind": "TRUCK_UPDATE", "dest": "D1", "index": 0, "departs_at": 7}]
    rejects(raw, "TRUCK_UPDATE.*order")


def test_stuck_windows_cannot_overlap(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["events"] = [
        {"t": 1, "kind": "DIVERTER_STUCK_START", "event": "F1", "node": "DV1", "exit": 0},
        {"t": 2, "kind": "DIVERTER_STUCK_START", "event": "F2", "node": "DV1", "exit": 1},
        {"t": 3, "kind": "DIVERTER_STUCK_END", "event": "F1", "node": "DV1"},
    ]
    rejects(raw, "overlapping DIVERTER_STUCK")


def test_events_are_canonically_ordered(scenario_dict):
    raw = copy.deepcopy(scenario_dict)
    raw["events"] = [
        {
            "t": 2,
            "kind": "ARRIVAL",
            "item": 2,
            "dock": "IN1",
            "dest": "D1",
            "prio": "STANDARD",
            "hazmat": False,
            "weight": "L",
            "due_truck": 0,
        },
        {
            "t": 2,
            "kind": "ARRIVAL",
            "item": 1,
            "dock": "IN1",
            "dest": "D1",
            "prio": "STANDARD",
            "hazmat": False,
            "weight": "L",
            "due_truck": 0,
        },
    ]
    scenario = load_scenario(raw)
    assert [e["item"] for e in scenario.events_by_tick[2]] == [1, 2]
