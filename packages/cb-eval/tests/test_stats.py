"""Hand-computed checks for the attempt-level statistics (spec 05 section 5)."""

from __future__ import annotations

import math

import pytest
from cb_eval import stats


def test_student_t_interval_hand_computed() -> None:
    # k = 5, df = 4: mean 0.7, sample variance 0.025, se = sqrt(0.025/5) = 0.070711, t = 2.776
    m, low, high = stats.student_t_interval([0.5, 0.6, 0.7, 0.8, 0.9])
    assert m == pytest.approx(0.7)
    assert low == pytest.approx(0.7 - 2.776 * 0.0707107, abs=1e-6)
    assert high == pytest.approx(0.7 + 2.776 * 0.0707107, abs=1e-6)
    with pytest.raises(ValueError):
        stats.student_t_interval([0.5])


def test_iqm_trims_a_quarter_each_side() -> None:
    assert stats.iqm([8, 1, 7, 2, 6, 3, 5, 4]) == 4.5  # keeps 3,4,5,6
    assert stats.iqm([0, 10, 10, 10, 100]) == 10  # trims 1 each side
    assert stats.iqm([0.3]) == 0.3
    assert math.isnan(stats.iqm([]))


def test_pass_k_unbiased_estimator() -> None:
    matrix = [[1, 1], [1, 1], [1, 0]]  # scenario 0: 3/3, scenario 1: 2/3
    assert stats.pass_k(matrix, 1) == pytest.approx((1 + 2 / 3) / 2)
    assert stats.pass_k(matrix, 2) == pytest.approx((1 + 1 / 3) / 2)
    assert stats.pass_k(matrix, 3) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        stats.pass_k(matrix, 4)


def test_percentile_interpolates() -> None:
    assert stats.percentile([1, 2, 3, 4], 0.5) == 2.5
    assert stats.percentile([1, 2, 3, 4], 0.025) == pytest.approx(1.075)
    assert stats.percentile([1, 2, 3, 4], 1.0) == 4


def test_attempt_matrix_missing_scenarios_count_as_zero() -> None:
    attempts = [
        {"s1": {"success": True}, "s2": {"success": False}},
        {"s1": {"success": True}},  # s2 missing: never imputed, counts as failure
    ]
    assert stats.attempt_matrix(attempts, ["s1", "s2"]) == [[1.0, 0.0], [1.0, 0.0]]
    fg = stats.attempt_matrix(
        [{"s1": {"metrics": {"fg": 0.25}}, "s2": {"metrics": {"fg": None}}}], ["s1", "s2"], stats.fg_metric
    )
    assert fg == [[0.25, 0.0]]


def test_summary_method_follows_k() -> None:
    scenarios = 4
    three = [[1.0] * scenarios, [0.5] * scenarios, [0.0] * scenarios]
    provisional = stats.summarize_system(three)
    assert provisional["method"] == "range" and provisional["label"] == "provisional"
    assert (provisional["low"], provisional["high"], provisional["mean"]) == (0.0, 1.0, 0.5)
    assert provisional["ranks_allowed"] is False

    five = [[v] * scenarios for v in (0.5, 0.6, 0.7, 0.8, 0.9)]
    t = stats.summarize_system(five)
    assert t["method"] == "student_t" and t["label"] == "wide CI"
    assert t["low"] == pytest.approx(0.7 - 2.776 * 0.0707107, abs=1e-6)

    ten = [[1.0] * scenarios] * 10
    plan = stats.BootstrapPlan.build(scenarios, replicates=300, seed=1)
    boot = stats.summarize_system(ten, plan=plan)
    assert boot["method"] == "bootstrap" and boot["ranks_allowed"] is False
    assert (boot["low"], boot["high"], boot["mean"]) == (None, None, 1.0)
    assert boot["interval_status"] == "degenerate"


def test_bootstrap_is_deterministic_and_covers_the_mean() -> None:
    rng_matrix = [[(a * 7 + s * 3) % 5 / 4 for s in range(12)] for a in range(10)]
    plan = stats.BootstrapPlan.build(12, replicates=500, seed=42)
    first = stats.bootstrap_interval(rng_matrix, plan)
    second = stats.bootstrap_interval(rng_matrix, plan)
    assert first == second
    point, low, high, reps = first
    assert len(reps) == 500
    assert low <= point <= high
    other = stats.bootstrap_interval(rng_matrix, stats.BootstrapPlan.build(12, replicates=500, seed=43))
    assert other[3] != reps


