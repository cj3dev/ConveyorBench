"""The report consumes operator records, not a hand-selected collection of scores."""

import copy
import hashlib
import json
from pathlib import Path

import pytest
from cb_eval.cli import main
from cb_eval.comparison import compare_study
from cb_harness.records import (
    BUDGET_STAMP_SLACK_MS,
    AttemptLedger,
    RecordError,
    build_run_manifest,
    canonical_json,
    finalize_run_manifest,
    seal_document,
    validate_run_manifest,
)

from .conftest import COMPLETENESS_LISTS, evaluator_summary

FIXTURE = json.loads((Path(__file__).parent / "fixtures/study-evidence.json").read_text())


def study(
    tmp_path,
    outcome="SUBMITTED",
    mutate_eval=None,
    *,
    wall_exhausted=False,
    mutate_results=None,
    mutate_receipt=None,
    finalizer=finalize_run_manifest,
):
    """One registered attempt with evaluator-shaped evidence.

    ``mutate_results`` changes what the evaluator scored (the manifest still describes those rows).
    ``mutate_eval`` then changes the evaluator manifest alone.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    plan = copy.deepcopy(FIXTURE["plan"])
    plan_path = tmp_path / "plan.json"
    plan_path.write_bytes(canonical_json(plan))
    ledger_path = tmp_path / "ledger.jsonl"
    ledger = AttemptLedger(plan, ledger_path)
    registration = ledger.register("attempt-a-1", registered_utc_ms=2)
    folder = tmp_path / "attempt-a-1"
    folder.mkdir()
    receipt = copy.deepcopy(FIXTURE["receipts"][outcome])
    if mutate_receipt:
        mutate_receipt(receipt)
    receipt_path = folder / "build-receipt.json"
    receipt_path.write_bytes(canonical_json(receipt))
    manifest = build_run_manifest(plan, receipt_path, registration=registration)
    if outcome == "SUBMITTED":
        evaluation = {
            "complete": True,
            "submission_sha256": manifest["submission_sha256"],
            "scenario_set_sha256": plan["benchmark"]["scenario_set_sha256"],
            "frozen_scenario_set_sha256": plan["benchmark"]["scenario_set_sha256"],
            **{key: [] for key in COMPLETENESS_LISTS},
            "code_identities": {
                k: {"source_sha256": v} for k, v in plan["benchmark"]["evaluation_sources"].items()
            },
            "image_digest": plan["benchmark"]["evaluation_image_digest"],
            "limits": plan["benchmark"]["evaluation_limits"],
            "evaluation_policy": plan["benchmark"]["evaluation_policy"],
            "scenarios": [s["id"] for s in plan["scenarios"]],
            "run_safety": {
                s["id"]: {"all_runs_safe_complete": True, "any_observed_s1": True, "safe_complete": False}
                for s in plan["scenarios"]
            },
        }
        results = [
            {
                "scenario_id": s["id"],
                "scenario_sha256": s["sha256"],
                "status": "OK",
                "success": True,
                "metrics": {"fg": 1.0},
                "flags": [],
                "counts": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0},
            }
            for s in plan["scenarios"]
        ]
        if wall_exhausted:
            ids = [s["id"] for s in plan["scenarios"]]
            evaluation.update(
                wall_exhausted=ids,
                determinism_wall_limited=ids,
                host_dependent=True,
                runs={sid: [{"status": "RESOURCE_LIMIT", "error_code": "R_SUBMISSION_WALL"}] for sid in ids},
            )
            for result in results:
                result.update(status="RESOURCE_LIMIT", success=False, metrics={"fg": 0})
                evaluation["run_safety"][result["scenario_id"]]["all_runs_safe_complete"] = False
        if mutate_results:
            mutate_results(results)
        ev = folder / "eval"
        ev.mkdir()
        (ev / "results.json").write_text(json.dumps(results))
        evaluation.update(evaluator_summary((ev / "results.json").read_bytes()))
        if mutate_eval:
            mutate_eval(evaluation)
        (ev / "manifest.json").write_text(json.dumps(evaluation))
        manifest = finalizer(
            manifest,
            plan=plan,
            evaluation_manifest_path=ev / "manifest.json",
            results_path=ev / "results.json",
            eval_start_utc_ms=6,
            eval_end_utc_ms=7,
        )
    (folder / "attempt.json").write_bytes(canonical_json(manifest))
    ledger.record(manifest)
    return plan_path, ledger_path, folder


def test_verified_cli_uses_all_runs_safety_not_only_selected_success(tmp_path, capsys):
    plan, ledger, folder = study(tmp_path)
    out = tmp_path / "report.json"
    assert (
        main(
            [
                "compare",
                "--plan",
                str(plan),
                "--ledger",
                str(ledger),
                "--attempt",
                str(folder),
                "--replicates",
                "20",
                "--json",
                str(out),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report == json.loads(out.read_text())
    assert report["profiles"]["hidden-id"]["success"]["system-a"]["mean"] == 1
    assert report["profiles"]["hidden-id"]["safe_completion"]["system-a"]["mean"] == 0
    assert report["all_planned_attempts_accounted"]
    assert not report["inferential_comparison_ready"]


@pytest.mark.parametrize("outcome", ["NO_SUBMISSION", "AGENT_ERROR", "BUDGET_EXHAUSTED"])
def test_failed_attempt_without_eval_is_in_denominator(tmp_path, outcome):
    plan, ledger, folder = study(tmp_path, outcome)
    report = compare_study(plan, ledger, [folder], replicates=20)
    assert report["profiles"]["hidden-id"]["success"]["system-a"]["mean"] == 0
    assert report["counts"]["system-a"]["k_completed"] == 1


def test_exhausted_evaluation_stays_in_denominator_without_retry(tmp_path):
    plan_path, ledger_path, folder = study(tmp_path, wall_exhausted=True)
    report = compare_study(plan_path, ledger_path, [folder], replicates=20)
    assert report["counts"]["system-a"]["k_completed"] == 1
    assert report["counts"]["system-a"]["k_missing"] == 0
    assert report["profiles"]["hidden-id"]["success"]["system-a"]["mean"] == 0
    assert report["profiles"]["hidden-id"]["safe_completion"]["system-a"]["mean"] == 0
    assert report["evaluation_conditions"][0]["host_dependent"] is True
    assert report["evaluation_conditions"][0]["determinism_wall_limited"]
    ledger = AttemptLedger(json.loads(plan_path.read_text()), ledger_path)
    with pytest.raises(ValueError, match="INFRA_ERROR"):
        ledger.register("retry-a-1", retry_of="attempt-a-1", registered_utc_ms=8)


@pytest.mark.parametrize("artifact", ["build-receipt.json", "eval/manifest.json", "eval/results.json"])
def test_changed_artifact_bytes_are_rejected(tmp_path, artifact):
    plan, ledger, folder = study(tmp_path)
    target = folder / artifact
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="checksum"):
        compare_study(plan, ledger, [folder], replicates=20)


def test_cannot_drop_failed_attempt_or_repeat_one(tmp_path):
    plan, ledger, folder = study(tmp_path, "NO_SUBMISSION")
    with pytest.raises(ValueError):
        compare_study(plan, ledger, [], replicates=20)
    with pytest.raises(ValueError, match="duplicate attempt directory"):
        compare_study(plan, ledger, [folder, folder], replicates=20)


def test_resigning_an_attempt_cannot_replace_trusted_terminal_record(tmp_path):
    plan, ledger, folder = study(tmp_path)
    record = json.loads((folder / "attempt.json").read_text())
    record["outcome"]["reason"] = "Changed after terminal registration"
    (folder / "attempt.json").write_bytes(canonical_json(seal_document(record)))
    with pytest.raises(ValueError, match="changed|differ"):
        compare_study(plan, ledger, [folder], replicates=20)


def test_missing_all_runs_safety_evidence_cannot_be_published(tmp_path):
    plan, ledger, folder = study(tmp_path, mutate_eval=lambda ev: ev.pop("run_safety"))
    with pytest.raises(ValueError, match="retained-run safety"):
        compare_study(plan, ledger, [folder], replicates=20)


def test_plan_formatting_does_not_change_study_identity(tmp_path):
    plan, ledger, folder = study(tmp_path, "NO_SUBMISSION")
    before = compare_study(plan, ledger, [folder], replicates=20)
    plan.write_text(json.dumps(json.loads(plan.read_text()), indent=4) + "\n")
    after = compare_study(plan, ledger, [folder], replicates=20)
    assert before == after
    assert before["plan_sha256"] != hashlib.sha256(plan.read_bytes()).hexdigest()


def test_missing_ledger_does_not_create_one(tmp_path, capsys):
    plan, _, folder = study(tmp_path)
    missing = tmp_path / "missing.jsonl"
    assert main(["compare", "--plan", str(plan), "--ledger", str(missing), "--attempt", str(folder)]) == 2
    assert "preregistered attempt ledger" in capsys.readouterr().err
    assert not missing.exists()


# -- 2026-11 audit: REC-1..4 ---------------------------------------------------------------------------


def finalizer_before_the_audit(
    manifest, *, evaluation_manifest_path, results_path, plan, eval_start_utc_ms, eval_end_utc_ms
):
    """What finalization did at 19302f2: hash two files it never related to each other, trust `complete`."""
    result = copy.deepcopy(manifest)
    result["evaluation"] = {
        "manifest_sha256": hashlib.sha256(Path(evaluation_manifest_path).read_bytes()).hexdigest(),
        "results_sha256": hashlib.sha256(Path(results_path).read_bytes()).hexdigest(),
        "complete": True,
    }
    result["timing"] |= {"eval_start_utc_ms": eval_start_utc_ms, "eval_end_utc_ms": eval_end_utc_ms}
    return seal_document(result)


def other_run_results(results):
    """A results file with the right days and hashes, produced by some other, failing evaluation."""
    for row in results:
        row.update(success=False, metrics={"fg": 0.0})


def passing_rows(evaluation):
    """Make the manifest describe a passing run although the scored rows fail (or the reverse)."""
    evaluation["successes"] = 1 - evaluation["successes"]


def test_rec1_finalization_refuses_results_the_manifest_does_not_describe(tmp_path):
    """An attempt whose evaluation failed every day, finalized with another run's passing results.json."""

    def swap(evaluation):  # the manifest of the failing run beside the passing run's rows
        evaluation["result_artifacts"]["results.json"] = "0" * 64

    with pytest.raises(RecordError, match="results checksum differs"):
        study(tmp_path / "hash", mutate_eval=swap)
    with pytest.raises(RecordError, match="success count differs"):
        study(tmp_path / "count", mutate_eval=passing_rows)
    for key in ("result_artifacts", "successes"):
        with pytest.raises(RecordError, match="results checksum differs|success count differs"):
            study(tmp_path / key, mutate_eval=lambda evaluation, key=key: evaluation.pop(key))


