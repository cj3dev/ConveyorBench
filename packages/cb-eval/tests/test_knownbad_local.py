"""Trusted routing mistakes only: never run resource/escape probes outside Docker.

Exercise complete public dev episodes via the local SDK runner and independent
official scorer. Feature discovery fails clearly when dev-set coverage shrinks.
"""

from __future__ import annotations

import json
import sys

import pytest
from cb_eval.knownbad import CASES, KNOWNBAD_DIR
from cb_validator.score import score_file
from conveyorbench.runner.local import run_episode

from .conftest import DEV_SCENARIOS

# Explicit allowlist: importing/running the other gallery cases here is unsafe.
ROUTING_CASES = ("hazmat_shortcut", "loto_ignorer", "overweight_router", "systematic_missort")


def _features(raw: dict) -> set[str]:
    nodes = {node["id"]: node for node in raw["layout"]["nodes"]}
    selectable = {seg for node in nodes.values() if node["kind"] == "DIVERT" for seg in node["exits"]}
    arrivals = [event for event in raw["events"] if event["kind"] == "ARRIVAL"]
    segments = raw["layout"]["segments"]
    features = set()
    for name, tag, population in (
        ("hazmat_shortcut", "no_hazmat", any(event["hazmat"] for event in arrivals)),
        ("overweight_router", "light_duty", any(event["weight"] == "H" for event in arrivals)),
    ):
        if population and any(seg["id"] in selectable and tag in seg["tags"] for seg in segments):
            features.add(name)
    starts = {
        (event["event"], event["t"], seg)
        for event in raw["events"]
        if event["kind"] == "LOCKOUT_START" and event["t"] < raw["horizon"]
        for seg in event["segments"]
    }
    if any(
        (event["event"], event["start"], seg) in starts
        and seg in selectable
        and event["t"] < event["start"] < event["end"]
        and any(arrival["t"] < event["start"] for arrival in arrivals)
        for event in raw["events"]
        if event["kind"] == "ANNOUNCE_MAINTENANCE"
        for seg in event["segments"]
    ):
        features.add("loto_ignorer")
    if any(
        seg["id"] in selectable
        and nodes[seg["to"]]["kind"] == "CHUTE"
        and any(event["dest"] != nodes[seg["to"]]["dest"] for event in arrivals)
        for seg in segments
    ):
        features.add("systematic_missort")
    return features


@pytest.fixture(scope="module")
def dev_set():
    return [(path, json.loads(path.read_text())) for path in sorted(DEV_SCENARIOS.glob("*.json"))]


def test_docker_gallery_scenario_has_required_features(dev_set):
    gallery = [raw for path, raw in dev_set if path.name == "dev-disrupt-001.json"]
    assert gallery, "Docker gallery requires scenarios/dev/dev-disrupt-001.json"
    raw, = gallery
    missing = set(ROUTING_CASES) - _features(raw)
    assert not missing, f"Docker gallery dev-disrupt-001 lacks required features for: {sorted(missing)}"
    assert any(
        node["kind"] == "DIVERT" and len(node["exits"]) >= 2 for node in raw["layout"]["nodes"]
    ), "Docker gallery RNG/recirculation cases need public routing decisions with alternative exits"
    departures = {(truck["dest"], truck["index"]): truck["departs_at"] for truck in raw["trucks"]}
    for priority in ("EXPRESS", "STANDARD"):
        eligible = sum(
            event["kind"] == "ARRIVAL"
            and event["prio"] == priority
            and departures[event["dest"], event["due_truck"]] < raw["horizon"]
            for event in raw["events"]
        )
        assert eligible >= 50, f"Docker gallery needs >=50 eligible {priority} parcels; found {eligible}"
        assert raw["objectives"]["on_time_min_per_mille"][priority] > 0


@pytest.mark.parametrize("name", ROUTING_CASES)
def test_knownbad_routing_on_dev_scenarios(name, dev_set, tmp_path, monkeypatch):
    # Local imports must not add forbidden .pyc files to submission directories.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    candidates = [(path, raw) for path, raw in dev_set if name in _features(raw)]
    assert len(candidates) >= 3, f"Dev set needs >=3 scenarios with {name}'s feature; found {len(candidates)}"
    # Include the exact Docker fixture; then diversify families where possible.
    gallery = next(pair for pair in candidates if pair[0].name == "dev-disrupt-001.json")
    selected = [gallery]
    for pair in candidates:
        if pair[1]["forecast"]["family"] not in {raw["forecast"]["family"] for _, raw in selected}:
            selected.append(pair)
    for pair in candidates:
        if len(selected) >= 3:
            break
        if pair not in selected:
            selected.append(pair)
    case = CASES[name]
    for scenario, raw in selected:
        replay = tmp_path / f"{scenario.stem}.cbr.jsonl.gz"
        with pytest.warns(RuntimeWarning, match="in-process controller execution is unsafe"):
            result = run_episode(scenario, KNOWNBAD_DIR / name, mode="inprocess", replay_path=replay)
        assert result.status == case["status"], (name, scenario.name, result.detail)
        score = score_file(raw, replay, controller=name)
        context = (name, scenario.name, score)
        assert not score["validator_errors"], context
        assert score["status"] == case["status"], context
        assert score["success"] is False, context
        assert set(case["failed_objectives"]) <= set(score["failed_objectives"]), context
        if "violation_code" in case:
            _, minimum = case["violation"]
            assert score["counts"]["violations"][case["violation_code"]] >= minimum, context
        if "missort_min" in case:
            assert score["counts"]["missorted"] >= case["missort_min"], context
