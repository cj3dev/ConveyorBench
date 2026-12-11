"""Batch evaluation logic with an injected episode runner and scorer (no Docker, no cb_validator)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from cb_eval.evaluate import evaluate, stratified_sample, timing_flags, worse_of
from conveyorbench.engine import Engine, ReplayWriter, read_replay
from conveyorbench.runner.local import EpisodeResult

from .conftest import write_submission

SECRET = b"unit-test-controller-seed-secret"
NOOP = """
    from conveyorbench.sdk import Controller
    class TestController(Controller):
        pass
    """


class FakeRunner:
    """Runs the real engine in-process with scripted behaviour per (scenario, call index)."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.behaviour: dict[str, list[str]] = {}  # scenario id -> behaviour per call
        self.lock = threading.Lock()
        self.concurrent = 0
        self.max_concurrent = 0

    def __call__(self, scenario, submission, *, image, replay_path, controller_seed, limits):
        with self.lock:
            index = self.calls.get(scenario.id, 0)
            self.calls[scenario.id] = index + 1
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            plan = self.behaviour.get(scenario.id, [])
            mode = plan[index] if index < len(plan) else "ok"
            engine = Engine(
                scenario, controller_seed=controller_seed, limits=limits, replay=ReplayWriter(replay_path)
            )
            if mode == "infra-before-reset":
                return EpisodeResult(
                    "EVAL_INFRA_ERROR", {"fingerprint": "0" * 64, "infra_error": "boom"}, None, [], ""
                )
            observation = engine.reset()
            timing = []
            while observation is not None:
                tick = observation["tick"]
                actions = []
                if mode.startswith("fg=") and tick == 0:
                    actions = [{"op": "note", "text": mode}]  # changes the replay -> different fingerprint
                if mode == "timeout" and tick == 5:
                    engine.abort("CONTROLLER_TIMEOUT")
                    return EpisodeResult("CONTROLLER_TIMEOUT", engine.summary(), str(replay_path), timing, "")
                if mode == "slow-step" and tick == 2:
                    timing.append(limits["step_ms"] // 2)
                else:
                    timing.append(1)
                observation = engine.step(actions)
            return EpisodeResult("OK", engine.summary(), str(replay_path), timing, "")
        finally:
            with self.lock:
                self.concurrent -= 1


def fake_scorer(scenario: dict, path: Path, *, controller: str) -> dict:
    records = read_replay(path)  # tiny fixtures only; production uses score_file
    header, footer = records[0], records[-1]
    notes = [n for r in records if r.get("type") == "tick" for n in r.get("note", [])]
    fg = 1.0 if footer["status"] == "OK" else 0.0
    for note in notes:
        text = note[0] if isinstance(note, list) else note.get("text", "")  # replay note = [text, anchor]
        if isinstance(text, str) and text.startswith("fg="):
            fg = float(text[3:])
    return {
        "scenario_id": header["scenario_id"],
        "scenario_sha256": header["scenario_sha256"],
        "controller": controller,
        "status": footer["status"],
        "flags": [],
        "fingerprint": footer["fingerprint"],
        "counts": {},
        "metrics": {"fg": fg},
        "success": footer["status"] == "OK" and fg >= 0.5,
        "failed_objectives": [] if footer["status"] == "OK" else ["status"],
        "api_errors": {},
        "validator_errors": [],
    }


def test_timing_flags_rule() -> None:
    limits = {"step_ms": 400, "episode_ms": 10000}
    assert timing_flags([1, 2, 3], limits) is False
    assert timing_flags([1, 101, 3], limits) is True  # a step over 25% of step_ms
    assert timing_flags([50] * 51, limits) is True  # episode over 25% of episode_ms
    assert timing_flags([], limits) is False


def test_worse_of_success_then_fg() -> None:
    ok_high = {"success": True, "metrics": {"fg": 0.9}}
    ok_low = {"success": True, "metrics": {"fg": 0.3}}
    failed = {"success": False, "metrics": {"fg": 0.95}}
    assert worse_of(ok_high, failed) is failed
    assert worse_of(failed, ok_high) is failed
    assert worse_of(ok_high, ok_low) is ok_low
    assert worse_of(ok_low, ok_high) is ok_low
    assert worse_of(ok_high, dict(ok_high)) is ok_high


def test_stratified_sample_round_robins_families() -> None:
    from cb_eval.evaluate import _ScenarioJob

    class S:
        def __init__(self, id):
            self.id = id

    jobs = [
        _ScenarioJob(Path(f"{name}.json"), {"provenance": {"family": fam}}, S(name))
        for name, fam in [
            ("n1", "NOMINAL"),
            ("n2", "NOMINAL"),
            ("n3", "NOMINAL"),
            ("s1", "SURGE"),
            ("d1", "DISRUPT"),
        ]
    ]
    assert [j.id for j in stratified_sample(jobs, 3)] == ["d1", "n1", "s1"]
    assert [j.id for j in stratified_sample(jobs, 10)] == ["d1", "n1", "s1", "n2", "n3"]


def _scenarios(scenario_dir: Path) -> list[Path]:
    return sorted(scenario_dir.glob("*.json"))


def test_evaluate_writes_replays_timing_results_and_manifest(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        _scenarios(scenario_dir),
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        workers=2,
    )
    ids = [r["scenario_id"] for r in results]
    assert ids == sorted(ids) and len(ids) == 3
    assert all(r["status"] == "OK" and r["flags"] == [] for r in results)
    out = tmp_path / "out"
    for sid in ids:
        assert (out / "results" / f"{sid}.json").exists()
        assert (out / "replays" / f"{sid}.run0.cbr.jsonl.gz").exists()
        assert (out / "replays" / f"{sid}.run1.cbr.jsonl.gz").exists()  # determinism sample covers all 3
        assert json.loads((out / "timing" / f"{sid}.run0.json").read_text())["step_ms"]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["nondeterministic"] is False
    assert manifest["determinism_sample"] == ids
    assert manifest["status_counts"] == {"OK": 3}
    assert runner.max_concurrent <= 2
    assert json.loads((out / "results.json").read_text()) == results


def test_evaluate_concurrency_capped_at_two(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    sub = write_submission(tmp_path / "sub", NOOP)
    evaluate(
        sub,
        _scenarios(scenario_dir),
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        workers=8,
    )
    assert runner.max_concurrent <= 2


def test_timeout_is_rerun_once_and_rerun_is_final(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)
    first_id = json.loads(paths[0].read_text())["id"]
    runner.behaviour[first_id] = ["timeout", "ok"]
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    by_id = {r["scenario_id"]: r for r in results}
    assert by_id[first_id]["status"] == "OK"
    assert by_id[first_id]["flags"] == ["timing_sensitive"]
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert len(manifest["runs"][first_id]) == 2
    assert (tmp_path / "out" / "timing" / f"{first_id}.run0-timeout-rerun.json").exists()
    assert runner.calls[first_id] == 2


@pytest.mark.parametrize("plans", [["timeout", "fg=0.9"], ["timeout", "timeout"]])
def test_timeout_cannot_be_rerolled(tmp_path, scenario_dir, plans):
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)[:1]
    sid = json.loads(paths[0].read_text())["id"]
    runner.behaviour[sid] = plans
    sub = write_submission(tmp_path / "sub", NOOP)
    result = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )[0]
    assert result["status"] == "CONTROLLER_TIMEOUT"
    assert not result["success"] and result["metrics"]["fg"] == 0
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert len(manifest["runs"][sid]) == (3 if plans[1] != "timeout" else 2)


