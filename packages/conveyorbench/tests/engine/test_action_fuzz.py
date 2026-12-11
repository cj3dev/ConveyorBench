"""Reusable deterministic action corpus for engine/validator conformance.

The coordinator can call run_random_episode(index) and resimulate its returned
(scenario, records) without changing the action stream. Simulation itself never
uses random; only this controller does.
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
from pathlib import Path

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.engine import Engine, load_scenario
from jsonschema import Draft202012Validator

from conftest import arrival, make_scenario

FIXTURES = sorted(Path(__file__).with_name("fixtures").glob("*.json.gz"))
LOCAL_SCHEMA = Path(__file__).parents[4] / "schemas/conveyorbench-0.1.schema.json"
SEED = 20261022
EPISODES = 20
TICKS = 80


def random_actions(rng: random.Random, engine: Engine, obs: dict) -> list:
    nodes = engine.state.layout.nodes
    diverter = rng.choice(sorted(n for n in nodes if nodes[n]["kind"] == "DIVERT"))
    merge = rng.choice(sorted(n for n in nodes if nodes[n]["kind"] == "MERGE"))
    seg = rng.choice(sorted(engine.state.layout.segments))
    dest = rng.choice(sorted(engine.scenario.destinations))
    item = rng.choice(obs["items"])["id"] if obs["items"] else rng.randint(1, 1000)
    invalid_id = rng.choice(["", "dv 1", "DV1\n", "é", "X" * 33])
    candidates = [
        {"op": "route", "item": item, "node": diverter, "exit": rng.randrange(len(nodes[diverter]["exits"]))},
        {"op": "route", "item": rng.randint(1, 1000), "node": diverter, "exit": 0},
        {"op": "route", "item": item, "node": diverter, "exit": -1},
        {"op": "route", "item": item, "node": invalid_id, "exit": 0},
        {"op": "route", "item": 2**53, "node": diverter, "exit": 0},
        {"op": "unroute", "item": item, "node": diverter},
        {"op": "set_table", "node": diverter, "table": {}},
        {"op": "set_table", "node": diverter, "table": {dest: 1}},
        {"op": "set_table", "node": diverter, "table": {dest: -1}},
        {"op": "set_table", "node": "IN1", "table": {"Unknown": 0}},
        {"op": "set_table", "node": diverter, "table": {invalid_id: 0}},
        {"op": "merge_policy", "node": merge, "policy": "PRIORITY", "order": []},
        {"op": "merge_policy", "node": merge, "policy": "PRIORITY", "order": [seg]},
        {"op": "merge_policy", "node": diverter, "policy": "PRIORITY", "order": 5},
        {
            "op": "merge_policy",
            "node": merge,
            "policy": "PRIORITY",
            "order": list(reversed(nodes[merge]["in"])),
        },
        {"op": "merge_policy", "node": merge, "policy": "ROUND_ROBIN"},
        {"op": "merge_policy", "node": merge, "policy": "PRIORITY", "order": [seg, seg]},
        {"op": "segment", "seg": seg, "run": bool(rng.randrange(2))},
        {"op": "segment", "seg": invalid_id, "run": True},
        {"op": "note", "text": "fuzz", "anchor": {"item": item}},
        {"op": "note", "text": "x" * 201},
        {"op": "note", "text": "\n"},
        {"op": "unknown", "junk": [{"unsafe": 2**53}]},
        {"op": "unknown", "junk": 1.5},
        {"op": "route", "item": item, "node": merge, "exit": 0},
        {"op": "route", "item": item, "node": diverter, "exit": 99},
        None,
    ]
    # Every episode sees all classes; seeded shuffling exercises order/overrides.
    rng.shuffle(candidates)
    return candidates


def run_random_episode(index: int) -> tuple[dict, list[dict]]:
    rng = random.Random(SEED + index)
    if index % 8 == 0:
        raw = make_scenario(horizon=TICKS, events=[arrival(i + 1, i) for i in range(32)])
    else:
        path = FIXTURES[(index % 8) - 1]
        raw = json.loads(gzip.decompress(path.read_bytes()))
    engine = Engine(load_scenario(raw), controller_seed=SEED + index)
    obs = engine.reset()
    for _ in range(TICKS):
        if obs is None:
            break
        obs = engine.step(random_actions(rng, engine, obs))
    if not engine.done:
        engine.abort("CONTROLLER_CRASH")
    return raw, engine.replay.records


def validate_actions(records: list[dict], bundle: dict) -> None:
    action_schema = bundle["$defs"]["ReplayTick"]["properties"]["act"]
    validator = Draft202012Validator(dict(action_schema, **{"$defs": bundle["$defs"]}))
    for record in records:
        if record["type"] == "tick":
            validator.validate(record["act"])
            canonical_json(record)  # also rejects accidental floats in retained bodies


@pytest.mark.parametrize("index", range(EPISODES))
def test_seeded_random_action_episode(index):
    _, records = run_random_episode(index)
    validate_actions(records, json.loads(LOCAL_SCHEMA.read_text()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--schema", type=Path, default=LOCAL_SCHEMA)
    args = parser.parse_args()
    bundle = json.loads(args.schema.read_text())
    for index in range(EPISODES):
        _, records = run_random_episode(index)
        validate_actions(records, bundle)
    print(f"{EPISODES} episodes, {EPISODES * TICKS} ticks: action entries schema-valid")
