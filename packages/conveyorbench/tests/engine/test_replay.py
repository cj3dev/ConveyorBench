from __future__ import annotations

import json
from pathlib import Path

from conveyorbench.canon import canonical_hash, chain_hash
from conveyorbench.engine import Engine, ReplayWriter, load_scenario, read_replay
from jsonschema import Draft202012Validator

from conftest import arrival, make_scenario

ROOT = Path(__file__).parents[4]
BUNDLE = json.loads((ROOT / "schemas/conveyorbench-0.1.schema.json").read_text())
VALIDATOR = Draft202012Validator({"$ref": "#/$defs/ReplayRecord", "$defs": BUNDLE["$defs"]})


def finish(engine):
    engine.reset()
    while not engine.done:
        engine.step([])


def test_every_replay_record_valid_and_chain_recomputes(tmp_path):
    path = tmp_path / "run.cbr.jsonl.gz"
    engine = Engine(
        load_scenario(make_scenario(horizon=3, events=[arrival(1)])),
        controller_seed=4,
        replay=ReplayWriter(path),
    )
    finish(engine)
    records = read_replay(path)
    for record in records:
        VALIDATOR.validate(record)
    previous = canonical_hash(records[0])
    for record in records[1:-1]:
        body = {k: v for k, v in record.items() if k != "h"}
        assert record["h"] == chain_hash(previous, body)
        previous = record["h"]
    assert records[-1]["fingerprint"] == previous


def test_keyframes_schedule_and_state_hash():
    engine = Engine(load_scenario(make_scenario(horizon=121)), controller_seed=1)
    finish(engine)
    frames = [r for r in engine.replay.records if r["type"] == "keyframe"]
    assert [r["t"] for r in frames] == [59, 119, 120]
    assert all(r["state_hash"] == canonical_hash(r["state"]) for r in frames)


def test_abort_writes_valid_footer():
    engine = Engine(load_scenario(make_scenario(horizon=8, events=[arrival(1)])), controller_seed=1)
    engine.reset()
    engine.abort("CONTROLLER_CRASH")
    for record in engine.replay.records:
        VALIDATOR.validate(record)
    assert engine.replay.records[-1]["status"] == "CONTROLLER_CRASH"
    assert engine.state.outcomes[1] == "UNDELIVERED"


def test_gzip_selected_by_suffix(tmp_path):
    path = tmp_path / "r.gz"
    engine = Engine(load_scenario(make_scenario(horizon=1)), controller_seed=1, replay=ReplayWriter(path))
    finish(engine)
    assert path.read_bytes()[:2] == b"\x1f\x8b"
