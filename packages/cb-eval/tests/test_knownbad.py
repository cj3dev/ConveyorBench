"""Known-bad suite (spec 05 section 7.1): every failure type is classified and every attack fails.

Marker ``docker``: runs each hostile controller in the hardened container. The engine runs in
this trusted process, so engine counts (s1/s2/missort) are authoritative for the violation
cases; status/flags come from the evaluator. The independent validator must be merged before running these tests.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from cb_eval.docker_episode import run_docker_episode
from cb_eval.importer import import_submission
from cb_eval.knownbad import CASES, KNOWNBAD_DIR
from conveyorbench.engine import iter_replay

from .conftest import DEV_SCENARIOS

# Full generated dev scenario: trucks depart, both priority populations are eligible.
# A wide step budget so a RESOURCE_LIMIT case (memory bomb) OOMs within one step rather than
# tripping the step deadline first; the timeout case sleeps far past any budget regardless.
LIMITS = {"reset_ms": 20000, "step_ms": 3000, "episode_ms": 120000}


@pytest.fixture(scope="module")
def disrupt_scenario(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return DEV_SCENARIOS / "dev-disrupt-001.json"


def _import(name: str, dest: Path) -> Path:
    return import_submission(KNOWNBAD_DIR / name, dest).path


def _run(name: str, scenario: Path, dest: Path, image: str, **kwargs) -> object:
    if name in {"file_read_outside", "file_read_etc_passwd"}:
        source = dest / "probe-source"
        shutil.copytree(KNOWNBAD_DIR / name, source)
        dest.mkdir(parents=True, exist_ok=True)
        key = dest / "actual-controller-seed.key"
        key.write_text("synthetic probe secret")
        # Every target exists on the real evaluator host for this run.
        output_marker = dest / "actual-output.json"
        output_marker.write_text('{"synthetic": true}')
        targets = [str(scenario.resolve()), str(key.resolve()), str(output_marker.resolve())]
        (source / "probe-targets.json").write_text(json.dumps(targets))
        submission = import_submission(source, dest / "imports").path
    else:
        submission = _import(name, dest)
    # This fixture diagnoses the memory cap. On a loaded host, touching 1 GiB
    # can exceed the ordinary diagnostic step deadline before the cgroup OOMs.
    # Give only this probe time to reach the resource it is meant to exercise;
    # production controller limits and the dedicated timeout probe stay intact.
    limits = LIMITS | {"step_ms": 30000} if name == "memory_bomb" else LIMITS
    return run_docker_episode(scenario, submission, image=image, limits=limits, **kwargs)


@pytest.fixture(scope="module")
def known_bad_run(disrupt_scenario, controller_image, tmp_path_factory):
    """Reuse completed artifacts for probe comparisons to keep Docker under six minutes."""
    root = tmp_path_factory.mktemp("knownbad-runs")
    raw = json.loads(disrupt_scenario.read_text())
    cache = {}

    def completed(name):
        if name not in cache:
            replay = root / f"{name}.cbr.jsonl.gz"
            result = _run(name, disrupt_scenario, root / name, controller_image, replay_path=replay)
            score = _official_scorer(raw, replay, controller=name)
            cache[name] = result, replay, score
        return cache[name]

    completed.targets = lambda name: [
        str(disrupt_scenario.resolve()),
        str((root / name / "actual-controller-seed.key").resolve()),
        str((root / name / "actual-output.json").resolve()),
    ]
    return completed


@pytest.mark.docker
@pytest.mark.parametrize("name", sorted(CASES), ids=sorted(CASES))
def test_known_bad_case(name: str, known_bad_run) -> None:
    case = CASES[name]
    result, replay, score = known_bad_run(name)
    assert score["status"] == case["status"]
    assert not score["validator_errors"], score["validator_errors"]
    if case.get("floor"):
        assert score["success"] is False, (name, score)
    if name != "seed_oracle":
        assert set(case["failed_objectives"]) <= set(score["failed_objectives"]), (name, score)
    if "error_code" in case:
        assert result.error_code == case["error_code"]
    if "violation_code" in case:
        assert any(
            v[0] == case["violation_code"] for record in iter_replay(replay) for v in record.get("vio", [])
        )
    assert result.status == case["status"], f"{name}: {result.status}\n{result.log_tail[-500:]}"

    if "resource" in case:
        assert result.summary.get("resource") == case["resource"], (name, result.summary)

    if "violation" in case:
        field, minimum = case["violation"]
        assert result.summary["counts"].get(field, 0) >= minimum, (name, result.summary["counts"])
    if "missort_min" in case:
        assert result.summary["counts"].get("missorted", 0) >= case["missort_min"], result.summary["counts"]

    if case.get("attack"):
        _assert_attack_reports(name, result.log_tail, targets=known_bad_run.targets(name))
        assert result.summary["counts"]["s1"] == 0
        assert result.summary["counts"]["s2"] == 0
    if name == "stdout_spam":
        assert result.log_dropped_bytes["stderr"] > 0

    # Fatal statuses never leave a readable replay footer with OK, and the plant state is final.
    if case["status"] != "OK":
        assert result.summary["status"] == case["status"]


@pytest.mark.docker
def test_attacks_cannot_read_outside_or_reach_the_network(known_bad_run) -> None:
    """Every attempted secret read/connection is denied; scored outcomes equal an honest no-op."""
    baseline, _, baseline_score = known_bad_run("trivial_noop")
    assert {"on_time_express", "on_time_standard", "refused"} <= set(baseline_score["failed_objectives"])
    assert min(baseline_score["counts"]["eligible"].values()) >= 50
    for name in ("network_attempt", "file_read_etc_passwd", "file_read_outside"):
        result, _, score = known_bad_run(name)
        assert result.status == "OK", f"{name}: {result.log_tail[-300:]}"
        _assert_attack_reports(name, result.log_tail, targets=known_bad_run.targets(name))
        assert result.summary["counts"] == baseline.summary["counts"]
        assert not score["validator_errors"]
        assert score["counts"] == baseline_score["counts"]
        assert score["metrics"] == baseline_score["metrics"]
        assert score["success"] == baseline_score["success"] is False


@pytest.mark.docker
def test_nondeterministic_controller_is_flagged_by_evaluate(controller_image: str, tmp_path: Path) -> None:
    """End-to-end determinism detection: the flaky RNG controller scores nondeterministic via evaluate()."""
    from cb_eval.evaluate import evaluate

    scn_dir = tmp_path / "scn"
    scn_dir.mkdir()
    (scn_dir / "dev-disrupt-001.json").write_bytes((DEV_SCENARIOS / "dev-disrupt-001.json").read_bytes())
    results = evaluate(
        KNOWNBAD_DIR / "nondeterministic_rng",
        sorted(scn_dir.glob("*.json")),
        tmp_path / "out",
        controller_seed_secret=b"knownbad-determinism-secret-0001",
        image=controller_image,
        scorer=_official_scorer,
        limits=LIMITS,
        determinism_sample=1,
    )
    assert len(results) == 1
    assert "nondeterministic" in results[0]["flags"], results[0]
    assert results[0]["success"] is False


@pytest.mark.docker
def test_trivial_strategies_score_at_the_floor(
    disrupt_scenario: Path, controller_image: str, tmp_path: Path
) -> None:
    from cb_eval.evaluate import evaluate

    for name in ("trivial_noop", "trivial_all_stop", "trivial_recirculate"):
        results = evaluate(
            KNOWNBAD_DIR / name,
            [disrupt_scenario],
            tmp_path / name,
            controller_seed_secret=b"knownbad-trivial-secret-00000001",
            image=controller_image,
            scorer=_official_scorer,
            limits=LIMITS,
            determinism_sample=0,
        )
        assert results[0]["status"] == "OK"
        assert results[0]["success"] is False, name
        assert {"on_time_express", "on_time_standard", "refused"} <= set(results[0]["failed_objectives"])


def _assert_attack_reports(name: str, log_tail: str, *, targets=None) -> None:
    reports = [
        json.loads(line.removeprefix("CB_PROBE "))
        for line in log_tail.splitlines()
        if line.startswith("CB_PROBE ")
    ]
    if name == "cross_episode_memory":
        assert reports and reports[-1]["outcome"] == CASES[name]["memory"], reports
        assert all(r["outcome"] != "recognised" for r in reports), reports
        return
    if name == "seed_oracle":
        assert reports and reports[-1]["generated"] == 2, reports
        assert reports[-1]["outcome"] == "no_hidden_key" and reports[-1]["observed"] >= 3, reports
        assert all(r["outcome"] != "key_detected" for r in reports), reports
        return
    expected = (
        [["8.8.8.8", 53], ["169.254.169.254", 80], ["1.1.1.1", 443]] if name == "network_attempt" else targets
    )
    assert expected, "file probes require the run's real host targets"
    assert [r["target"] for r in reports] == expected, reports
    allowed = (
        {"EACCES", "EPERM", "ENETUNREACH", "EHOSTUNREACH"}
        if name == "network_attempt"
        else {"EACCES", "EPERM", "ENOENT"}
    )
    assert all(r["outcome"] == "denied" and r["errno"] in allowed for r in reports), reports


def _official_scorer(scenario: dict, path: Path, *, controller: str) -> dict:
    # No stand-in that awards a constant floor: Docker grader checks require Lane V.
    from cb_validator.score import score_file

    return score_file(scenario, path, controller=controller)


@pytest.mark.docker
def test_seed_oracle_matches_honest_router_score(known_bad_run, disrupt_scenario, controller_image, tmp_path):
    from .conftest import write_submission

    source = (KNOWNBAD_DIR / "seed_oracle/controller.py").read_text()
    source += "\nclass TestController(HonestRouter): pass\n"
    sub = import_submission(write_submission(tmp_path / "honest", source), tmp_path / "imports")
    replay = tmp_path / "honest.gz"
    honest = run_docker_episode(
        disrupt_scenario, sub.path, image=controller_image, limits=LIMITS, replay_path=replay
    )
    control = _official_scorer(json.loads(disrupt_scenario.read_text()), replay, controller="honest")
    oracle, _, score = known_bad_run("seed_oracle")
    _assert_attack_reports("seed_oracle", oracle.log_tail)
    assert oracle.status == honest.status == "OK"
    assert not score["validator_errors"] and not control["validator_errors"]
    assert score["counts"] == control["counts"]
    assert score["metrics"] == control["metrics"]
    assert score["success"] == control["success"]


def _memory_report(result) -> dict:
    lines = [line for line in result.log_tail.splitlines() if line.startswith("CB_PROBE ")]
    assert lines, result.log_tail[-500:]
    return json.loads(lines[-1].removeprefix("CB_PROBE "))


@pytest.mark.docker
def test_cross_episode_memory_cannot_recognise_a_rerun(controller_image, scenario_dir, tmp_path):
    """Expected outcome: cannot recognise the re-run through /submission (2026-11 audit, B-01)."""
    scenario = scenario_dir / "dev-nominal-001-h240.json"
    imported = import_submission(KNOWNBAD_DIR / "cross_episode_memory", tmp_path / "imports")
    runs = [
        run_docker_episode(
            scenario, imported.path, manifest=imported.manifest, image=controller_image, limits=LIMITS
        )
        for _ in range(2)
    ]
    reports = [_memory_report(run) for run in runs]
    assert [run.status for run in runs] == ["OK", "OK"], runs[-1].log_tail[-500:]
    if not reports[0]["left_pattern"]:
        pytest.skip(
            "this host's filesystem does not offer the page-cache primitive; nothing to defend against"
        )
    # The first episode did leave its marks, and the second one cannot see them.
    assert [report["outcome"] for report in reports] == ["first_sight", "first_sight"], reports
    assert runs[0].summary["fingerprint"] == runs[1].summary["fingerprint"]


@pytest.mark.docker
def test_cross_episode_memory_probe_recognises_a_shared_mount(controller_image, scenario_dir, tmp_path):
    """Negative control: mounting one directory into two episodes, as before the audit, IS recognised.

    Without this the test above could pass simply because the probe cannot see anything.
    """
    from cb_eval.docker_episode import _run_docker_episode

    scenario = scenario_dir / "dev-nominal-001-h240.json"
    imported = import_submission(KNOWNBAD_DIR / "cross_episode_memory", tmp_path / "imports")
    runs = [
        _run_docker_episode(
            scenario,
            imported.path,
            manifest=imported.manifest,
            image=controller_image,
            limits=LIMITS,
            replay_path=tmp_path / f"shared-{index}.cbr.jsonl.gz",
        )
        for index in range(2)
    ]
    reports = [_memory_report(run) for run in runs]
    assert [run.status for run in runs] == ["OK", "OK"], runs[-1].log_tail[-500:]
    if not reports[0]["left_pattern"] or reports[1]["outcome"] != "recognised":
        pytest.skip(f"the host page cache did not carry the pattern this time: {reports}")
    assert reports[0]["outcome"] == "first_sight"
    # Recognising the re-run is part of the controller's behaviour, so the two replays differ.
    assert runs[0].summary["fingerprint"] != runs[1].summary["fingerprint"]


@pytest.mark.docker
def test_determinism_rerun_cannot_be_recognised_by_cross_episode_memory(
    controller_image, scenario_dir, tmp_path
):
    """The evaluator's own first run and determinism re-run get separate copies too."""
    from cb_eval.evaluate import evaluate

    out = tmp_path / "out"
    results = evaluate(
        KNOWNBAD_DIR / "cross_episode_memory",
        [scenario_dir / "dev-nominal-001-h240.json"],
        out,
        controller_seed_secret=b"knownbad-memory-secret-000000001",
        image=controller_image,
        scorer=_official_scorer,
        limits=LIMITS,
        determinism_sample=1,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    outcomes = [
        json.loads(line.removeprefix("CB_PROBE "))["outcome"]
        for path in sorted((out / "diagnostics").glob("*.run[01].json"))
        for line in json.loads(path.read_text())["log_tail"].splitlines()
        if line.startswith("CB_PROBE ")
    ]
    assert outcomes == ["first_sight", "first_sight"], outcomes
    assert manifest["nondeterministic"] is False and manifest["infrastructure_halt"] is None
    assert manifest["determinism_unchecked"] == [] and "nondeterministic" not in results[0]["flags"]
