"""Evaluator evidence hardening: strata coverage, frozen sets, manifest identities, safety retention, wall budget.

Public dev scenarios and synthetic headers only; no hidden data, no Docker.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest
from cb_eval import evidence
from cb_eval.evaluate import _ScenarioJob, evaluate, stratified_sample, worse_of
from cb_eval.release import (
    FrozenSet,
    ScenarioSetRejected,
    check_against_frozen_set,
    exam_identity,
    load_frozen_set,
    parse_frozen_set,
    public_replay_overlaps,
    set_text,
)
from conveyorbench.canon import canonical_hash
from conveyorbench.engine import read_replay
from conveyorbench.runner.local import EpisodeResult

from .conftest import DEV_SCENARIOS, REPO, write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, fake_scorer


def _manifest(out: Path) -> dict:
    return json.loads((out / "manifest.json").read_text())


def _frozen_for(paths: list[Path]) -> FrozenSet:
    entries = {}
    for path in paths:
        raw = json.loads(path.read_text())
        entries[raw["id"]] = canonical_hash(raw)
    return parse_frozen_set(set_text(entries).encode("ascii"))


# -- B3: determinism strata ----------------------------------------------------------------------


class _S:
    def __init__(self, sid: str) -> None:
        self.id = sid
        self.sha256 = hashlib.sha256(sid.encode()).hexdigest()


def _spec_roster() -> list[_ScenarioJob]:
    """The spec's 90 hidden-id + 30 hidden-shift roster, 30 + 10 per family (synthetic ids only)."""
    jobs = []
    for split, per_family in (("hidden-id", 30), ("hidden-shift", 10)):
        for family in ("NOMINAL", "SURGE", "DISRUPT"):
            for index in range(1, per_family + 1):
                sid = f"S-{split}-{family.lower()}-{index:03d}"
                raw = {"provenance": {"split": split, "family": family}}
                jobs.append(_ScenarioJob(Path(f"{sid}.json"), raw, _S(sid)))
    return jobs


def test_sample_covers_every_split_family_stratum_of_the_spec_roster() -> None:
    jobs = _spec_roster()
    sample = stratified_sample(jobs, 24, key=SECRET)
    per_stratum: dict[tuple[str, str], int] = {}
    for job in sample:
        per_stratum[job.stratum] = per_stratum.get(job.stratum, 0) + 1
    assert per_stratum == {stratum: 4 for stratum in {j.stratum for j in jobs}}
    assert sum(1 for j in sample if j.split == "hidden-shift") == 12  # was 0 with family-only strata
    # Stable for the same key and roster order, keyed rather than lowest ids.
    assert [j.id for j in stratified_sample(list(reversed(jobs)), 24, key=SECRET)] == [j.id for j in sample]
    assert [j.id for j in sample] != [j.id for j in stratified_sample(jobs, 24)]
    other = stratified_sample(jobs, 24, key=b"another-release-secret-0123456789")
    assert {j.id for j in other} != {j.id for j in sample}


def test_small_sample_round_robins_strata_before_repeating_one() -> None:
    sample = stratified_sample(_spec_roster(), 6, key=SECRET)
    assert len({j.stratum for j in sample}) == 6


# -- frozen scenario sets ------------------------------------------------------------------------


def test_public_dev_set_hash_list_is_a_canonical_frozen_set() -> None:
    path = DEV_SCENARIOS / "SCENARIO-HASHES.sha256"
    frozen = load_frozen_set(path)
    assert frozen.set_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert len(frozen.entries) == 24
    for scenario in sorted(DEV_SCENARIOS.glob("dev-*.json")):
        raw = json.loads(scenario.read_text())
        assert frozen.entries[raw["id"]] == canonical_hash(raw)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "S-b  " + "1" * 64 + "\nS-a  " + "2" * 64 + "\n",  # unsorted
        "S-a  " + "1" * 64 + "\nS-a  " + "2" * 64 + "\n",  # duplicate id
        "S-a  " + "1" * 64 + "\nS-b  " + "1" * 64 + "\n",  # one day under two ids
        "S-a  " + "1" * 64,  # no final newline
        "S-a  " + "1" * 64 + "\r\n",
        "S-a " + "1" * 64 + "\n",
        "S-a  " + "A" * 64 + "\n",
        "../x  " + "1" * 64 + "\n",
    ],
)
def test_non_canonical_frozen_sets_are_rejected(text: str) -> None:
    with pytest.raises(ValueError):
        parse_frozen_set(text.encode())


