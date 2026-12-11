"""Review regressions for telemetry, scoring, estimates and source immutability."""

import json
import os
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conveyorbench.cli import main as cli
from conveyorbench.cli.main import main, timing_summary

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "scenarios/golden/G-003-merge-chain.json"


def snapshot(path):
    return {str(p.relative_to(path)): p.read_bytes() if p.is_file() else None for p in path.rglob("*")}


@pytest.mark.parametrize("mode", ["subprocess", "inprocess"])
def test_run_does_not_touch_submission(mode, submission, monkeypatch, capsys):
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    before = snapshot(submission)
    assert main(["run", str(GOLDEN), "--controller", str(submission), "--mode", mode, "--json"]) == 1
    assert snapshot(submission) == before


def test_batch_reset_crash_is_scored_failure(submission, tmp_path, capsys):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    (scenarios / "a.json").write_bytes(GOLDEN.read_bytes())
    (submission / "controller.py").write_text(
        'class Sorter:\n def reset(self, info): raise RuntimeError("reset crash")\n def step(self, obs): return []\n'
    )
    before = snapshot(submission)
    assert (
        main(["eval-dev", "--controller", str(submission), "--scenarios", str(scenarios), "--jobs", "1"]) == 1
    )
    out = capsys.readouterr().out
    assert "CONTROLLER_CRASH\tFAIL" in out
    assert "INVALID" not in out
    assert snapshot(submission) == before


def test_timing_summary_exact():
    assert timing_summary([60, 10, 90, 40, 80, 20, 100, 50, 30, 70]) == {"p50": 50, "p95": 100, "max": 100}
    assert timing_summary([]) == {"p50": None, "p95": None, "max": None}


def test_devlog_does_not_follow_symlink(tmp_path, monkeypatch, capsys):
    victim = tmp_path / "victim"
    victim.write_text("unchanged")
    link = tmp_path / "log"
    link.symlink_to(victim)
    monkeypatch.setenv("CB_DEVLOG", str(link))
    assert main(["--help"]) == 0
    assert victim.read_text() == "unchanged"


def test_devlog_fifo_never_blocks(tmp_path, monkeypatch, capsys):
    # Inspect flags before opening so the failing-first run cannot hang itself.
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    monkeypatch.setenv("CB_DEVLOG", str(fifo))
    real = os.open
    flags_seen = []

    def inspect_flags(path, flags, *a, **kw):
        if Path(path) == fifo:
            flags_seen.append(flags)
            assert flags & os.O_NONBLOCK and flags & os.O_NOFOLLOW
        return real(path, flags, *a, **kw)

    monkeypatch.setattr(os, "open", inspect_flags)
    # Before the fix Path.open would block: intercept that call as a failing assertion.
    original_path_open = Path.open

    def path_open(path, *a, **kw):
        if path == fifo:
            pytest.fail("devlog must use nonblocking os.open")
        return original_path_open(path, *a, **kw)

    monkeypatch.setattr(Path, "open", path_open)
    assert main(["--help"]) == 0
    assert flags_seen


def test_devlog_known_commands_and_real_code(submission, devlog, capsys):
    assert main(["private-secret-path"]) == 2
    assert main(["run", str(GOLDEN), "--controller", str(submission)]) == 1
    logs = [json.loads(line) for line in devlog.read_text().splitlines()]
    assert [(r["subcommand"], r["exit_code"]) for r in logs] == [("help", 2), ("run", 1)]


def test_devlog_unwritable_directory(tmp_path, monkeypatch, capsys):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    monkeypatch.setenv("CB_DEVLOG", str(locked / "log"))
    try:
        assert main(["--help"]) == 0
    finally:
        locked.chmod(0o700)


def result(status="OK", success=True, fp="a", times=None, errors=None):
    return {
        "scenario_id": "test",
        "status": status,
        "success": success,
        "fingerprint": fp,
        "timing_ms": {"p50": 0, "p95": 0, "max": max(times or [0])},
        "step_timing_ms": times or [],
        "elapsed_ms": sum(times or []),
        "metrics": {"fg": int(success)},
        "failed_objectives": [],
        "score_available": True,
        "validator_errors": errors or [],
        "flags": [],
    }


def test_repeat_flags_and_jobs_cap(submission, tmp_path, monkeypatch, capsys):
    from conveyorbench.cli.evaluate import evaluate

    (tmp_path / "one.json").write_bytes(GOLDEN.read_bytes())
    runs = iter([result(fp="a", times=[126]), result(fp="b", success=False)])
    monkeypatch.setattr(cli, "episode_summary", lambda *a, **kw: next(runs))
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    jobs = []

    def pool(**kw):
        jobs.append(kw["max_workers"])
        return ThreadPoolExecutor(**kw)

    args = Namespace(controller=submission, scenarios=tmp_path, jobs=900, repeat=2)
    assert evaluate(args, pool_factory=pool, scorer_loader=lambda: None) == 1
    out = capsys.readouterr().out
    assert jobs == [2]
    assert "local estimate" in out
    assert "timing_sensitive" in out and "nondeterministic" in out