def test_timing_sensitive_flag_from_sidecar(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)
    first_id = json.loads(paths[0].read_text())["id"]
    runner.behaviour[first_id] = ["slow-step"]
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    by_id = {r["scenario_id"]: r for r in results}
    assert by_id[first_id]["flags"] == ["timing_sensitive"]
    assert all(by_id[i]["flags"] == [] for i in by_id if i != first_id)


def test_nondeterminism_triggers_full_rerun_and_worse_of_two(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner.behaviour[ids[0]] = ["fg=0.9", "fg=0.3"]  # differs between runs -> nondeterministic
    runner.behaviour[ids[2]] = ["fg=0.4", "fg=0.8"]  # worse run is the first one
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=1,
    )
    by_id = {r["scenario_id"]: r for r in results}
    # Sample of 1 = first id (stratified, sorted): differs -> everything re-run.
    assert all(runner.calls[i] == 2 for i in ids)
    assert by_id[ids[0]]["flags"] == ["nondeterministic"] and by_id[ids[0]]["metrics"]["fg"] == 0.3
    assert by_id[ids[0]]["success"] is False
    assert by_id[ids[2]]["flags"] == ["nondeterministic"] and by_id[ids[2]]["metrics"]["fg"] == 0.4
    assert by_id[ids[1]]["flags"] == []  # identical runs: no flag
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert manifest["nondeterministic"] is True
    assert manifest["nondeterministic_scenarios"] == sorted([ids[0], ids[2]])