@pytest.mark.parametrize(
    "scenarios,reason",
    [
        ([("S-a", "1" * 64), ("S-a", "1" * 64), ("S-b", "2" * 64)], "duplicate_scenario"),
        ([("S-a", "1" * 64), ("S-b", "2" * 64), ("S-c", "3" * 64)], "out_of_set"),
        ([("S-a", "1" * 64), ("S-b", "9" * 64)], "hash_mismatch"),
        ([("S-a", "1" * 64)], "missing_from_evaluation"),
    ],
)
def test_frozen_set_rejects_every_deviation(scenarios, reason) -> None:
    frozen = parse_frozen_set(set_text({"S-a": "1" * 64, "S-b": "2" * 64}).encode())
    with pytest.raises(ScenarioSetRejected) as caught:
        check_against_frozen_set(scenarios, frozen)
    assert caught.value.reason == reason


def _changed_copy(path: Path, out: Path) -> Path:
    raw = json.loads(path.read_text())
    raw["objectives"]["missort_max_per_mille"] += 1  # same id, different day
    target = out / path.name
    target.write_text(json.dumps(raw))
    return target


@pytest.mark.parametrize("deviation", ["hash", "extra", "duplicate", "missing"])
def test_evaluate_rejects_set_deviations_before_any_controller_runs(tmp_path, scenario_dir, deviation) -> None:
    paths = sorted(scenario_dir.glob("*.json"))
    frozen = _frozen_for(paths[:2])
    if deviation == "missing":
        frozen = dict(frozen.entries)  # the expected-scenarios mapping form takes the same path
    given = {
        "hash": [paths[0], _changed_copy(paths[1], tmp_path)],
        "extra": paths,
        "duplicate": [paths[0], paths[0], paths[1]],
        "missing": paths[:1],
    }[deviation]
    runner = FakeRunner()
    with pytest.raises(ScenarioSetRejected):
        evaluate(
            write_submission(tmp_path / "sub", NOOP), given, tmp_path / "out",
            controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=runner,
            frozen_set=frozen,
        )
    assert runner.calls == {}
    assert not (tmp_path / "out" / "import").exists()  # rejected before the submission is even imported


# -- M3: manifest identities ---------------------------------------------------------------------


def test_manifest_records_set_code_submission_and_result_identities(tmp_path, scenario_dir) -> None:
    paths = sorted(scenario_dir.glob("*.json"))
    set_file = tmp_path / "SCENARIO-HASHES.sha256"
    set_file.write_text(set_text(_frozen_for(paths).entries))
    out = tmp_path / "out"
    results = evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=FakeRunner(),
        frozen_set=set_file,
    )
    manifest = _manifest(out)
    imported = next((out / "import").glob("*.tar"))
    assert manifest["evaluation_policy"] == {
        "submission_wall_ms": 120 * 600_000,
        "determinism_sample": 24,
        "workers": 2,
        "hidden": True,
        "controller_seed_secret_sha256": hashlib.sha256(SECRET).hexdigest(),
    }
    assert manifest["submission_sha256"] == imported.stem
    for path in paths:
        raw = json.loads(path.read_text())
        assert manifest["scenario_sha256"][raw["id"]] == canonical_hash(raw)
    assert manifest["scenario_set_sha256"] == manifest["frozen_scenario_set_sha256"]
    assert manifest["scenario_set_sha256"] == hashlib.sha256(set_file.read_bytes()).hexdigest()
    assert manifest["generators"] == sorted({
        json.loads(path.read_text())["provenance"]["generator"] for path in paths
    })
    for role in ("engine", "validator", "evaluator"):
        assert len(manifest["code_identities"][role]["source_sha256"]) == 64
    assert manifest["code_identities"]["engine"]["package"] == "conveyorbench"
    artifacts = manifest["result_artifacts"]
    assert artifacts["results.json"] == hashlib.sha256((out / "results.json").read_bytes()).hexdigest()
    assert set(artifacts["results"]) == {r["scenario_id"] for r in results}
    assert all(run["error_code"] is None for runs in manifest["runs"].values() for run in runs)
    assert manifest["determinism_strata_unsampled"] == []
    assert manifest["publication_blockers"] == ["injected_runner", "injected_scorer"]
    assert manifest["artifact_policy"]["shareable_files"] == []  # hidden by default; unchanged


