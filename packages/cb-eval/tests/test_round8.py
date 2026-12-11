"""Cached replay verdicts and failure attribution, using real replays without Docker."""

import gzip
import json
from collections import Counter

import pytest
from cb_eval import evaluate as batch
from cb_validator import resim
from cb_validator.canon import footer_seal
from conveyorbench.canon import canonical_hash, chain_hash
from conveyorbench.engine import read_replay

from .conftest import short_scenario, write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, fake_scorer
from .test_round7 import TruncatingRunner, make_job


@pytest.fixture
def paths(tmp_path):
    return [
        short_scenario(name, 80, tmp_path) for name in ("dev-disrupt-001", "dev-nominal-001", "dev-surge-001")
    ]


@pytest.mark.parametrize("completion", [False, True])
def test_each_replay_is_read_at_most_once_including_confirmations(tmp_path, paths, monkeypatch, completion):
    reads = Counter()
    capped = resim.iter_replay

    def counted(path, errors):
        reads[path] += 1
        return capped(path, errors)

    monkeypatch.setattr(resim, "iter_replay", counted)
    # Count the old confirmation reader too, so the regression detects reads
    # split across the engine and validator readers before round 8.
    if hasattr(batch, "iter_replay"):
        uncapped = batch.iter_replay

        def counted_uncapped(path):
            reads[path] += 1
            return uncapped(path)

        monkeypatch.setattr(batch, "iter_replay", counted_uncapped)
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = TruncatingRunner(
        {ids[0]: [(5, None), (None, None)]}
        if completion
        else {
            # The sampled scenario's four timeouts all agree, forcing every
            # pair to be checked. Another scenario forces the second pass.
            ids[0]: [(5, None), (7, None), (9, None), (11, None)],
            ids[1]: [(None, None), (None, "changed")],
            ids[2]: [(5, None), (7, None), (9, None), (11, None)],
        }
    )
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        workers=1,
        determinism_sample=1 if completion else 2,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["nondeterministic"] is (not completion)
    assert manifest["nondeterministic_scenarios"] == ([] if completion else [ids[1]])
    assert runner.calls == dict(zip(ids, (3, 1, 1) if completion else (4, 2, 4)))
    assert len(reads) == (2 if completion else 8)
    assert set(reads.values()) == {1}, reads
    assert results[0]["status"] == ("OK" if completion else "CONTROLLER_TIMEOUT")


@pytest.mark.parametrize("status", ["CONTROLLER_CRASH", "PROTOCOL_ERROR", "RESOURCE_LIMIT"])
@pytest.mark.parametrize("timeout,failed,expected", [(50, 5, True), (5, 50, False), (5, 5, False), (0, 0, False)])
@pytest.mark.parametrize("reverse", [False, True])
def test_timeout_cannot_outlive_a_non_timeout_failure(
    tmp_path, paths, status, timeout, failed, expected, reverse
):
    plans = [(timeout, None), (failed, None, status)]
    job = make_job(tmp_path, paths[0], plans[::-1] if reverse else plans)
    assert batch._fingerprints_differ(job) is expected


def test_timeout_at_50_then_crash_at_5_forces_second_pass(tmp_path, paths):
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = TruncatingRunner({ids[0]: [(50, None), (5, None, "CONTROLLER_CRASH")]})
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, scorer=fake_scorer, episode_runner=runner,
        workers=1, determinism_sample=0,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["nondeterministic_scenarios"] == [ids[0]]
    assert runner.calls == dict(zip(ids, (3, 2, 2)))
    assert "nondeterministic" in results[0]["flags"]
    assert not results[0]["success"] and results[0]["metrics"]["fg"] == 0


@pytest.mark.parametrize("infra_first", [False, True])
def test_exhausted_infra_retries_do_not_reduce_a_successful_score(tmp_path, paths, infra_first):
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = FakeRunner()
    infra = ["infra-before-reset"] * 3
    runner.behaviour[ids[0]] = infra + ["ok"] if infra_first else ["ok"] + infra
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, scorer=fake_scorer, episode_runner=runner,
        workers=1, determinism_sample=1,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert not manifest["nondeterministic"]
    assert manifest["nondeterministic_scenarios"] == []
    assert manifest["evaluator_disagreements"] == []
    assert runner.calls == dict(zip(ids, (4, 1, 1)))  # No full second pass.
    assert results[0]["status"] == "OK" and results[0]["success"]
    assert results[0]["metrics"]["fg"] == 1 and results[0]["flags"] == []


