"""Lost coverage, timeout origin and packed comparison caches (no Docker)."""

import gzip
import json
import sys
from dataclasses import replace

import pytest
from cb_eval import evaluate as batch
from cb_eval import stats
from cb_eval.cli import main
from conveyorbench.engine import read_replay

from .conftest import short_scenario, write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, fake_scorer
from .test_round7 import make_job


@pytest.fixture
def paths(tmp_path):
    return [
        short_scenario(name, 80, tmp_path) for name in ("dev-disrupt-001", "dev-nominal-001", "dev-surge-001")
    ]


@pytest.mark.parametrize("infra_only,sample", [(False, 3), (True, 3), (True, 0)])
def test_lost_coverage_is_incomplete_and_cli_fails(tmp_path, paths, monkeypatch, capsys, infra_only, sample):
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = FakeRunner()
    runner.behaviour = {
        sid: (["infra-before-reset"] * 6 if infra_only else ["fg=0.3"] + ["infra-before-reset"] * 3)
        for sid in ids
    }
    real_evaluate = batch.evaluate

    def injected(*args, **kwargs):
        return real_evaluate(*args, **kwargs, scorer=fake_scorer, episode_runner=runner)

    monkeypatch.setattr(batch, "evaluate", injected)
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--dev",
            "--submission",
            str(write_submission(tmp_path / "sub", NOOP)),
            "--scenarios",
            *(str(p) for p in paths),
            "--out",
            str(out),
            "--workers",
            "1",
            "--determinism-sample",
            str(sample),
        ]
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["determinism_unchecked"] == (ids if sample else [])
    assert manifest["infra_only"] == (ids if infra_only else [])
    assert manifest["complete"] is False
    assert manifest["incomplete_reasons"] == (["determinism_unchecked"] if sample else []) + (
        ["infra_only"] if infra_only else []
    )
    assert not manifest["nondeterministic"] and not manifest["evaluator_disagreements"]
    assert runner.calls == dict.fromkeys(ids, (6 if sample else 3) if infra_only else 4)
    assert code == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["complete"] is False and summary["determinism_unchecked"] == (ids if sample else [])
    if not infra_only:
        assert manifest["status_counts"] == {"OK": 3}
        assert all(r["metrics"]["fg"] == 0.3 for r in json.loads((out / "results.json").read_text()))


@pytest.mark.parametrize("source", ["infra", "incomplete", "unchecked", "infra-run"])
@pytest.mark.parametrize("as_file", [False, True])
def test_stats_refuses_unusable_attempt(tmp_path, capsys, source, as_file):
    out = tmp_path / "attempt"
    out.mkdir()
    record = {
        "scenario_id": "s",
        "status": "EVAL_INFRA_ERROR" if source == "infra" else "OK",
        "success": True,
        "metrics": {"fg": 1},
    }
    (out / "results.json").write_text(json.dumps([record]))
    manifest = {
        "complete": source != "incomplete",
        "determinism_unchecked": ["s"] if source == "unchecked" else [],
        "runs": {"s": [{"status": "EVAL_INFRA_ERROR"}]} if source == "infra-run" else {},
    }
    (out / "manifest.json").write_text(json.dumps(manifest))
    code = main(
        ["stats", "--system", f"test={out / 'results.json' if as_file else out}", "--replicates", "10"]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert "incomplete" in captured.err or "EVAL_INFRA_ERROR" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("metric", [stats.success_metric, stats.fg_metric])
def test_stats_library_refuses_infra_results(metric):
    with pytest.raises(ValueError, match="EVAL_INFRA_ERROR"):
        stats.attempt_matrix([{"s": {"status": "EVAL_INFRA_ERROR"}}], ["s"], metric)


def test_production_scorer_does_not_validate_runner_infra(tmp_path, paths):
    runner = FakeRunner()
    sid = json.loads(paths[0].read_text())["id"]
    runner.behaviour[sid] = ["infra-before-reset"] * 3
    out = tmp_path / "out"
    result = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths[:1],
        out,
        controller_seed_secret=SECRET,
        scorer=None,
        episode_runner=runner,
        determinism_sample=0,
    )[0]
    assert result["status"] == "EVAL_INFRA_ERROR"
    assert result["flags"] == []
    assert json.loads((out / "manifest.json").read_text())["evaluator_disagreements"] == []


