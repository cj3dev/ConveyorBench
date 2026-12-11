"""Replay format cbr/0.2: the footer is sealed into the hash chain (audit finding IN-02).

In fbr/0.1 the footer came after the last chained hash and nothing covered it: `status` or
`engine_metrics` could be edited without recomputing anything, and every reader still called the file
verified. The seal is SHA-256(bytes.fromhex(fingerprint) || canonical JSON of the footer without `seal`).
The engine writes it; the validator, the CLI reader and the viewer verify it and refuse fbr/0.1 files.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json

import pytest
from cb_validator import canon as cbv_canon
from cb_validator.score import score, score_file
from conveyorbench import OLDER_REPLAY_FORMATS, REPLAY_FORMAT
from conveyorbench.canon import canonical_json, chain_hash, footer_seal
from conveyorbench.cli.reading import verified_replay
from conveyorbench.cli.replay import state_at
from conveyorbench.engine import Engine, ReplayWriter, load_scenario

from conftest import arrival, make_scenario


def scenario() -> dict:
    return make_scenario(horizon=8, events=[arrival(1, 0), arrival(2, 1)])


def run(raw: dict, *, abort_after: int | None = None, path=None) -> list[dict]:
    writer = ReplayWriter(path)
    engine = Engine(load_scenario(copy.deepcopy(raw)), controller_seed=3, replay=writer, controller_name="seal")
    observation = engine.reset()
    while observation is not None:
        if abort_after is not None and observation["tick"] == abort_after:
            engine.abort("CONTROLLER_CRASH")
            break
        observation = engine.step([])
    return writer.records


def by_hand(footer: dict) -> str:
    body = {k: v for k, v in footer.items() if k != "seal"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(bytes.fromhex(body["fingerprint"]) + text.encode("utf-8")).hexdigest()


def write(path, records: list[dict]):
    with gzip.open(path, "wb") as stream:
        for record in records:
            stream.write(canonical_json(record) + b"\n")
    return path


def test_the_format_id_is_0_2_and_0_1_is_the_older_one():
    assert REPLAY_FORMAT == cbv_canon.REPLAY_FORMAT == "cbr/0.2"
    assert OLDER_REPLAY_FORMATS == cbv_canon.OLDER_REPLAY_FORMATS == ("fbr/0.1",)


@pytest.mark.parametrize("abort_after", [None, 0, 1, 5])
def test_the_engine_seals_every_footer(abort_after):
    records = run(scenario(), abort_after=abort_after)
    header, footer = records[0], records[-1]
    assert header["format"] == "cbr/0.2"
    assert set(footer) == {"type", "ticks", "status", "fingerprint", "engine_metrics", "seal"}
    assert footer["status"] == ("OK" if abort_after is None else "CONTROLLER_CRASH")
    assert footer["seal"] == by_hand(footer) == footer_seal(footer) == cbv_canon.footer_seal(footer)
    assert footer["seal"] == chain_hash(footer["fingerprint"], {k: v for k, v in footer.items() if k != "seal"})
    # fingerprint keeps its meaning: the last chained h (the header hash when no tick was recorded)
    chained = [r["h"] for r in records if r["type"] in ("tick", "keyframe")]
    assert footer["fingerprint"] == (chained[-1] if chained else hashlib.sha256(canonical_json(header)).hexdigest())
    assert footer["seal"] != footer["fingerprint"]
    result = score(scenario(), records, controller="seal")
    assert result["validator_errors"] == []
    assert result["fingerprint"] == footer["fingerprint"]


def test_the_engine_summary_fingerprint_is_not_the_seal():
    writer = ReplayWriter(None)
    engine = Engine(load_scenario(scenario()), controller_seed=3, replay=writer)
    observation = engine.reset()
    while observation is not None:
        observation = engine.step([])
    assert engine.summary()["fingerprint"] == writer.records[-1]["fingerprint"] == writer.records[-2]["h"]


def _status(footer):
    footer["status"] = "CONTROLLER_CRASH"


def _blame(footer):
    footer["status"] = "EVAL_INFRA_ERROR"


def _metrics(footer):
    footer["engine_metrics"] = {**footer["engine_metrics"], "on_time": footer["engine_metrics"]["on_time"] + 1}


def _extra_metric(footer):
    footer["engine_metrics"] = {**footer["engine_metrics"], "bonus": 7}


@pytest.mark.parametrize("change", [_status, _blame, _metrics, _extra_metric], ids=lambda f: f.__name__.lstrip("_"))
def test_a_footer_edit_without_recomputing_anything_is_caught_by_every_python_reader(tmp_path, change):
    """The audit's reproduction: one word of the last line changed, every other byte as recorded."""
    records = run(scenario())
    tampered = copy.deepcopy(records)
    change(tampered[-1])
    assert [r for r in tampered[:-1]] == records[:-1]

    result = score(scenario(), tampered, controller="seal")
    assert any("footer: seal does not verify" in e for e in result["validator_errors"]), result["validator_errors"]
    assert result["success"] is False and result["flags"] == ["evaluator_disagreement"]

    path = write(tmp_path / "tampered.cbr.jsonl.gz", tampered)
    from_file = score_file(scenario(), path)
    assert any("footer: seal does not verify" in e for e in from_file["validator_errors"])
    with pytest.raises(ValueError, match="footer seal does not verify"), verified_replay(path):
        pass
    with verified_replay(path, unverified=True) as (_records, warning):  # inspection stays possible, labelled
        assert "UNVERIFIED" in warning and "footer seal does not verify" in warning