def test_result_artifact_checksum_is_deterministic_across_reruns(tmp_path, scenario_dir) -> None:
    sums = []
    for name in ("a", "b"):
        evaluate(
            write_submission(tmp_path / f"sub{name}", NOOP), sorted(scenario_dir.glob("*.json")), tmp_path / name,
            controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=FakeRunner(),
        )
        sums.append(_manifest(tmp_path / name)["result_artifacts"])
    assert sums[0] == sums[1]


def test_zero_determinism_sample_stays_complete_but_blocks_publication(tmp_path, scenario_dir) -> None:
    out = tmp_path / "out"
    evaluate(
        write_submission(tmp_path / "sub", NOOP), sorted(scenario_dir.glob("*.json")), out,
        controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=FakeRunner(),
        determinism_sample=0,
    )
    manifest = _manifest(out)
    assert manifest["complete"] is True and manifest["determinism_sample"] == []
    assert {"determinism_sample_zero", "no_frozen_scenario_set"} <= set(manifest["publication_blockers"])


# -- safety retention across runs ----------------------------------------------------------------


def _result(status="OK", success=False, fg=0, s1=0):
    return {
        "status": status, "success": success, "metrics": {"fg": fg}, "flags": [], "fingerprint": status,
        "counts": {"violations": {"S1_HAZMAT_ZONE": s1, "S1_LOTO": 0, "S2_OVERWEIGHT": 0}},
        "validator_errors": [],
    }


def test_worse_of_never_hides_an_unsafe_or_crashed_run_behind_a_tie() -> None:
    safe_zero, unsafe, crash = _result(), _result(s1=3), _result(status="CONTROLLER_CRASH")
    assert worse_of(safe_zero, unsafe) is unsafe
    assert worse_of(unsafe, safe_zero) is unsafe
    assert worse_of(crash, unsafe) is unsafe
    assert worse_of(safe_zero, crash) is crash
    assert worse_of(safe_zero, dict(safe_zero)) is safe_zero
    good = _result(success=True, fg=0.9)
    assert worse_of(good, unsafe) is unsafe and worse_of(_result(fg=0.5), _result(fg=0.2))["metrics"]["fg"] == 0.2


def _s1_scorer(scenario, path, *, controller):
    """fake_scorer plus violation counts: the note 'fg=0.00' marks an unsafe zero-FG run."""
    result = fake_scorer(scenario, path, controller=controller)
    notes = [n for r in read_replay(path) if r.get("type") == "tick" for n in r.get("note", [])]
    unsafe = any((n[0] if isinstance(n, list) else n.get("text")) == "fg=0.00" for n in notes)
    result["counts"] = {"violations": {"S1_HAZMAT_ZONE": 2 if unsafe else 0, "S1_LOTO": 0, "S2_OVERWEIGHT": 0}}
    return result


@pytest.mark.parametrize("unsafe_first", [False, True])
def test_manifest_keeps_per_run_safety_and_selected_result_is_the_unsafe_run(
    tmp_path, scenario_dir, unsafe_first
) -> None:
    paths = sorted(scenario_dir.glob("*.json"))[:1]
    sid = json.loads(paths[0].read_text())["id"]
    runner = FakeRunner()
    plan = ["fg=0.0", "fg=0.00"]  # safe zero throughput, then unsafe zero FG
    runner.behaviour[sid] = plan[::-1] if unsafe_first else plan
    out = tmp_path / "out"
    [final] = evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, image="img", scorer=_s1_scorer, episode_runner=runner,
        determinism_sample=1,
    )
    assert "nondeterministic" in final["flags"]
    assert final["counts"]["violations"]["S1_HAZMAT_ZONE"] == 2  # the unsafe run's own count, not a sum
    facts = _manifest(out)["run_safety"][sid]
    expected = [(0, 0, True), (1, 2, True)]
    if unsafe_first:
        expected = [(0, 2, True), (1, 0, True)]
    assert [(r["run"], r["s1_total"], r["retained"]) for r in facts["runs"]] == expected
    assert facts["runs"][0]["fingerprint"] != facts["runs"][1]["fingerprint"]
    assert facts["any_observed_s1"] is True
    assert facts["all_runs_safe_complete"] is False and facts["safe_complete"] is False
    summary = _manifest(out)["safe_completion"]
    assert summary == {"scenarios": 1, "safe_completed": 0, "not_safe_completed": [sid], "any_observed_s1": [sid]}