def test_paired_difference_hand_cases() -> None:
    scenarios = 6
    plan = stats.BootstrapPlan.build(scenarios, replicates=200, seed=3)
    ones = [[1.0] * scenarios] * 10
    zeros = [[0.0] * scenarios] * 10
    clear = stats.paired_difference(ones, zeros, plan=plan)
    assert (clear["mean_diff"], clear["low"], clear["high"], clear["bootstrap_mean_win_fraction"]) == (
        1.0,
        None,
        None,
        None,
    )
    assert clear["includes_zero"] is None and clear["interval_status"] == "degenerate"
    same = stats.paired_difference(ones, ones, plan=plan)
    assert same["bootstrap_mean_win_fraction"] is None and same["includes_zero"] is None
    varying_a = [[1 - i % 2 * 0.01] * scenarios for i in range(10)]
    varying_b = [[i % 2 * 0.01] * scenarios for i in range(10)]
    variable = stats.paired_difference(varying_a, varying_b, plan=plan)
    assert variable["bootstrap_mean_win_fraction"] == 1.0 and variable["includes_zero"] is False
    with pytest.raises(ValueError):
        stats.paired_difference(ones, [[1.0] * 5] * 10, plan=plan)
    few = stats.paired_difference(ones[:3], zeros[:3], plan=plan)
    assert few["label"] == "descriptive_only"
    assert stats.paired_difference(ones[:6], zeros[:6], plan=plan)["label"] == "descriptive_only"
    assert stats.paired_difference(ones, varying_b, plan=plan)["label"] == "one_system_degenerate"


def test_rank_bands_separate_and_tie() -> None:
    scenarios = 5
    plan = stats.BootstrapPlan.build(scenarios, replicates=200, seed=5)
    systems = {
        "A": [[1 - i % 2 * 0.01] * scenarios for i in range(10)],
        "B": [[0.5 - i % 2 * 0.01] * scenarios for i in range(10)],
        "C": [[i % 2 * 0.01] * scenarios for i in range(10)],
    }
    bands = stats.rank_bands(systems, plan=plan)
    assert (bands["A"]["low"], bands["A"]["high"], bands["A"]["not_distinguished_from"]) == (1, 1, [])
    assert (bands["B"]["low"], bands["B"]["high"]) == (2, 2)
    assert (bands["C"]["low"], bands["C"]["high"]) == (3, 3)

    tied = stats.rank_bands({"A": systems["A"], "A2": systems["A"]}, plan=plan)
    assert tied["A"]["not_distinguished_from"] == ["A2"] and tied["A2"]["not_distinguished_from"] == ["A"]

    few = stats.rank_bands({"A": systems["A"][:9], "B": systems["B"]}, plan=plan)
    assert few["A"] == {"low": None, "high": None, "ranks_allowed": False}


def test_leaderboard_end_to_end_small() -> None:
    scenario_ids = [f"s{i}" for i in range(8)]
    good = [{sid: {"success": i % 4 != 0, "metrics": {"fg": 0.9}} for i, sid in enumerate(scenario_ids)}] * 10
    bad = [{sid: {"success": False, "metrics": {"fg": 0.1}} for sid in scenario_ids}] * 3
    board = stats.leaderboard({"good": good, "bad": bad}, scenario_ids, replicates=100, seed=9)
    assert board["systems"]["good"]["method"] == "bootstrap"
    assert board["systems"]["good"]["mean"] == pytest.approx(0.75)
    assert board["systems"]["good"]["pass_k"]["10"] == pytest.approx(0.75)
    assert board["systems"]["bad"]["method"] == "range" and board["systems"]["bad"]["mean"] == 0.0
    assert board["comparisons"]["bad vs good"]["mean_diff"] == pytest.approx(-0.75)
    assert board["rank_bands"]["good"]["ranks_allowed"] is False  # bad has k=3: no ranks published
    assert stats.scenario_ids_from(good + bad) == scenario_ids
