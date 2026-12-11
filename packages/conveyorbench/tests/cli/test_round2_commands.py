"""Round-two regressions for developer telemetry and independent scoring."""

import pytest
from conveyorbench.cli import main as cli
from conveyorbench.cli.main import main
from test_review_commands import GOLDEN


def test_devlog_hardlink_is_not_written(tmp_path, monkeypatch, capsys):
    victim = tmp_path / "victim.conf"
    victim.write_bytes(b"owner data\n")
    devlog = tmp_path / "linked-devlog"
    devlog.hardlink_to(victim)
    monkeypatch.setenv("CB_DEVLOG", str(devlog))
    assert main(["--help"]) == 0
    assert victim.read_bytes() == b"owner data\n"
    assert devlog.read_bytes() == b"owner data\n"


@pytest.mark.parametrize("change", ["flags", "flags-and-timing", "status", "fingerprint"])
def test_independent_scorer_result_is_preserved_and_compared(change, submission, monkeypatch):
    real = cli.official_scorer()

    def altered(scenario, replay):
        result = real(scenario, replay)
        if change.startswith("flags"):
            result["flags"] = ["evaluator_disagreement"]
        elif change == "status":
            result["status"] = "CONTROLLER_CRASH"
        else:
            result["fingerprint"] = "0" * 64
        return result

    monkeypatch.setattr(cli, "official_scorer", lambda: altered)
    if change == "flags-and-timing":
        from dataclasses import replace

        run_episode = cli.run_episode
        monkeypatch.setattr(
            cli, "run_episode", lambda *a, **kw: replace(run_episode(*a, **kw), timing_ms=[126])
        )
    result = cli.episode_summary(GOLDEN, submission, require_score=True)
    if change.startswith("flags"):
        assert "evaluator_disagreement" in result["flags"]
        if change == "flags-and-timing":
            assert "timing_sensitive" in result["flags"]
    else:
        assert any(f"engine/validator {change} mismatch" in error for error in result["validator_errors"])
        assert "evaluator_disagreement" in result["flags"]


@pytest.mark.parametrize("command", ["run", "check", "eval-dev"])
def test_fallback_warning_visible_in_cli(command, submission, tmp_path, monkeypatch, capsys):
    from conveyorbench.runner import local

    monkeypatch.setattr(local, "_tmpfs_namespace", list)
    if command == "run":
        arguments = ["run", str(GOLDEN), "--controller", str(submission), "--json"]
    elif command == "check":
        arguments = ["check", str(submission)]
    else:
        scenarios = tmp_path / "scenarios"
        scenarios.mkdir()
        (scenarios / "golden.json").write_bytes(GOLDEN.read_bytes())
        arguments = [
            "eval-dev",
            "--scenarios",
            str(scenarios),
            "--controller",
            str(submission),
            "--jobs",
            "1",
        ]
    assert main(arguments) == (0 if command == "check" else 1)
    output = capsys.readouterr()
    assert "/tmp isolation is not emulated" in output.out + output.err
    if command == "run":
        import json

        assert json.loads(output.out)["tmp_isolation"] is False
