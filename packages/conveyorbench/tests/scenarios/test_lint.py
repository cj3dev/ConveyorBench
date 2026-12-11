from copy import deepcopy

import pytest
from conveyorbench.scenarios import generate, lint

KEY = b"0123456789abcdef0123456789abcdef"


@pytest.fixture(scope="module")
def clean():
    scenario = generate("DISRUPT", key=KEY, key_id="test-key", index=5, params={"maintenance": 1})
    assert lint(scenario) == []
    return scenario


def _has(errors, fragment):
    assert any(fragment in error for error in errors), errors


def test_lint_catches_layout_grammar_and_global_ids(clean):
    broken = deepcopy(clean)
    broken["layout"]["segments"][0]["to"] = "missing"
    _has(lint(broken), "unknown consumer")
    broken = deepcopy(clean)
    broken["destinations"][0]["id"] = broken["layout"]["nodes"][0]["id"]
    _has(lint(broken), "globally unique")


def test_lint_catches_each_layout_graph_rule(clean):
    broken = deepcopy(clean)
    chute = next(node for node in broken["layout"]["nodes"] if node["kind"] == "CHUTE")
    chute["kind"] = "PASS"
    chute["out"] = "SMain0"
    chute.pop("capacity")
    chute.pop("dest")
    _has(lint(broken), "degree rule")

    broken = deepcopy(clean)
    broken["destinations"][0]["chutes"] = []
    _has(lint(broken), "schema $.destinations[0].chutes")

    broken = deepcopy(clean)
    chute = next(node for node in broken["layout"]["nodes"] if node["kind"] == "CHUTE")
    feed = next(seg for seg in broken["layout"]["segments"] if seg["to"] == chute["id"])
    chute.update({"kind": "PASS", "out": "BadCycle"})
    chute.pop("capacity")
    chute.pop("dest")
    producer = next(node for node in broken["layout"]["nodes"] if node["id"] == feed["from"])
    broken["layout"]["segments"].append(
        {
            "id": "BadCycle",
            "from": chute["id"],
            "to": producer["id"],
            "length": 1,
            "zone": "ZMain",
            "tags": [],
            "power": 1,
            "path": [chute["xy"], [producer["xy"][0], chute["xy"][1]], producer["xy"]],
        }
    )
    _has(lint(broken), "cycle without a MERGE")

    broken = deepcopy(clean)
    chute = next(node for node in broken["layout"]["nodes"] if node["kind"] == "CHUTE")
    feed = next(seg for seg in broken["layout"]["segments"] if seg["to"] == chute["id"])
    feed["to"] = "M0"
    _has(lint(broken), "unreachable")

    broken = deepcopy(clean)
    divert = next(node for node in broken["layout"]["nodes"] if node["kind"] == "DIVERT")
    divert["default_exit"] = next(i for i, seg_id in enumerate(divert["exits"]) if seg_id.startswith("SC"))
    _has(lint(broken), "does not end in a cycle")


def test_lint_catches_bad_viewer_geometry(clean):
    broken = deepcopy(clean)
    broken["layout"]["segments"][0]["path"][0] = [999, 999]
    _has(lint(broken), "path endpoints")
    broken = deepcopy(clean)
    broken["layout"]["segments"][0]["path"] = [[0, 0], [1, 1]]
    _has(lint(broken), "axis-aligned")


def test_lint_catches_restricted_default_and_stuck_routes(clean):
    broken = deepcopy(clean)
    first_divert = next(node for node in broken["layout"]["nodes"] if node["kind"] == "DIVERT")
    default_seg = first_divert["exits"][first_divert["default_exit"]]
    next(seg for seg in broken["layout"]["segments"] if seg["id"] == default_seg)["tags"] = ["no_hazmat"]
    _has(lint(broken), "default path")

    broken = deepcopy(clean)
    express = next(seg for seg in broken["layout"]["segments"] if "no_hazmat" in seg["tags"])
    node = next(node for node in broken["layout"]["nodes"] if express["id"] in node.get("exits", []))
    broken["events"].extend(
        [
            {
                "t": 10,
                "kind": "DIVERTER_STUCK_START",
                "event": "BadStuck",
                "node": node["id"],
                "exit": node["exits"].index(express["id"]),
            },
            {"t": 20, "kind": "DIVERTER_STUCK_END", "event": "BadStuck", "node": node["id"]},
        ]
    )
    _has(lint(broken), "stuck exit")


