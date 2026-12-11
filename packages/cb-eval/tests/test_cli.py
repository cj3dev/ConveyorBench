"""cb-eval CLI: import | run | stats, with --help text."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cb_eval.cli import build_parser, main

from .conftest import write_submission

NOOP = """
    from conveyorbench.sdk import Controller
    class TestController(Controller):
        pass
    """


def test_help_lists_all_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for word in ("import", "run", "stats", "compare"):
        assert word in out
    for command in ("import", "run", "stats", "compare"):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([command, "--help"])


def test_import_command_prints_sha256(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = write_submission(tmp_path / "sub", NOOP, name="cli-import")
    code = main(["import", str(src), str(tmp_path / "dest")])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["sha256"]) == 64
    assert payload["files"] == ["SUBMISSION.toml", "controller.py"]
    assert payload["name"] == "cli-import"
    assert Path(payload["canonical_tar"]).exists()


def test_import_command_rejects_bad_archive(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "sub"
    write_submission(src, NOOP)
    (src / "evil.so").write_bytes(b"\x7fELF")
    code = main(["import", str(src), str(tmp_path / "dest")])
    assert code == 2
    assert json.loads(capsys.readouterr().err)["reason"] == "extension"


def test_stats_command_leaderboard(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def attempt_dir(name: str, success: bool) -> Path:
        directory = tmp_path / name
        directory.mkdir()
        records = [
            {
                "scenario_id": f"S{i}",
                "success": success,
                "metrics": {"fg": 0.9 if success else 0.1},
                "status": "OK",
                "flags": [],
            }
            for i in range(6)
        ]
        (directory / "results.json").write_text(json.dumps(records))
        return directory

    good = ",".join(str(attempt_dir(f"good{i}", True)) for i in range(5))
    bad = ",".join(str(attempt_dir(f"bad{i}", False)) for i in range(5))
    code = main(
        [
            "stats",
            "--allow-unverified",
            "--system",
            f"good={good}",
            "--system",
            f"bad={bad}",
            "--replicates",
            "100",
            "--metric",
            "success",
            "--json",
            str(tmp_path / "board.json"),
        ]
    )
    assert code == 0
    board = json.loads(capsys.readouterr().out)
    assert board["metric"] == "success"
    assert board["systems"]["good"]["mean"] == 1.0
    assert board["systems"]["bad"]["mean"] == 0.0
    assert board["systems"]["good"]["method"] == "student_t"  # k = 5
    assert board["comparisons"]["bad vs good"]["mean_diff"] == -1.0
    assert board["model_comparison_ready"] is False
    assert board["evidence_level"] == "unverified"
    assert json.loads((tmp_path / "board.json").read_text()) == board


@pytest.mark.parametrize("dev", [True, False])
def test_run_command_with_injected_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, scenario_dir, dev
) -> None:
    import cb_eval.evaluate as evaluate_module

    real_evaluate = evaluate_module.evaluate

    def fake_evaluate(submission_dir, scenario_paths, out_dir, **kwargs):
        from .test_evaluate import FakeRunner, fake_scorer

        kwargs.pop("scorer", None)
        kwargs.pop("episode_runner", None)
        return real_evaluate(
            submission_dir, scenario_paths, out_dir, scorer=fake_scorer, episode_runner=FakeRunner(), **kwargs
        )

    # cmd_run does `from .evaluate import evaluate`, so patch the source module attribute.
    monkeypatch.setattr(evaluate_module, "evaluate", fake_evaluate)
    src = write_submission(tmp_path / "sub", NOOP)
    secret = tmp_path / "secret.key"
    secret.write_bytes(b"synthetic-independent-secret-0001")
    code = main(
        [
            "run",
            *(["--dev"] if dev else ["--secret-file", str(secret)]),
            "--submission",
            str(src),
            "--scenarios",
            str(scenario_dir),
            "--out",
            str(tmp_path / "out"),
            "--image",
            "img",
            "--determinism-sample",
            "0",
        ]
    )
    assert code == 0, capsys.readouterr().err
    summary = json.loads(capsys.readouterr().out)
    assert summary["scenarios"] == 3 and summary["status_counts"] == {"OK": 3}
    assert summary["successes"] == 3  # fake scorer passes OK runs
