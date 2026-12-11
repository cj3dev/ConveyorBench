"""Timeout truncation is not decision nondeterminism (real engine replays, no Docker)."""

import gzip
import json
from dataclasses import replace
from pathlib import Path

import pytest
from cb_eval.evaluate import _fingerprints_differ, _Run, _ScenarioJob, evaluate
from conveyorbench.engine import Engine, ReplayWriter, load_scenario, read_replay
from conveyorbench.runner.local import EpisodeResult

from .conftest import short_scenario, write_submission
from .test_evaluate import NOOP, SECRET, fake_scorer


class TruncatingRunner:
    """Script (abort tick, tick-2 note[, abort status]), keeping completed ticks real."""

    def __init__(self, plans=None):
        self.plans = plans or {}
        self.calls = {}
        self.runs = {}

    def __call__(self, scenario, submission, *, image, replay_path, controller_seed, limits):
        index = self.calls.get(scenario.id, 0)
        self.calls[scenario.id] = index + 1
        plan = self.plans.get(scenario.id, [])
        entry = plan[index] if index < len(plan) else (None, None)
        timeout, note = entry[:2]
        status = entry[2] if len(entry) > 2 else "CONTROLLER_TIMEOUT"
        engine = Engine(
            scenario,
            controller_seed=controller_seed,
            limits=limits,
            replay=ReplayWriter(replay_path, retain=False),
        )
        obs = engine.reset()
        while obs is not None:
            if obs["tick"] == timeout:
                engine.abort(status)
                break
            actions = [{"op": "note", "text": note}] if note and obs["tick"] == 2 else []
            obs = engine.step(actions)
        episode = EpisodeResult(engine.status, engine.summary(), str(replay_path), [], "")
        run = _Run(
            index, episode, replay_path, Path("unused"), fake_scorer({}, replay_path, controller="test")
        )
        self.runs.setdefault(scenario.id, []).append(run)
        return episode


@pytest.fixture
def paths(tmp_path):
    return [
        short_scenario(name, 80, tmp_path) for name in ("dev-disrupt-001", "dev-nominal-001", "dev-surge-001")
    ]


def run_batch(tmp_path, paths, plans, sample=0):
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = TruncatingRunner({ids[0]: plans})
    out = tmp_path / "out"
    results = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        workers=1,
        determinism_sample=sample,
    )
    return runner, results, json.loads((out / "manifest.json").read_text()), ids


@pytest.mark.parametrize("ticks", [(5, 7), (7, 5), (0, 5), (59, 65)])
def test_different_timeout_ticks_do_not_trigger_second_pass(tmp_path, paths, ticks):
    runner, results, manifest, ids = run_batch(tmp_path, paths, [(t, None) for t in ticks])
    assert manifest["nondeterministic"] is False
    assert manifest["nondeterministic_scenarios"] == []
    assert runner.calls == {ids[0]: 2, ids[1]: 1, ids[2]: 1}
    assert all("nondeterministic" not in r["flags"] for r in results)
    assert results[0]["status"] == "CONTROLLER_TIMEOUT"
    assert not results[0]["success"] and results[0]["metrics"]["fg"] == 0
    assert (
        runner.runs[ids[0]][0].episode.summary["fingerprint"]
        != runner.runs[ids[0]][1].episode.summary["fingerprint"]
    )


def test_changed_decision_before_both_timeouts_triggers_worse_of(tmp_path, paths):
    runner, results, manifest, ids = run_batch(tmp_path, paths, [(5, None), (7, "changed decision")])
    assert manifest["nondeterministic"] is True
    assert manifest["nondeterministic_scenarios"] == [ids[0]]
    assert runner.calls == {ids[0]: 3, ids[1]: 2, ids[2]: 2}
    assert results[0]["flags"] == ["nondeterministic"]
    # The full second primary completes successfully; the timeout still wins worse_of.
    assert runner.runs[ids[0]][2].result["success"]
    assert results[0]["status"] == "CONTROLLER_TIMEOUT"
    assert not results[0]["success"] and results[0]["metrics"]["fg"] == 0


def test_completed_runs_with_different_fingerprints_still_use_worse_of(tmp_path, paths):
    runner, results, manifest, ids = run_batch(
        tmp_path,
        paths,
        [(None, "fg=0.9"), (None, "fg=0.3")],
        sample=1,
    )
    assert manifest["nondeterministic"] is True
    assert manifest["nondeterministic_scenarios"] == [ids[0]]
    assert runner.calls == dict.fromkeys(ids, 2)
    assert results[0]["flags"] == ["nondeterministic"]
    assert results[0]["metrics"]["fg"] == 0.3 and not results[0]["success"]


def test_sample_timeout_at_different_tick_does_not_trigger_second_pass(tmp_path, paths):
    runner, results, manifest, ids = run_batch(
        tmp_path,
        paths,
        [(5, None), (7, None), (9, None), (11, None)],
        sample=1,
    )
    assert manifest["determinism_sample"] == [ids[0]]
    assert manifest["nondeterministic"] is False
    assert manifest["nondeterministic_scenarios"] == []
    assert runner.calls == {ids[0]: 4, ids[1]: 1, ids[2]: 1}
    assert results[0]["status"] == "CONTROLLER_TIMEOUT" and not results[0]["success"]
    assert "nondeterministic" not in results[0]["flags"]


def make_job(tmp_path, path, plans):
    raw = json.loads(path.read_text())
    scenario = load_scenario(raw)
    runner = TruncatingRunner({scenario.id: plans})
    for index in range(len(plans)):
        runner(
            scenario,
            tmp_path,
            image="fake",
            replay_path=tmp_path / f"{index}.jsonl.gz",
            controller_seed=0,
            limits={},
        )
    return _ScenarioJob(path, raw, scenario, runner.runs[scenario.id])


