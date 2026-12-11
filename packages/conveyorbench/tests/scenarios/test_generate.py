import json
import os
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import jsonschema
import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import default_params, free_flow_transit, generate, lint

KEY = b"0123456789abcdef0123456789abcdef"
ROOT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((ROOT / "schemas" / "conveyorbench-0.1.schema.json").read_text())


@pytest.mark.parametrize("family", ["NOMINAL", "SURGE", "DISRUPT"])
def test_generated_scenario_validates_and_lints(family):
    scenario = generate(family, key=KEY, key_id="test-key", index=3)
    jsonschema.Draft202012Validator(SCHEMA).validate(scenario)
    assert lint(scenario) == []
    assert not _find_float(scenario)


def _find_float(value):
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(_find_float(item) for item in value.values())
    if isinstance(value, list):
        return any(_find_float(item) for item in value)
    return False


def test_generated_params_stay_in_ranges_and_shift_uses_shift_column():
    for split in ("dev", "hidden-id", "hidden-shift"):
        scenario = generate("DISRUPT", key=KEY, key_id="test-key", index=8, split=split)
        ranges = default_params("DISRUPT", split)
        assert set(scenario["provenance"]["params"]) == set(ranges) | {"generation_attempt"}
        for name in ranges:
            value = scenario["provenance"]["params"][name]
            assert isinstance(value, int)
            assert ranges[name][0] <= value <= ranges[name][1]
    shift = generate("DISRUPT", key=KEY, key_id="test-key", index=8, split="hidden-shift")
    assert shift["provenance"]["params"]["docks"] == 4
    assert 12 <= shift["provenance"]["params"]["diverters"] <= 16


def test_arrival_ids_order_due_booking_and_forecast_contract():
    scenario = generate("SURGE", key=KEY, key_id="test-key", index=4)
    arrivals = [event for event in scenario["events"] if event["kind"] == "ARRIVAL"]
    docks = {node["id"]: i for i, node in enumerate(scenario["layout"]["nodes"]) if node["kind"] == "INDUCT"}
    assert [event["item"] for event in arrivals] == list(range(1, len(arrivals) + 1))
    assert arrivals == sorted(arrivals, key=lambda event: (event["t"], docks[event["dock"]]))

    trucks = {(truck["dest"], truck["index"]): truck["departs_at"] for truck in scenario["trucks"]}
    for event in arrivals:
        transit = free_flow_transit(
            scenario["layout"],
            event["dock"],
            event["dest"],
            {"hazmat": event["hazmat"], "weight": event["weight"]},
        )
        departure = trucks[(event["dest"], event["due_truck"])]
        assert departure >= event["t"] + transit + 120
        earlier = [
            tick
            for (dest, index), tick in trucks.items()
            if dest == event["dest"] and index < event["due_truck"]
        ]
        assert not earlier or max(earlier) < event["t"] + transit + 120 + 480

    assert set(scenario["forecast"]) == {
        "family",
        "base_rate_per_dock_per_1000_ticks",
        "dest_mix_per_mille",
        "hazmat_per_mille",
        "heavy_per_mille",
        "express_per_mille",
    }
    assert scenario["provenance"]["key_id"] == "test-key"
    assert "key" not in scenario["provenance"]["params"]


def test_truck_periods_are_documented_and_indices_start_at_zero():
    scenario = generate("NOMINAL", key=KEY, key_id="test-key", index=2)
    for dest in scenario["destinations"]:
        trucks = [truck for truck in scenario["trucks"] if truck["dest"] == dest["id"]]
        assert [truck["index"] for truck in trucks] == list(range(len(trucks)))
        gaps = [b["departs_at"] - a["departs_at"] for a, b in pairwise(trucks)]
        assert gaps and len(set(gaps)) == 1
        assert 600 <= gaps[0] <= 1200


def test_tiers_follow_load_and_concurrency_proxies():
    low = generate("NOMINAL", key=KEY, key_id="test-key", index=20, params={"base_rate": 550})
    high = generate("SURGE", key=KEY, key_id="test-key", index=21, params={"base_rate": 750})
    middle = generate(
        "DISRUPT",
        key=KEY,
        key_id="test-key",
        index=22,
        params={"base_rate": 650, "faults": 1, "maintenance": 0},
    )
    assert low["provenance"]["tier"] == "T1"
    assert middle["provenance"]["tier"] == "T2"
    assert high["provenance"]["tier"] == "T3"


def test_deterministic_across_hash_seeds_and_processes():
    code = (
        "from conveyorbench.canon import canonical_json; "
        "from conveyorbench.scenarios import generate; "
        "import sys; sys.stdout.buffer.write(canonical_json(generate('DISRUPT', "
        "key=b'0123456789abcdef0123456789abcdef', key_id='test-key', index=7)))"
    )
    outputs = []
    for seed in ("1", "987654"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        outputs.append(subprocess.check_output([sys.executable, "-c", code], cwd=ROOT, env=env))
    assert outputs[0] == outputs[1]
    assert outputs[0] == canonical_json(generate("DISRUPT", key=KEY, key_id="test-key", index=7))