@pytest.mark.parametrize("changed", [False, True])
def test_resource_relabelled_timeouts_compare_prefixes(tmp_path, paths, changed):
    job = make_job(
        tmp_path,
        paths[0],
        [(5, None, "RESOURCE_LIMIT"), (7, "changed" if changed else None, "RESOURCE_LIMIT")],
    )
    from cb_eval.docker_episode import DockerEpisodeResult

    for run in job.runs:
        episode = run.episode
        run.episode = DockerEpisodeResult(
            episode.status,
            episode.summary,
            episode.replay_path,
            episode.timing_ms,
            episode.log_tail,
            error_code="R_PIDS",
            timed_out=True,
        )
    assert batch._fingerprints_differ(job) is changed


def test_footer_status_must_match_episode_even_with_matching_prefix(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(5, None), (7, None)])
    path = job.runs[1].replay_path
    records = read_replay(path)
    records[-1]["status"] = "CONTROLLER_CRASH"
    with gzip.open(path, "wt") as stream:
        stream.write("\n".join(json.dumps(r) for r in records) + "\n")
    with pytest.raises(ValueError, match="footer"):
        batch._read_replay_facts(job.runs[1])
    assert batch._fingerprints_differ(job)


@pytest.mark.parametrize("edit", ["no_seal", "wrong_seal", "metrics_changed", "old_format"])
def test_comparison_reader_refuses_unsealed_or_older_replays(tmp_path, paths, edit):
    """Review C-01: the timeout-comparison reader must hold a replay to the same format and footer seal
    as the validator, or an edited footer would count as comparison evidence."""
    job = make_job(tmp_path, paths[0], [(5, None), (7, None)])
    assert batch._read_replay_facts(job.runs[1]).footer_ticks == 7  # the untouched replay is accepted
    path = job.runs[1].replay_path
    records = read_replay(path)
    if edit == "no_seal":
        del records[-1]["seal"]
    elif edit == "wrong_seal":
        records[-1]["seal"] = "0" * 64
    elif edit == "metrics_changed":
        records[-1]["engine_metrics"] = {**records[-1]["engine_metrics"], "arrived": 999999}
    else:
        records[0]["format"] = "fbr/0.1"
    with gzip.open(path, "wt") as stream:
        stream.write("\n".join(json.dumps(r) for r in records) + "\n")
    with pytest.raises(ValueError, match="seal|format|chain"):
        batch._read_replay_facts(job.runs[1])
    job.runs[1].replay_facts = None
    assert batch._fingerprints_differ(job)


def test_cached_tick_digests_have_bounded_storage(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(79, None), (79, None)])
    assert not batch._fingerprints_differ(job)
    for run in job.runs:
        facts = run.replay_facts
        assert len(facts.tick_hashes) == 79
        assert all(isinstance(h, bytes) and len(h) == 32 for h in facts.tick_hashes)
        assert sum(len(h) for h in facts.tick_hashes) == 32 * facts.footer_ticks


def test_coverage_uses_same_exclusions_as_determinism(tmp_path, paths):
    job = make_job(tmp_path, paths[0], [(5, None), (7, None), (None, None)])
    job.runs[0].confirmed_timing = True
    job.runs[2].episode = replace(job.runs[2].episode, error_code="R_SUBMISSION_WALL")
    assert len(batch._comparison_runs(job)) == 1


@pytest.mark.parametrize(
    "origin,wall", [("CONTROLLER_TIMEOUT", False), ("CONTROLLER_TIMEOUT", True), ("CONTROLLER_CRASH", False)]
)
def test_docker_driver_preserves_timeout_origin(tmp_path, paths, monkeypatch, origin, wall):
    from cb_eval import docker_episode as docker

    monkeypatch.setattr(docker, "_image_available", lambda *a: "sha256:" + "1" * 64)
    monkeypatch.setattr(
        docker, "docker_command", lambda *a: [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"]
    )
    monkeypatch.setattr(docker, "_remove_container", lambda *a: None)
    monkeypatch.setattr(docker, "_inspect", lambda *a: None if wall else {"id": "fake", "oom_killed": True})

    def drive(engine, reader, out_fd, **kwargs):
        engine.reset()
        reader.error_code = "T_STEP" if origin == "CONTROLLER_TIMEOUT" else "P_EXITED"
        return origin, []

    monkeypatch.setattr(docker, "drive_protocol", drive)
    result = docker.run_docker_episode(
        paths[0],
        tmp_path,
        manifest={"name": "test"},
        deadline=0 if wall else None,
    )
    assert result.status == "RESOURCE_LIMIT"
    assert result.timed_out is (origin == "CONTROLLER_TIMEOUT")
    assert result.error_code == ("R_SUBMISSION_WALL" if wall else "R_MEMORY")