@pytest.mark.parametrize(
    "plans,expected",
    [
        ([(5, None), (None, None)], False),
        ([(None, None), (5, None)], False),
        ([(5, None), (7, "changed")], True),
        ([(5, None), (5, None)], False),
        ([(1, None), (7, "decision after shorter timeout")], False),
        # Both longer runs agree with the zero-tick first run but disagree with each other.
        ([(0, None), (5, None), (7, "changed")], True),
    ],
)
def test_all_pairs_use_common_completed_prefix(tmp_path, paths, plans, expected):
    assert _fingerprints_differ(make_job(tmp_path, paths[0], plans)) is expected


@pytest.mark.parametrize("damage", ["gzip", "suffix", "empty", "no-footer", "non-object", "hash"])
def test_corrupt_replay_disagrees_even_with_equal_fingerprints(tmp_path, paths, damage):
    job = make_job(tmp_path, paths[0], [(5, None), (5 if damage != "suffix" else 70, None)])
    first, second = job.runs
    # A matching cached fingerprint must not bypass reading a timeout replay.
    second.episode.summary["fingerprint"] = first.episode.summary["fingerprint"]
    path = second.replay_path
    records = read_replay(path)
    if damage == "gzip":
        path.write_bytes(b"\x1f\x8b\x08\x00" + b"\0" * 6 + b"\x07" + b"\0" * 8)
    else:
        if damage == "suffix":
            lines = [json.dumps(r).encode() for r in records] + [b"bad JSON after common prefix"]
        elif damage == "empty":
            lines = []
        elif damage == "non-object":
            lines = [b"[]"]
        else:
            if damage == "no-footer":
                records.pop()
            else:
                records[-2]["h"] = "0" * 64
            lines = [json.dumps(r).encode() for r in records]
        with gzip.open(path, "wb") as stream:
            stream.write(b"\n".join(lines) + b"\n")
    assert _fingerprints_differ(job) is True


@pytest.mark.parametrize(
    "missing,equal_status,expected",
    [
        ("both", True, False),
        ("both", False, True),
        ("one", True, True),
        ("unreadable", True, True),
    ],
)
def test_missing_replays_agree_only_when_both_absent_and_status_equal(
    tmp_path, paths, missing, equal_status, expected
):
    job = make_job(tmp_path, paths[0], [(5, None), (7, None)])
    if missing == "unreadable":
        job.runs[1].replay_path.unlink()
    else:
        job.runs[0].replay_path = None
        if missing == "both":
            job.runs[1].replay_path = None
    if not equal_status:
        job.runs[1].episode = replace(job.runs[1].episode, status="CONTROLLER_CRASH")
    assert _fingerprints_differ(job) is expected


def test_existing_run_exclusions_are_preserved(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(5, None), (7, "changed"), (None, None)])
    job.runs[1].confirmed_timing = True
    job.runs[2].episode = replace(job.runs[2].episode, error_code="R_SUBMISSION_WALL")
    assert _fingerprints_differ(job) is False
    # Do not exempt unmatched confirmations.
    job.runs[1].confirmed_timing = False
    job.runs[0].confirmation = job.runs[1]
    assert _fingerprints_differ(job) is True


def test_non_timeout_status_difference_is_still_nondeterministic(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(None, None), (None, None)])
    job.runs[1].episode = replace(job.runs[1].episode, status="CONTROLLER_CRASH")
    assert _fingerprints_differ(job) is True


def test_completed_fingerprint_difference_still_matters_without_replays(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(None, None), (None, "changed")])
    for run in job.runs:
        run.replay_path = None
    assert _fingerprints_differ(job) is True


def test_header_must_match_even_with_no_completed_ticks(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(0, None), (0, None)])
    runner = TruncatingRunner({job.id: [(0, None)]})
    runner(
        job.scenario,
        tmp_path,
        image="fake",
        replay_path=job.runs[1].replay_path,
        controller_seed=1,
        limits={},
    )
    job.runs[1] = runner.runs[job.id][0]
    assert _fingerprints_differ(job) is True


@pytest.mark.parametrize("damage", [None, "decision", "hash"])
def test_comparison_streams_both_replays_and_closes_readers(tmp_path, paths, monkeypatch, damage):
    from cb_validator import resim

    job = make_job(tmp_path, paths[0], [(5, None), (5, "changed" if damage == "decision" else None)])
    if damage == "hash":
        records = read_replay(job.runs[1].replay_path)
        records[1]["h"] = "0" * 64
        with gzip.open(job.runs[1].replay_path, "wt") as stream:
            stream.write("\n".join(json.dumps(r) for r in records) + "\n")
    original = resim.iter_replay
    advanced = dict.fromkeys((r.replay_path for r in job.runs), 0)
    closed = []
    readers = []  # Prevent CPython refcount cleanup from masking a missing close().

    def records_for(path, errors):
        try:
            for record in original(path, errors):
                advanced[path] += 1
                yield record
        finally:
            closed.append(path)

    def streaming(path, errors):
        reader = records_for(path, errors)
        readers.append(reader)
        return reader

    monkeypatch.setattr(resim, "iter_replay", streaming)
    assert _fingerprints_differ(job) is (damage is not None)
    assert set(closed) == set(advanced)
    assert all(advanced.values())


def test_reader_cap_is_a_disagreement(tmp_path, paths, monkeypatch):
    from cb_validator import resim

    job = make_job(tmp_path, paths[0], [(5, None), (5, None)])
    original = resim.iter_replay

    def capped(path, errors):
        return original(path, errors, max_records=3)

    monkeypatch.setattr(resim, "iter_replay", capped)
    assert _fingerprints_differ(job) is True
