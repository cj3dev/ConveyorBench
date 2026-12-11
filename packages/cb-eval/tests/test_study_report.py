"""Hand-computed profiles preserve the planned attempt denominator and safety."""

from cb_eval.comparison import _zero_results, summarize_study


def scenario(sid, split):
    return {"id": sid, "sha256": "a" * 64, "split": split, "family": "NOMINAL", "tier": "T1"}


def plan():
    return {
        "study_id": "example",
        "seal": {"value": "a" * 64},
        "comparison_kind": "system",
        "primary_contrast": ["a", "b"],
        "systems": [{"id": "a"}, {"id": "b"}],
        "scenarios": [scenario("id", "hidden-id"), scenario("shift", "hidden-shift"), scenario("dev", "dev")],
    }


def row(success, safe=True):
    return {
        "status": "OK",
        "success": success,
        "metrics": {"fg": 0.98 if success else 0},
        "_all_runs_safe_complete": safe,
    }


def manifest(system, outcome="SUBMITTED"):
    return {"system_id": system, "outcome": {"class": outcome}}


def test_failed_builds_are_zero_not_dropped_and_unsafe_reruns_are_visible():
    p = plan()
    passed = {s["id"]: row(True) for s in p["scenarios"]}
    unsafe = {s["id"]: row(False, False) for s in p["scenarios"]}
    completed = [
        (manifest("a"), passed),
        (manifest("a", "NO_SUBMISSION"), _zero_results(p["scenarios"], "NO_SUBMISSION")),
        (manifest("b"), unsafe),
        (manifest("b"), unsafe),
    ]
    counts = {system: {"k_planned": 2, "k_completed": 2, "k_missing": 0} for system in ("a", "b")}
    report = summarize_study(p, completed, counts, replicates=20)
    assert report["profiles"]["hidden-id"]["success"]["a"]["mean"] == 0.5
    assert report["profiles"]["hidden-id"]["safe_completion"]["a"]["mean"] == 0.5
    assert report["profiles"]["hidden-id"]["safe_completion"]["b"]["mean"] == 0
    assert report["outcomes"]["a"]["NO_SUBMISSION"] == 1
    assert report["primary_difference"]["mean_diff"] == 0.5
    assert report["primary_difference"]["low"] is None
    assert not report["inferential_comparison_ready"]


def test_missing_infrastructure_is_visible_and_not_imputed_as_a_controller_failure():
    p = plan()
    passed = {s["id"]: row(True) for s in p["scenarios"]}
    completed = [
        (manifest("a"), passed),
        (manifest("a", "INFRA_ERROR"), {}),
        (manifest("b"), passed),
        (manifest("b"), passed),
    ]
    counts = {
        "a": {"k_planned": 2, "k_completed": 1, "k_missing": 1},
        "b": {"k_planned": 2, "k_completed": 2, "k_missing": 0},
    }
    report = summarize_study(p, completed, counts, replicates=20)
    assert report["profiles"]["hidden-id"]["success"]["a"]["k"] == 1
    assert report["profiles"]["hidden-id"]["success"]["a"]["mean"] == 1
    assert report["counts"]["a"]["k_missing"] == 1
    assert not report["all_planned_attempts_accounted"]
    assert report["primary_difference"]["interval_status"] == "missing_attempts"
    assert report["primary_difference"]["label"] == "missing_attempts"
    for profile in report["profiles"].values():
        for metric in profile.values():
            assert metric["a"]["label"] == "missing_attempts"
            assert metric["a"]["low"] is None and metric["a"]["high"] is None
            assert metric["b"]["label"] != "missing_attempts"


def test_shift_and_practice_gaps_are_computed_within_attempt():
    p = plan()
    completed = [
        (manifest("a"), {"id": row(True), "shift": row(False), "dev": row(True)}),
        (manifest("a"), {"id": row(False), "shift": row(False), "dev": row(True)}),
        (manifest("b"), {"id": row(False), "shift": row(False), "dev": row(False)}),
    ]
    counts = {"a": {"k_missing": 0}, "b": {"k_missing": 0}}
    report = summarize_study(p, completed, counts, replicates=20)
    assert report["gaps"]["shift_drop"]["a"]["attempts"] == [1, 0]
    assert report["gaps"]["shift_drop"]["a"]["mean"] == 0.5
    assert report["gaps"]["generalization_gap"]["a"]["attempts"] == [0, 1]
    assert report["gaps"]["generalization_gap"]["a"]["mean"] == 0.5