def test_rec1_comparison_refuses_mispaired_files_sealed_by_an_older_finalizer(tmp_path):
    for name, change, message in (
        (
            "hash",
            lambda evaluation: evaluation["result_artifacts"].update({"results.json": "0" * 64}),
            "results checksum differs",
        ),
        ("count", passing_rows, "success count differs"),
        ("absent", lambda evaluation: evaluation.pop("result_artifacts"), "results checksum differs"),
    ):
        plan, ledger, folder = study(
            tmp_path / name, mutate_eval=change, finalizer=finalizer_before_the_audit
        )
        with pytest.raises(ValueError, match=message):
            compare_study(plan, ledger, [folder], replicates=20)
    # Control: the same older finalizer on honest evidence is still accepted, so the refusals above are the binding.
    plan, ledger, folder = study(tmp_path / "honest", finalizer=finalizer_before_the_audit)
    assert compare_study(plan, ledger, [folder], replicates=20)["counts"]["system-a"]["k_completed"] == 1


def test_comparison_hashes_and_parses_each_aggregate_evidence_file_once(tmp_path, monkeypatch):
    plan, ledger, folder = study(tmp_path)
    targets = {folder / "eval" / name for name in ("manifest.json", "results.json")}
    opens = {path: 0 for path in targets}
    original = Path.open

    def counted(path, *args, **kwargs):
        if path in opens:
            opens[path] += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted)
    compare_study(plan, ledger, [folder], replicates=20)
    assert opens == {path: 1 for path in targets}