def test_a_missing_seal_is_a_failed_check(tmp_path):
    records = run(scenario())
    stripped = copy.deepcopy(records)
    del stripped[-1]["seal"]
    result = score(scenario(), stripped, controller="seal")
    assert any("footer: seal is missing" in e for e in result["validator_errors"]), result["validator_errors"]
    assert result["success"] is False
    path = write(tmp_path / "noseal.cbr.jsonl.gz", stripped)
    with pytest.raises(ValueError, match="invalid footer record"), verified_replay(path):
        pass
    with pytest.raises(ValueError, match="invalid footer record"), verified_replay(path, unverified=True):
        pass


def test_a_seal_that_is_not_a_hash_is_a_failed_check():
    records = run(scenario())
    for bad in ("", "0" * 63, "G" * 64, 7, None, records[-1]["seal"].upper()):
        changed = copy.deepcopy(records)
        changed[-1]["seal"] = bad
        result = score(scenario(), changed, controller="seal")
        assert any(e.startswith("footer: seal") for e in result["validator_errors"]), (bad, result["validator_errors"])


def as_fbr_0_1(records: list[dict]) -> list[dict]:
    """The same episode as an fbr/0.1 file: old format id, chain recomputed from the old header, no seal."""
    old = copy.deepcopy(records)
    old[0]["format"] = "fbr/0.1"
    previous = hashlib.sha256(canonical_json(old[0])).hexdigest()
    for record in old[1:-1]:
        record.pop("h")
        previous = record["h"] = chain_hash(previous, record)
    old[-1]["fingerprint"] = previous
    del old[-1]["seal"]
    return old


def test_an_fbr_0_1_replay_is_refused_as_older_by_every_python_reader(tmp_path):
    old = as_fbr_0_1(run(scenario()))
    result = score(scenario(), old, controller="seal")
    assert "older format fbr/0.1" in result["validator_errors"][0], result["validator_errors"][:2]
    assert "cbr/0.2" in result["validator_errors"][0]
    assert result["success"] is False

    path = write(tmp_path / "old.cbr.jsonl.gz", old)
    assert "older format fbr/0.1" in score_file(scenario(), path)["validator_errors"][0]
    for unverified in (False, True):
        with pytest.raises(ValueError, match="older format fbr/0.1"), verified_replay(path, unverified=unverified):
            pass
    with pytest.raises(ValueError, match="older format fbr/0.1"):
        state_at(old, 0)


def test_an_unknown_format_is_refused_as_unsupported_not_as_older(tmp_path):
    records = run(scenario())
    records[0]["format"] = "cbr/9.9"
    path = write(tmp_path / "future.cbr.jsonl.gz", records)
    with pytest.raises(ValueError, match="unsupported replay format"), verified_replay(path):
        pass
    result = score(scenario(), records, controller="seal")
    assert any("header: format" in e and "is not cbr/0.2" in e for e in result["validator_errors"])
    assert not any("older format" in e for e in result["validator_errors"])


def test_a_replay_written_to_disk_verifies(tmp_path):
    path = tmp_path / "ok.cbr.jsonl.gz"
    records = run(scenario(), path=path)
    with verified_replay(path) as (shown, warning):
        assert warning is None and len(shown) == len(records)
    assert score_file(scenario(), path)["validator_errors"] == []