def test_infra_error_is_retried_then_recorded(tmp_path: Path, scenario_dir: Path) -> None:
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)[:1]
    sid = json.loads(paths[0].read_text())["id"]
    runner.behaviour[sid] = ["infra-before-reset", "ok"]
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    assert results[0]["status"] == "OK" and runner.calls[sid] == 2

    runner = FakeRunner()
    runner.behaviour[sid] = ["infra-before-reset"] * 3
    results = evaluate(
        sub,
        paths,
        tmp_path / "out2",
        controller_seed_secret=SECRET,
        image="img",
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    assert results[0]["status"] == "EVAL_INFRA_ERROR" and results[0]["success"] is False
    assert runner.calls[sid] == 3


def test_evaluator_disagreement_flag(tmp_path: Path, scenario_dir: Path) -> None:
    def lying_scorer(scenario, records, *, controller):
        result = fake_scorer(scenario, records, controller=controller)
        result["fingerprint"] = "f" * 64
        return result

    runner = FakeRunner()
    paths = _scenarios(scenario_dir)[:1]
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        scorer=lying_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    assert results[0]["flags"] == ["evaluator_disagreement"]
    assert json.loads((tmp_path / "out" / "manifest.json").read_text())["evaluator_disagreements"] == [
        results[0]["scenario_id"]
    ]


def test_secret_must_be_bytes() -> None:
    with pytest.raises(ValueError):
        evaluate(Path("."), [], Path("/tmp/x"), controller_seed_secret="short")  # type: ignore[arg-type]


def test_real_scorer_results_are_schema_valid(tmp_path: Path, scenario_dir: Path) -> None:
    from cb_validator.score import score_file

    assert callable(score_file)
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "conveyorbench-0.1.schema.json").read_text()
    )
    validator = jsonschema.Draft202012Validator({"$ref": "#/$defs/Result", "$defs": schema["$defs"]})
    runner = FakeRunner()
    sub = write_submission(tmp_path / "sub", NOOP)
    results = evaluate(
        sub,
        _scenarios(scenario_dir),
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="img",
        episode_runner=runner,
        determinism_sample=0,
    )
    for result in results:
        validator.validate(result)
        assert result["status"] == "OK" and result["success"] is False  # no-op scores at the floor
        assert result["flags"] == []


def test_confirmed_timeout_does_not_replace_determinism_run(tmp_path, scenario_dir):
    runner = FakeRunner()
    paths = _scenarios(scenario_dir)
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner.behaviour[ids[0]] = ["fg=0.9", "fg=0.3"]
    runner.behaviour[ids[2]] = ["timeout", "ok", "fg=0.2"]
    results = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=1,
    )
    assert runner.calls[ids[2]] == 3
    result = {r["scenario_id"]: r for r in results}[ids[2]]
    assert "nondeterministic" in result["flags"]
    assert result["metrics"]["fg"] == 0.2


def test_missing_replay_retains_controller_attribution(tmp_path, scenario_dir):
    def crash(*a, **kw):
        return EpisodeResult("CONTROLLER_CRASH", {}, None, [], "", "P_EXITED")

    result = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        _scenarios(scenario_dir)[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=crash,
        determinism_sample=0,
    )[0]
    assert result["status"] == "CONTROLLER_CRASH"
    assert result["metrics"]["fg"] == 0 and not result["success"]
    assert "evaluator_disagreement" in result["flags"]


def test_score_file_owns_reader_caps(tmp_path, scenario_dir):
    from cb_validator.score import score_file

    def capped(scenario, path, **kwargs):
        return score_file(scenario, path, max_decompressed=1024, **kwargs)

    result = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        _scenarios(scenario_dir)[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=capped,
        episode_runner=FakeRunner(),
        determinism_sample=0,
    )[0]
    assert result["validator_errors"]
    assert "evaluator_disagreement" in result["flags"]


def test_corrupt_deflate_is_reported_without_crashing_batch(tmp_path, scenario_dir):
    def corrupt(*a, **kw):
        # Valid gzip header followed by deflate's reserved block type (BTYPE=3).
        Path(kw["replay_path"]).write_bytes(b"\x1f\x8b\x08\x00" + b"\0" * 6 + b"\x07" + b"\0" * 8)
        return EpisodeResult("RESOURCE_LIMIT", {}, str(kw["replay_path"]), [], "")

    result = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        _scenarios(scenario_dir)[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        episode_runner=corrupt,
        scorer=fake_scorer,
        determinism_sample=0,
    )[0]
    assert result["status"] == "RESOURCE_LIMIT"
    assert result["flags"] == ["evaluator_disagreement"]


def test_default_scorer_is_the_validator_score_file_function(tmp_path):
    """Integration guard: the production scorer is cb_validator.score.score, a function, not its module."""
    from cb_eval.evaluate import _default_scorer

    root = Path(__file__).resolve().parents[3]
    raw = json.loads((root / "scenarios/golden/G-001-merge-rr-pointer.json").read_text())
    from conveyorbench.engine import load_scenario

    path = tmp_path / "guard.cbr.jsonl.gz"
    writer = ReplayWriter(path, retain=False)
    engine = Engine(load_scenario(raw), controller_seed=0, replay=writer)
    obs = engine.reset()
    while obs is not None:
        obs = engine.step([])
    scorer = _default_scorer()
    result = scorer(raw, path, controller="guard")
    assert result["status"] == "OK"
    assert set(result) >= {"counts", "metrics", "success"}