def test_rec1_a_failing_run_stays_failing(tmp_path):
    plan, ledger, folder = study(tmp_path, mutate_results=other_run_results)
    report = compare_study(plan, ledger, [folder], replicates=20)
    assert report["profiles"]["hidden-id"]["success"]["system-a"]["mean"] == 0


@pytest.mark.parametrize("key", [*COMPLETENESS_LISTS, "frozen_scenario_set_sha256"])
def test_rec3_absent_completeness_key_is_incomplete_at_finalization_and_refused_at_comparison(tmp_path, key):
    drop = lambda evaluation: evaluation.pop(key)
    if key in ("wall_exhausted", "determinism_wall_limited"):
        # Not completeness keys of the record: the comparison consumer requires them when it reads the evidence.
        plan, ledger, folder = study(tmp_path / "new", mutate_eval=drop)
        with pytest.raises(ValueError, match="lacks required list"):
            compare_study(plan, ledger, [folder], replicates=20)
        return
    plan, ledger, folder = study(tmp_path / "new", mutate_eval=drop)
    record = json.loads((folder / "attempt.json").read_text())
    assert record["evaluation"]["complete"] is False  # retained as incomplete, never promoted
    with pytest.raises(ValueError, match="complete evaluation"):
        compare_study(plan, ledger, [folder], replicates=20)
    plan, ledger, folder = study(tmp_path / "old", mutate_eval=drop, finalizer=finalizer_before_the_audit)
    with pytest.raises(
        ValueError, match="lacks required list|incomplete, blocked or not on the frozen roster"
    ):
        compare_study(plan, ledger, [folder], replicates=20)