def test_lint_catches_maintenance_warning_and_interference(clean):
    broken = deepcopy(clean)
    announce = next(event for event in broken["events"] if event["kind"] == "ANNOUNCE_MAINTENANCE")
    announce["t"] = announce["start"] - 1
    _has(lint(broken), "maintenance warning")

    broken = deepcopy(clean)
    announce = next(event for event in broken["events"] if event["kind"] == "ANNOUNCE_MAINTENANCE")
    seg = announce["segments"][0]
    broken["events"].extend(
        [
            {"t": announce["t"] + 1, "kind": "SEGMENT_FAULT_START", "event": "BadFault", "seg": seg},
            {"t": announce["end"] - 1, "kind": "SEGMENT_FAULT_END", "event": "BadFault", "seg": seg},
        ]
    )
    _has(lint(broken), "maintenance interference")

    broken = deepcopy(clean)
    announce = next(event for event in broken["events"] if event["kind"] == "ANNOUNCE_MAINTENANCE")
    maintained = announce["segments"][0]
    chute = next(seg["to"] for seg in broken["layout"]["segments"] if seg["id"] == maintained)
    broken["events"].extend(
        [
            {"t": announce["t"] + 1, "kind": "CHUTE_BLOCK_START", "event": "BadBlock", "chute": chute},
            {"t": announce["end"] - 1, "kind": "CHUTE_BLOCK_END", "event": "BadBlock", "chute": chute},
        ]
    )
    _has(lint(broken), "maintenance interference")

    broken = deepcopy(clean)
    announce = next(event for event in broken["events"] if event["kind"] == "ANNOUNCE_MAINTENANCE")
    announce["segments"] = [
        next(node for node in broken["layout"]["nodes"] if node["kind"] == "DIVERT")["exits"][0]
    ]
    _has(lint(broken), "not express or chute-feed")


def test_lint_catches_missing_hazmat_safe_path(clean):
    broken = deepcopy(clean)
    for seg in broken["layout"]["segments"]:
        if seg["id"].startswith("SC"):
            seg["tags"] = ["no_hazmat"]
    _has(lint(broken), "hazmat-safe path")


def test_lint_catches_due_slack_and_priority_minimum(clean):
    broken = deepcopy(clean)
    arrival = next(event for event in broken["events"] if event["kind"] == "ARRIVAL")
    arrival["t"] = next(
        truck["departs_at"]
        for truck in broken["trucks"]
        if truck["dest"] == arrival["dest"] and truck["index"] == arrival["due_truck"]
    )
    _has(lint(broken), "due departure")

    broken = deepcopy(clean)
    for event in broken["events"]:
        if event["kind"] == "ARRIVAL":
            event["prio"] = "STANDARD"
    _has(lint(broken), "eligible EXPRESS")


def test_lint_catches_bad_truck_updates(clean):
    broken = deepcopy(clean)
    truck = next(
        truck for truck in broken["trucks"] if truck["index"] == 0 and truck["departs_at"] < broken["horizon"]
    )
    broken["events"].append(
        {
            "t": 0,
            "kind": "TRUCK_UPDATE",
            "dest": truck["dest"],
            "index": 0,
            "departs_at": truck["departs_at"] - 1,
        }
    )
    _has(lint(broken), "only delay")

    broken = deepcopy(clean)
    truck = next(
        truck for truck in broken["trucks"] if truck["index"] == 0 and truck["departs_at"] < broken["horizon"]
    )
    broken["events"].append(
        {"t": 0, "kind": "TRUCK_UPDATE", "dest": truck["dest"], "index": 0, "departs_at": broken["horizon"]}
    )
    _has(lint(broken), "crosses the horizon")

    broken = deepcopy(clean)
    trucks = [truck for truck in broken["trucks"] if truck["dest"] == broken["trucks"][0]["dest"]]
    broken["events"].append(
        {
            "t": 0,
            "kind": "TRUCK_UPDATE",
            "dest": trucks[0]["dest"],
            "index": 0,
            "departs_at": trucks[1]["departs_at"],
        }
    )
    _has(lint(broken), "breaks truck order")


def test_lint_catches_unknown_event_target_and_arrival_ids(clean):
    broken = deepcopy(clean)
    arrival = next(event for event in broken["events"] if event["kind"] == "ARRIVAL")
    arrival["dock"] = "MissingDock"
    _has(lint(broken), "references unknown dock")

    broken = deepcopy(clean)
    arrival = next(event for event in broken["events"] if event["kind"] == "ARRIVAL")
    arrival["item"] = 999999
    _has(lint(broken), "item ids")

    broken = deepcopy(clean)
    broken["events"] = list(reversed(broken["events"]))
    _has(lint(broken), "canonical order")


def test_lint_catches_overlapping_stuck_events(clean):
    broken = deepcopy(clean)
    node = next(node for node in broken["layout"]["nodes"] if node["kind"] == "DIVERT")
    broken["events"].extend(
        [
            {"t": 10, "kind": "DIVERTER_STUCK_START", "event": "OverlapA", "node": node["id"], "exit": 0},
            {"t": 15, "kind": "DIVERTER_STUCK_START", "event": "OverlapB", "node": node["id"], "exit": 0},
            {"t": 20, "kind": "DIVERTER_STUCK_END", "event": "OverlapA", "node": node["id"]},
            {"t": 25, "kind": "DIVERTER_STUCK_END", "event": "OverlapB", "node": node["id"]},
        ]
    )
    _has(lint(broken), "overlapping STUCK")


def test_lint_catches_key_material(clean):
    broken = deepcopy(clean)
    broken["provenance"]["params"]["secret_key"] = "do-not-store-this"
    _has(lint(broken), "key material")