def test_repeat_option():
    args = cli.parser().parse_args(["eval-dev", "--controller", ".", "--repeat", "2"])
    assert args.repeat == 2


def test_default_set_generated_not_cwd(submission, tmp_path, monkeypatch, capsys):
    from conveyorbench.cli.evaluate import evaluate
    from conveyorbench.scenarios import devset

    calls = []

    def generate(directory):
        calls.append(Path(directory))
        (Path(directory) / "public.json").write_bytes(GOLDEN.read_bytes())

    monkeypatch.setattr(devset, "write_dev_set", generate)
    monkeypatch.setattr(cli, "episode_summary", lambda *a, **kw: result())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scenarios/dev").mkdir(parents=True)
    (tmp_path / "scenarios/dev/poison.json").write_text("cwd must never be scored")
    args = cli.parser().parse_args(["eval-dev", "--controller", str(submission)])
    assert evaluate(args, pool_factory=ThreadPoolExecutor, scorer_loader=lambda: None) == 0
    out = capsys.readouterr().out
    assert len(calls) == 1 and not calls[0].exists()
    assert "MANIFEST SHA-256:" in out and "dev-2026-1" in out


def test_mixed_aggregation(submission, tmp_path, monkeypatch, capsys):
    from conveyorbench.cli.evaluate import evaluate

    for name in ["pass", "fail", "invalid"]:
        (tmp_path / f"{name}.json").write_bytes(GOLDEN.read_bytes())
    outcomes = {
        "pass": result(),
        "fail": result(status="CONTROLLER_CRASH", success=False),
        "invalid": result(success=False, errors=["chain broken"]),
    }
    monkeypatch.setattr(cli, "episode_summary", lambda path, *a, **kw: outcomes[Path(path).stem])
    args = Namespace(controller=submission, scenarios=tmp_path, jobs=1, repeat=1)
    assert evaluate(args, pool_factory=ThreadPoolExecutor, scorer_loader=lambda: None) == 2
    out = capsys.readouterr().out
    assert "\tPASS\t" in out and "\tFAIL\t" in out and "\tINVALID\t" in out
    assert "Success rate: 1/3 (33.33%)" in out


def test_devlog_fifo_with_reader_is_not_written(tmp_path, monkeypatch, capsys):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    monkeypatch.setenv("CB_DEVLOG", str(fifo))
    try:
        assert main(["--help"]) == 0
        assert os.read(reader, 4096) == b""
    finally:
        os.close(reader)


def test_default_manifest_is_reproducible(submission, tmp_path, monkeypatch, capsys):
    from conveyorbench.canon import canonical_hash, sha256_hex
    from conveyorbench.cli.evaluate import evaluate
    from conveyorbench.scenarios.devset import DEV_KEY_ID, write_dev_set

    paths = write_dev_set(tmp_path / "expected")
    expected = canonical_hash(
        {
            "key_id": DEV_KEY_ID,
            "scenarios": [{"path": p.name, "sha256": sha256_hex(p.read_bytes())} for p in sorted(paths)],
        }
    )
    seen = []

    def fake(path, *a, **kw):
        seen.append(Path(path).name)
        return result()

    monkeypatch.setattr(cli, "episode_summary", fake)
    args = cli.parser().parse_args(["eval-dev", "--controller", str(submission), "--jobs", "1"])
    assert evaluate(args, pool_factory=ThreadPoolExecutor, scorer_loader=lambda: None) == 0
    output = capsys.readouterr().out
    assert f"MANIFEST SHA-256: {expected}" in output
    assert sorted(seen) == sorted(p.name for p in paths) and len(seen) == 24


def test_real_scoring_mixed_aggregation(submission, tmp_path, capsys):
    scenarios = tmp_path / "mixed"
    scenarios.mkdir()
    raw = json.loads(GOLDEN.read_text())
    raw["id"] = "review-fail"
    (scenarios / "fail.json").write_text(json.dumps(raw))
    raw["id"] = "review-pass"
    raw["events"][0]["prio"] = "EXPRESS"
    (scenarios / "pass.json").write_text(json.dumps(raw))
    (scenarios / "invalid.json").write_text("not JSON")
    (submission / "controller.py").write_text(
        "class Sorter:\n def reset(self, info): pass\n"
        " def step(self, obs): return [{'op':'set_table','node':'DV1','table':{'D_A':1,'D_B':0}}]\n"
    )
    assert (
        main(["eval-dev", "--controller", str(submission), "--scenarios", str(scenarios), "--jobs", "2"]) == 2
    )
    output = capsys.readouterr().out
    assert "review-pass\tOK\tPASS" in output
    assert "review-fail\tOK\tFAIL" in output
    assert "invalid\tCLI_ERROR\tINVALID" in output
    assert "Success rate: 1/3 (33.33%)" in output