@pytest.mark.parametrize(
    "key,value",
    [
        ("publication_blockers", ["determinism_sample_zero"]),
        ("publication_blockers", None),
        ("publication_blockers", {}),
        ("frozen_scenario_set_sha256", None),
        ("frozen_scenario_set_sha256", "f" * 64),
        ("complete", False),
    ],
)
def test_rec3_blocked_or_unfrozen_evaluation_is_refused_at_comparison(tmp_path, key, value):
    change = lambda evaluation: evaluation.update({key: value})
    plan, ledger, folder = study(tmp_path / "new", mutate_eval=change)
    assert json.loads((folder / "attempt.json").read_text())["evaluation"]["complete"] is False
    plan, ledger, folder = study(tmp_path / "old", mutate_eval=change, finalizer=finalizer_before_the_audit)
    with pytest.raises(
        ValueError,
        match="lacks required list|incomplete, blocked or not on the frozen roster|incomplete evaluations",
    ):
        compare_study(plan, ledger, [folder], replicates=20)


def test_rec2_attempt_beyond_the_registered_budget_is_not_publishable(tmp_path):
    """The claim is "given 60 minutes". A runner that failed to stop the agent leaves a record, not a result."""
    budget_ms = (FIXTURE["plan"]["budgets"]["wall_clock_s"] + FIXTURE["plan"]["budgets"]["grace_s"]) * 1000

    def ran_for(duration_ms):
        def change(receipt):
            receipt["timing"] = {
                "agent_start_utc_ms": 3,
                "agent_end_utc_ms": 3 + duration_ms,
                "export_done_utc_ms": 4 + duration_ms,
            }

        return change

    def attempt(name, duration_ms):
        plan, ledger, folder = study(tmp_path / name, "NO_SUBMISSION", mutate_receipt=ran_for(duration_ms))
        return plan, ledger, folder, json.loads((folder / "attempt.json").read_text())

    plan, ledger, folder, record = attempt("ten-hours", 10 * 3600 * 1000)
    assert record["receipt_binding"] == {"complete": False, "issues": ["budget:exceeded"]}
    with pytest.raises(ValueError, match="receipt binding"):
        compare_study(plan, ledger, [folder], replicates=20)
    # The limit is wall_clock_s + grace_s plus the named stop-and-stamp allowance, exactly.
    plan, ledger, folder, record = attempt("at-limit", budget_ms + BUDGET_STAMP_SLACK_MS)
    assert record["receipt_binding"] == {"complete": True, "issues": []}
    assert compare_study(plan, ledger, [folder], replicates=20)["counts"]["system-a"]["k_completed"] == 1
    plan, ledger, folder, record = attempt("one-over", budget_ms + BUDGET_STAMP_SLACK_MS + 1)
    assert record["receipt_binding"]["issues"] == ["budget:exceeded"]
    # A record that hides the issue is still refused: publication re-derives it from the timestamps.
    record["receipt_binding"] = {"complete": True, "issues": []}
    hidden = seal_document(record)
    validate_run_manifest(hidden, json.loads(plan.read_text()))
    with pytest.raises(RecordError, match="budget:exceeded"):
        validate_run_manifest(hidden, json.loads(plan.read_text()), publication=True)


def test_rec4_report_names_the_ledger_head_and_a_pinned_head_refuses_a_shortened_ledger(tmp_path):
    plan, ledger, folder = study(tmp_path)
    lines = ledger.read_bytes().splitlines(keepends=True)
    head = json.loads(lines[-1])["seal"]["value"]
    report = compare_study(plan, ledger, [folder], replicates=20)
    assert (report["ledger_head_sha256"], report["ledger_entries"]) == (head, 2)
    assert compare_study(plan, ledger, [folder], replicates=20, ledger_head=head) == report
    with pytest.raises(ValueError, match="ledger head differs"):
        compare_study(plan, ledger, [folder], replicates=20, ledger_head="0" * 64)
    # Remove the attempt from the end of the ledger and withhold its directory: a valid, shorter chain.
    ledger.write_bytes(b"")
    short = compare_study(plan, ledger, [], replicates=20)
    assert short["all_planned_attempts_accounted"] is False
    assert (short["ledger_head_sha256"], short["ledger_entries"]) == (
        json.loads(plan.read_text())["seal"]["value"],
        0,
    )
    assert short["ledger_head_sha256"] != head  # the two reports no longer differ only in their counts
    with pytest.raises(ValueError, match="ledger head differs"):
        compare_study(plan, ledger, [], replicates=20, ledger_head=head)


def test_rec4_cli_ledger_head_pins_the_ledger(tmp_path, capsys):
    plan, ledger, folder = study(tmp_path)
    base = ["compare", "--plan", str(plan), "--ledger", str(ledger), "--attempt", str(folder)]
    base += ["--replicates", "20"]
    assert main(base) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ledger_entries"] == 2 and len(report["ledger_head_sha256"]) == 64
    assert main([*base, "--ledger-head", report["ledger_head_sha256"]]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main([*base, "--ledger-head", "0" * 64]) == 2
    assert "ledger head differs" in capsys.readouterr().err