def test_only_infra_errors_keep_infra_status_without_nondeterminism(tmp_path, paths):
    sid = json.loads(paths[0].read_text())["id"]
    runner = FakeRunner()
    runner.behaviour[sid] = ["infra-before-reset"] * 6
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP), paths[:1], out,
        controller_seed_secret=SECRET, scorer=None, episode_runner=runner,
        workers=1, determinism_sample=1,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert runner.calls == {sid: 6}
    assert not manifest["nondeterministic"] and not manifest["evaluator_disagreements"]
    assert results[0]["status"] == "EVAL_INFRA_ERROR" and not results[0]["success"]
    assert results[0]["flags"] == []


def test_infra_confirmation_is_excluded_from_worse_of(tmp_path, paths, monkeypatch):
    original = batch.worse_of
    compared = []

    def checked_worse_of(a, b):
        compared.append((a["status"], b["status"]))
        assert "EVAL_INFRA_ERROR" not in compared[-1]
        return original(a, b)

    monkeypatch.setattr(batch, "worse_of", checked_worse_of)
    sid = json.loads(paths[0].read_text())["id"]
    runner = FakeRunner()
    runner.behaviour[sid] = ["timeout"] + ["infra-before-reset"] * 3
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, scorer=fake_scorer, episode_runner=runner,
        workers=1, determinism_sample=0,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert not manifest["nondeterministic"]
    assert results[0]["status"] == "CONTROLLER_TIMEOUT" and results[0]["flags"] == []
    assert compared == []  # Even a losing/tied infra candidate must never be admitted.
    assert runner.calls == {sid: 4, **{json.loads(p.read_text())["id"]: 1 for p in paths[1:]}}


def test_corrupt_replay_verdict_is_cached(tmp_path, paths, monkeypatch):
    job = make_job(tmp_path, paths[0], [(5, None), (7, None)])
    job.runs[1].replay_path.write_bytes(b"broken replay")
    original = resim.iter_replay
    reads = Counter()

    def counted(path, errors):
        reads[path] += 1
        return original(path, errors)

    monkeypatch.setattr(resim, "iter_replay", counted)
    assert batch._fingerprints_differ(job)
    assert batch._fingerprints_differ(job)
    assert set(reads.values()) == {1}


@pytest.mark.parametrize("damage", ["cap", "hash"])
def test_confirmation_cannot_bypass_capped_chain_validation(tmp_path, paths, monkeypatch, damage):
    job = make_job(tmp_path, paths[0], [(5, None), (None, None)])
    if damage == "cap":
        original = resim.iter_replay

        def capped(path, errors):
            return original(path, errors, max_records=3)

        monkeypatch.setattr(resim, "iter_replay", capped)
    else:
        path = job.runs[1].replay_path
        records = read_replay(path)
        records[-2]["h"] = "0" * 64  # Corrupt a suffix beyond the shared ticks.
        with gzip.open(path, "wt") as stream:
            stream.write("\n".join(json.dumps(r) for r in records) + "\n")
    assert not batch._matching_completion(*job.runs)
    assert batch._fingerprints_differ(job)


@pytest.mark.parametrize("abort_only", [False, True])
def test_last_shared_tick_chain_covers_earlier_keyframes(tmp_path, paths, abort_only):
    job = make_job(tmp_path, paths[0], [(65, None), (65, None)])
    path = job.runs[1].replay_path
    records = read_replay(path)
    keyframes = [r for r in records if r["type"] == "keyframe"]
    keyframes[-1 if abort_only else 0]["t"] -= 1
    # Rechain a well-formed, internally consistent replay with a changed
    # keyframe, leaving every tick's decision fields unchanged.
    previous = canonical_hash(records[0])
    for record in records[1:-1]:
        previous = chain_hash(previous, {k: v for k, v in record.items() if k != "h"})
        record["h"] = previous
    records[-1]["fingerprint"] = previous
    records[-1].pop("seal", None)
    records[-1]["seal"] = footer_seal(records[-1])  # a consistent replay seals its footer too
    with gzip.open(path, "wt") as stream:
        stream.write("\n".join(json.dumps(r) for r in records) + "\n")
    assert batch._fingerprints_differ(job) is (not abort_only)