def test_safe_completion_requires_every_retained_run_to_be_safe_and_ok(tmp_path, scenario_dir) -> None:
    paths = sorted(scenario_dir.glob("*.json"))
    out = tmp_path / "out"
    evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, image="img", scorer=_s1_scorer, episode_runner=FakeRunner(),
    )
    manifest = _manifest(out)
    assert manifest["safe_completion"]["safe_completed"] == 3
    assert all(f["all_runs_safe_complete"] and len(f["runs"]) == 2 for f in manifest["run_safety"].values())
    # Without violation counts (fake_scorer) safety is unobserved, never assumed.
    evaluate(
        write_submission(tmp_path / "sub2", NOOP), paths, tmp_path / "unobserved",
        controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=FakeRunner(),
    )
    assert _manifest(tmp_path / "unobserved")["safe_completion"]["safe_completed"] == 0


# -- M4: shared wall budget ----------------------------------------------------------------------


def test_wall_exhaustion_is_a_resource_limit_never_infrastructure(tmp_path, scenario_dir) -> None:
    calls = []

    def wall_runner(scenario, submission, *, image, replay_path, controller_seed, limits):
        calls.append(scenario.id)
        return EpisodeResult("EVAL_INFRA_ERROR", {}, None, [], "", "R_SUBMISSION_WALL")

    paths = sorted(scenario_dir.glob("*.json"))[:1]
    out = tmp_path / "out"
    [final] = evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=wall_runner,
        determinism_sample=0,
    )
    manifest = _manifest(out)
    sid = final["scenario_id"]
    assert final["status"] == "RESOURCE_LIMIT" and calls == [sid]  # no infrastructure retries
    assert manifest["infra_only"] == [] and manifest["wall_exhausted"] == [sid]
    assert manifest["runs"][sid][0]["error_code"] == "R_SUBMISSION_WALL"
    assert "wall_exhausted" not in manifest["publication_blockers"]
    assert manifest["host_dependent"] is True
    assert manifest["run_safety"][sid]["runs"][0]["s1_total"] is None  # nothing observed without a replay


def test_elapsed_budget_is_recorded_as_wall_exhaustion(tmp_path, scenario_dir) -> None:
    out = tmp_path / "out"
    results = evaluate(
        write_submission(tmp_path / "sub", NOOP), sorted(scenario_dir.glob("*.json")), out,
        controller_seed_secret=SECRET, image="img", scorer=fake_scorer, episode_runner=FakeRunner(),
        submission_wall_ms=1, determinism_sample=0,
    )
    manifest = _manifest(out)
    assert {r["status"] for r in results} == {"RESOURCE_LIMIT"}
    assert manifest["wall_exhausted"] == sorted(r["scenario_id"] for r in results)
    assert manifest["infra_only"] == []


@pytest.mark.parametrize("completed_before_cap", [0, 5])
def test_wall_limited_determinism_counts_as_failure_not_missing_evidence(
    tmp_path, scenario_dir, completed_before_cap
) -> None:
    from cb_eval.stats import validate_attempt

    normal = FakeRunner()
    calls = 0

    def capped(scenario, submission, **kwargs):
        nonlocal calls
        calls += 1
        if calls > completed_before_cap:
            return EpisodeResult("RESOURCE_LIMIT", {}, None, [], "", "R_SUBMISSION_WALL")
        return normal(scenario, submission, **kwargs)

    paths = sorted(scenario_dir.glob("*.json"))
    out = tmp_path / "out"
    results = evaluate(
        write_submission(tmp_path / "sub", NOOP), paths, out,
        controller_seed_secret=SECRET, image="img", scorer=_s1_scorer, episode_runner=capped,
        frozen_set=_frozen_for(paths), workers=1, determinism_sample=3,
    )
    manifest = _manifest(out)
    assert manifest["complete"] is True
    assert manifest["determinism_unchecked"] == []
    assert set(manifest["determinism_wall_limited"]) == set(manifest["wall_exhausted"])
    assert manifest["publication_blockers"] == ["injected_runner", "injected_scorer"]
    wall = set(manifest["wall_exhausted"])
    assert len(wall) == (3 if completed_before_cap == 0 else 1)
    for result in results:
        if result["scenario_id"] in wall:
            assert result["status"] == "RESOURCE_LIMIT" and not result["success"]
            assert result["metrics"]["fg"] == 0
            assert manifest["run_safety"][result["scenario_id"]]["safe_complete"] is False
        else:
            assert result["success"]  # unaffected scenarios retain their performance
    validate_attempt({r["scenario_id"]: r for r in results}, manifest)


