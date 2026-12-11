import json
import shutil
from pathlib import Path

import pytest
from conveyorbench.cli import main as cli
from conveyorbench.cli.main import ScoringUnavailable, main

ROOT = Path(__file__).resolve().parents[4]


def test_eval_missing_scorer_is_clear(submission, monkeypatch, capsys):
    def missing():
        raise ScoringUnavailable(
            "official scoring unavailable: cb_validator.score is missing; merge/install Lane V"
        )

    monkeypatch.setattr(cli, "official_scorer", missing)
    assert main(["eval-dev", "--controller", str(submission)]) == 2
    assert "cb_validator.score is missing" in capsys.readouterr().err


@pytest.mark.parametrize("jobs", ["0", "-1", "invalid"])
def test_jobs_positive(jobs, submission, capsys):
    assert main(["eval-dev", "--controller", str(submission), "--jobs", jobs]) == 2


def test_default_jobs_small():
    assert cli.parser().parse_args(["eval-dev", "--controller", "."]).jobs in (1, 2)


def test_official_eval_golden(submission, tmp_path, capsys):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    shutil.copyfile(ROOT / "scenarios/golden/G-003-merge-chain.json", scenarios / "one.json")
    code = main(["eval-dev", "--controller", str(submission), "--jobs", "1", "--scenarios", str(scenarios)])
    assert code == 1
    output = capsys.readouterr().out
    assert "G-003-merge-chain" in output and "0/1" in output


def test_official_run_matches_scorer(submission, tmp_path, capsys):
    from cb_validator.score import score
    from conveyorbench.engine.replay import read_replay

    scenario = ROOT / "scenarios/golden/G-003-merge-chain.json"
    replay = tmp_path / "episode.cbr.jsonl.gz"
    assert (
        main(["run", str(scenario), "--controller", str(submission), "--replay", str(replay), "--json"]) == 1
    )
    result = json.loads(capsys.readouterr().out)
    official = score(json.loads(scenario.read_text()), read_replay(replay), controller="cli-test")
    for field in ("counts", "metrics", "success", "failed_objectives", "validator_errors"):
        assert result[field] == official[field]


def test_eval_dispatches_process_workers_and_scorer(submission, tmp_path, capsys):
    """Exercise real subprocess workers and the independent streaming scorer."""
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    for number in (3, 15):
        source = next(
            p
            for p in sorted((ROOT / "scenarios/golden").glob(f"G-{number:03d}-*.json"))
            if not p.name.endswith(".expect.json")
        )
        shutil.copyfile(source, scenarios / source.name)
    assert (
        main(["eval-dev", "--controller", str(submission), "--scenarios", str(scenarios), "--jobs", "2"]) == 1
    )
    output = capsys.readouterr().out
    assert "G-003-merge-chain" in output and "G-015-hazmat-s1" in output
    assert "Success rate: 0/2 (0.00%)" in output
    assert "INVALID" not in output
