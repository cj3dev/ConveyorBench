import json
from pathlib import Path

import pytest
from conveyorbench.cli.main import main

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "scenarios/golden/G-003-merge-chain.json"


@pytest.mark.parametrize("mode", ["subprocess", "inprocess"])
def test_run_golden_json(mode, submission, tmp_path, capsys, devlog):
    replay = tmp_path / "run.cbr.jsonl.gz"
    # With official scoring installed, the no-op sorter fails its objectives.
    code = main(
        [
            "run",
            str(GOLDEN),
            "--controller",
            str(submission),
            "--mode",
            mode,
            "--json",
            "--replay",
            str(replay),
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    assert code == 1
    assert summary["status"] == "OK"
    assert summary["counts"]["arrived"] == 2
    assert len(summary["fingerprint"]) == 64
    assert set(summary["timing_ms"]) == {"p50", "p95", "max"}
    assert summary["action_errors"] == {}
    assert replay.read_bytes()[:2] == b"\x1f\x8b"
    log = json.loads(devlog.read_text())
    assert log == {"ts": log["ts"], "subcommand": "run", "exit_code": code}
    assert isinstance(log["ts"], int)


def test_run_dev(submission, capsys):
    code = main(
        [
            "run",
            str(ROOT / "scenarios/dev/dev-nominal-001.json"),
            "--controller",
            str(submission),
            "--mode",
            "inprocess",
        ]
    )
    output = capsys.readouterr().out
    assert code == 1
    assert "Status: OK" in output
    assert "arrived" in output and "p95" in output


def test_run_reports_violation_limit_and_action_errors(submission, tmp_path, capsys):
    scenario = json.loads((ROOT / "scenarios/golden/G-015-hazmat-s1.json").read_text())
    scenario["horizon"] = 80
    for node in scenario["layout"]["nodes"]:
        if node["kind"] == "INDUCT":
            node["queue_capacity"] = 100
        elif node["kind"] == "CHUTE":
            node["capacity"] = 100
    for truck in scenario["trucks"]:
        truck["departs_at"] = 79
    arrival = scenario["events"][0]
    scenario["events"] = [dict(arrival, item=i) for i in range(1, 26)]
    path = tmp_path / "many-violations.json"
    path.write_text(json.dumps(scenario))
    (submission / "controller.py").write_text(
        "class Sorter:\n    def reset(self, info): pass\n"
        "    def step(self, obs): return ["
        "{'op':'set_table', 'node':'DV1', 'table':{'D_B':1}}, {'op':'unknown'}]\n"
    )
    code = main(["run", str(path), "--controller", str(submission), "--mode", "inprocess", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["violation_count"] == 50
    assert len(result["violations"]) == 20
    assert result["violations"][0] == {"tick": 1, "code": "S1_HAZMAT_ZONE", "item": 1, "segment": "s3"}
    assert result["action_errors"] == {"E_UNKNOWN_OP": 80}


def test_run_crash_is_nonzero(submission, capsys):
    (submission / "controller.py").write_text(
        "class Sorter:\n    def reset(self, info): raise RuntimeError('broken reset')\n"
    )
    assert main(["run", str(GOLDEN), "--controller", str(submission), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "CONTROLLER_CRASH"


def test_reset_crash_cannot_reuse_old_replay(submission, tmp_path, capsys):
    replay = tmp_path / "old.cbr.jsonl.gz"
    main(["run", str(GOLDEN), "--controller", str(submission), "--json", "--replay", str(replay)])
    capsys.readouterr()
    assert replay.exists()
    (submission / "controller.py").write_text(
        "class Sorter:\n    def reset(self, info): raise RuntimeError('reset failure')\n"
    )
    assert main(["run", str(GOLDEN), "--controller", str(submission), "--json", "--replay", str(replay)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["score_available"] is True
    assert result["validator_errors"] == []
    assert result["status"] == "CONTROLLER_CRASH"
    assert result["success"] is False
    assert replay.exists()


def test_inprocess_prints_do_not_corrupt_json(submission, capsys):
    (submission / "controller.py").write_text(
        "print('import diagnostic')\nclass Sorter:\n"
        "    def reset(self, info): print('reset diagnostic')\n"
        "    def step(self, obs): print('step diagnostic'); return []\n"
    )
    code = main(["run", str(GOLDEN), "--controller", str(submission), "--mode", "inprocess", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert "import diagnostic" in result["log_tail"] and "step diagnostic" in result["log_tail"]


@pytest.mark.parametrize("split", ["dev", "hidden-shift"])
def test_gen_public_key_reproducible(split, tmp_path, capsys):
    paths = [tmp_path / "a.json", tmp_path / "b.json"]
    docks = 2 if split == "dev" else 4
    for path in paths:
        assert (
            main(
                [
                    "gen",
                    "--family",
                    "NOMINAL",
                    "--index",
                    "31",
                    "--split",
                    split,
                    "--param",
                    f"docks={docks}",
                    "--out",
                    str(path),
                ]
            )
            == 0
        )
    assert paths[0].read_bytes() == paths[1].read_bytes()
    value = json.loads(paths[0].read_text())
    assert value["provenance"]["key_id"] == "dev-2026-1"
    assert value["provenance"]["params"]["docks"] == docks
    assert value["provenance"]["split"] == split


@pytest.mark.parametrize(
    "arguments",
    [
        ["--key", "secret"],
        ["--seed", "1"],
        ["--param", "docks=2.0"],
        ["--param", "missing-equals"],
        ["--param", "docks=2", "--param", "docks=3"],
    ],
)
def test_gen_bad_arguments(arguments, tmp_path, capsys):
    assert (
        main(["gen", "--family", "NOMINAL", "--index", "1", "--out", str(tmp_path / "bad.json"), *arguments])
        == 2
    )
    assert not (tmp_path / "bad.json").exists()


def test_view_instructions_only(tmp_path, capsys):
    replay = tmp_path / "example.cbr.jsonl.gz"
    replay.touch()
    assert main(["view", str(replay)]) == 0
    output = capsys.readouterr().out
    # The instructions must name the viewer's button exactly, so that someone following them finds it.
    assert str(replay) in output and "viewer" in output and "Open replay file" in output


def test_logging_parse_errors_and_help(devlog, capsys):
    assert main(["run"]) == 2
    assert main(["--help"]) == 0
    rows = [json.loads(line) for line in devlog.read_text().splitlines()]
    assert [(r["subcommand"], r["exit_code"]) for r in rows] == [("run", 2), ("help", 0)]


def test_unwritable_log_does_not_fail(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CB_DEVLOG", str(tmp_path))
    assert main(["--help"]) == 0


def test_missing_file_is_precise_and_logged(devlog, capsys):
    assert main(["render", "missing.cbr.jsonl", "--tick", "0"]) == 2
    assert "missing.cbr.jsonl" in capsys.readouterr().err
    assert json.loads(devlog.read_text())["exit_code"] == 2