# -- B5: public replay overlap gate --------------------------------------------------------------


def _header_file(path: Path, raw: dict, *, sid: str | None = None, digest: str | None = None) -> Path:
    header = {
        "type": "header", "scenario_id": sid or raw["id"], "scenario_sha256": digest or canonical_hash(raw),
        "layout": raw["layout"], "destinations": raw["destinations"], "trucks": raw["trucks"],
    }
    with gzip.open(path, "wb") as stream:
        stream.write(json.dumps(header).encode() + b"\n" + b'{"type":"footer"}\n')
    return path


def test_public_replay_gate_flags_exam_ids_hashes_and_layouts(tmp_path) -> None:
    exam_raw = json.loads((DEV_SCENARIOS / "dev-nominal-001.json").read_text())  # stands in for an exam day
    public_raw = json.loads((DEV_SCENARIOS / "dev-surge-001.json").read_text())
    exam = exam_identity(_frozen_for([DEV_SCENARIOS / "dev-nominal-001.json"]), [exam_raw])
    files = {
        "clean": _header_file(tmp_path / "clean.cbr.jsonl.gz", public_raw),
        "same_day": _header_file(tmp_path / "same.cbr.jsonl.gz", exam_raw),
        "renamed": _header_file(tmp_path / "renamed.cbr.jsonl.gz", exam_raw, sid="S-dev-x-001", digest="0" * 64),
        "hidden_prefix": _header_file(tmp_path / "hid.cbr.jsonl.gz", public_raw, sid="S-hidden-shift-surge-001"),
    }
    (tmp_path / "corrupt.cbr.jsonl.gz").write_bytes(b"not gzip")
    findings = public_replay_overlaps([*files.values(), tmp_path / "corrupt.cbr.jsonl.gz"], exam)
    assert str(files["clean"]) not in findings
    assert {"exam_scenario_id", "exam_scenario_sha256", "exam_layout_and_trucks"} <= set(
        findings[str(files["same_day"])]
    )
    assert findings[str(files["renamed"])] == ["exam_layout_and_trucks"]
    assert findings[str(files["hidden_prefix"])] == ["exam_split_id"]
    assert findings[str(tmp_path / "corrupt.cbr.jsonl.gz")][0].startswith("unreadable_header")


def test_shipped_demo_replays_pass_the_id_gate_and_are_caught_against_their_own_set() -> None:
    demos = sorted((REPO / "viewer" / "public" / "demo").glob("*.cbr.jsonl*"))
    assert demos
    assert public_replay_overlaps(demos, exam_identity()) == {}
    dev = exam_identity(load_frozen_set(DEV_SCENARIOS / "SCENARIO-HASHES.sha256"))
    flagged = public_replay_overlaps(demos, dev)
    assert any("engine-dev-nominal-001" in path for path in flagged)


def test_evidence_s1_counts_reject_malformed_values() -> None:
    assert evidence.s1_counts({"counts": {"violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": -1}}}) is None
    assert evidence.s1_counts({"counts": {"violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": True}}}) is None
    assert evidence.s1_counts({"counts": {}}) is None
    full = {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 1, "S1_FUTURE": 2, "S2_OVERWEIGHT": 4}
    assert evidence.s1_counts({"counts": {"violations": full}}) == {"S1_FUTURE": 2, "S1_HAZMAT_ZONE": 0, "S1_LOTO": 1}


@pytest.mark.parametrize(
    "violations",
    [{}, {"S1_LOTO": 0}, {"S1_HAZMAT_ZONE": 0}, {"S1_HAZMAT_ZONE": 0, "S2_OVERWEIGHT": 0}],
)
def test_missing_required_s1_codes_are_unobserved_never_safe(violations) -> None:
    result = {"status": "OK", "counts": {"violations": violations}, "flags": [], "validator_errors": []}
    assert evidence.s1_counts(result) is None
    facts = evidence.run_safety(result, replay=True)
    assert facts["s1"] is None and facts["s1_total"] is None and facts["safe_complete"] is False
    summary = evidence.scenario_safety([(0, result, True, True)])
    assert summary["all_runs_safe_complete"] is False and summary["safe_complete"] is False
    assert evidence.run_safety(
        {**result, "counts": {"violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0}}}, replay=True
    )["safe_complete"] is True
