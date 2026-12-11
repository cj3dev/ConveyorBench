"""Reporting and ranking under uncertainty (spec 05 section 5).

The unit of inference is the attempt. Data are nested: scenarios within
attempts within systems; scenarios are shared across systems (paired).

Interval method by number of attempts k:
  k < 5   provisional: mean and range, no ranks;
  5-9     Student-t over attempt aggregates (k-1 df; built-in 95% table);
  k >= 10 percentile bootstrap over attempts, scenario resampling shared
          across systems (10,000 replicates, seeded random.Random).

Everything here is pure stdlib and deterministic for a given seed.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVISIONAL_MAX_K = 4
T_MAX_K = 9
BOOTSTRAP_REPLICATES = 10_000
DEFAULT_SEED = 20261022

# Two-sided 95% critical values of Student's t, by degrees of freedom 1..30.
T_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
    20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048,
    29: 2.045, 30: 2.042,
}  # fmt: skip

Matrix = Sequence[Sequence[float]]  # attempts x scenarios
Metric = Callable[[Mapping[str, Any]], float]


# --- per-scenario metrics -----------------------------------------------------


# Manifest lists every consumer reads. Each must be present; an absent key is not "nothing to report".
REQUIRED_MANIFEST_LISTS = (
    "wall_exhausted",
    "determinism_wall_limited",
    "incomplete_reasons",
    "determinism_unchecked",
    "infra_only",
    "evaluator_disagreements",
    "publication_blockers",
)


def validate_attempt(
    attempt: Mapping[str, Mapping[str, Any]],
    manifest: Mapping[str, Any] | None = None,
    *,
    require_keys: bool = True,
) -> None:
    """Reject missing evaluator evidence before it can become a numeric score.

    ``require_keys=False`` is only for legacy manifests read with ``--allow-unverified``.
    """
    if any(r.get("status") == "EVAL_INFRA_ERROR" for r in attempt.values()):
        raise ValueError("statistics refuse attempts containing EVAL_INFRA_ERROR results")
    if any(
        "evaluator_disagreement" in r.get("flags", []) or r.get("validator_errors") for r in attempt.values()
    ):
        raise ValueError("statistics refuse evaluator disagreement")
    if manifest is not None:
        if require_keys:
            absent = [key for key in REQUIRED_MANIFEST_LISTS if not isinstance(manifest.get(key), list)]
            if absent:
                raise ValueError(f"evaluation manifest lacks required list(s): {', '.join(absent)}")
        wall = manifest.get("wall_exhausted", [])
        limited = manifest.get("determinism_wall_limited", [])
        for ids in (wall, limited):
            if not isinstance(ids, list) or any(type(s) is not str for s in ids):
                raise ValueError("wall-limited evidence needs scenario-id lists")
            if len(ids) != len(set(ids)) or not set(ids) <= set(attempt):
                raise ValueError("wall-limited evidence has invalid scenario coverage")
        if not set(limited) <= set(wall):
            raise ValueError("wall-limited determinism needs a scored wall failure")
        if wall and manifest.get("host_dependent") is not True:
            raise ValueError("wall exhaustion must disclose host dependence")
        for sid in wall:
            result = attempt[sid]
            runs = manifest.get("runs", {}).get(sid, [])
            if (
                result.get("success") is not False
                or result.get("status") in ("OK", "EVAL_INFRA_ERROR")
                or result.get("metrics", {}).get("fg") != 0
                or not any(
                    run.get("status") == "RESOURCE_LIMIT"
                    and run.get("error_code") in ("R_SUBMISSION_WALL", "R_SUBMISSION_DISK")
                    for run in runs
                )
            ):
                raise ValueError("wall exhaustion must retain its scored controller failure")
        if (
            manifest.get("complete") is not True
            or manifest.get("incomplete_reasons")
            or manifest.get("determinism_unchecked")
            or manifest.get("infra_only")
            or manifest.get("evaluator_disagreements")
        ):
            raise ValueError("statistics refuse incomplete evaluations")
        if any(
            r.get("status") == "EVAL_INFRA_ERROR" for runs in manifest.get("runs", {}).values() for r in runs
        ):
            raise ValueError("statistics refuse attempts containing EVAL_INFRA_ERROR runs")


@dataclass(frozen=True)
class EvaluationEvidence:
    """Saved controller evaluation, not proof of an independent model attempt."""

    results: dict[str, dict]
    manifest: dict | None
    path: Path
    results_sha256: str
    manifest_sha256: str | None
    file_identity: tuple[int, int]


class EvidenceChecksumError(ValueError):
    """The exact evidence bytes read do not match an external sealed record."""


def _strict_json(data: bytes, what: str):
    def no_duplicates(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"{what} contains duplicate JSON key: {key}")
            value[key] = item
        return value

    def no_constant(name):
        raise ValueError(f"{what} contains non-finite JSON number: {name}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"{what} contains non-finite JSON number: {value}")
        return number

    return json.loads(
        data,
        object_pairs_hook=no_duplicates,
        parse_constant=no_constant,
        parse_float=finite_float,
    )


def load_evidence(
    path: Path,
    *,
    allow_unverified: bool = False,
    expected_results_sha256: str | None = None,
    expected_manifest_sha256: str | None = None,
) -> EvaluationEvidence:
    results_file = path / "results.json" if path.is_dir() else path
    # Keep the opened file's identity beside the exact bytes parsed. Re-statting the path later would let a
    # same-filesystem replacement defeat duplicate-evidence detection after this read.
    with results_file.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        file_identity = (stat.st_dev, stat.st_ino)
        raw_results = stream.read()
    results_sha256 = hashlib.sha256(raw_results).hexdigest()
    if expected_results_sha256 is not None and results_sha256 != expected_results_sha256:
        raise EvidenceChecksumError("results checksum differs")
    records = _strict_json(raw_results, "results")
    if not isinstance(records, list) or not records:
        raise ValueError("results must be a nonempty list")
    attempt: dict[str, dict] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each result must be an object")  # noqa: TRY004 - invalid serialized evidence
        sid = record.get("scenario_id")
        if not isinstance(sid, str) or not sid:
            raise ValueError("each result needs a scenario_id")
        if sid in attempt:
            raise ValueError("duplicate scenario_id in results")
        if type(record.get("success")) is not bool or not isinstance(record.get("metrics"), dict):
            raise ValueError("results need a boolean success and metrics object")
        if record.get("status") not in (
            "OK",
            "CONTROLLER_CRASH",
            "CONTROLLER_TIMEOUT",
            "PROTOCOL_ERROR",
            "RESOURCE_LIMIT",
            "EVAL_INFRA_ERROR",
        ):
            raise ValueError("result has unknown outcome status")
        if record["status"] == "EVAL_INFRA_ERROR":
            raise ValueError("statistics refuse attempts containing EVAL_INFRA_ERROR results")
        if record["success"] and record["status"] != "OK":
            raise ValueError("a failed controller cannot be successful")
        fg = record["metrics"].get("fg")
        if fg is not None and (
            type(fg) not in (int, float)
            or (type(fg) is float and not math.isfinite(fg))
            or not 0 <= fg <= 1
        ):
            raise ValueError("fg must be null or a finite number in [0, 1]")
        if not isinstance(record.get("flags", []), list):
            raise ValueError("result flags must be a list")  # noqa: TRY004 - invalid serialized evidence
        attempt[sid] = record
    manifest_file = results_file.parent / "manifest.json"
    raw_manifest = manifest_file.read_bytes() if manifest_file.exists() else None
    manifest_sha256 = hashlib.sha256(raw_manifest).hexdigest() if raw_manifest is not None else None
    if expected_manifest_sha256 is not None and manifest_sha256 != expected_manifest_sha256:
        raise EvidenceChecksumError("evaluation manifest checksum differs")
    manifest = _strict_json(raw_manifest, "manifest") if raw_manifest is not None else None
    if manifest is not None and not isinstance(manifest, dict):
        raise ValueError("evaluation manifest must be an object")
    validate_attempt(attempt, manifest, require_keys=not allow_unverified)
    if manifest is not None and (
        not allow_unverified or "result_artifacts" in manifest or "successes" in manifest
    ):
        # The manifest must describe exactly this results file. Identities are read from the manifest and
        # outcomes from the results; without this they are two unrelated files (a wrong path, a one-file edit).
        artifacts = manifest.get("result_artifacts")
        if not isinstance(artifacts, dict) or artifacts.get("results.json") != results_sha256:
            raise ValueError(
                "evaluation manifest does not describe this results file: results checksum differs"
            )
        if type(manifest.get("successes")) is not int or manifest["successes"] != sum(
            1 for record in records if record["success"]
        ):
            raise ValueError("evaluation manifest success count differs from the results rows")
    if not allow_unverified:
        if manifest is None:
            raise ValueError(
                "missing evaluation manifest; --allow-unverified is for exploratory results only"
            )
        declared = manifest.get("scenarios")
        if (
            not isinstance(declared, list)
            or not all(isinstance(sid, str) for sid in declared)
            or len(declared) != len(attempt)
            or set(declared) != set(attempt)
        ):
            raise ValueError("incomplete evaluation: scenario roster differs from results")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(manifest.get("image_digest", ""))):
            raise ValueError("evaluation needs an immutable image digest")
        if not isinstance(manifest.get("limits"), dict) or not manifest["limits"]:
            raise ValueError("evaluation needs recorded controller limits")
        for record in records:
            if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("scenario_sha256", ""))):
                raise ValueError("result needs a scenario content hash")
    return EvaluationEvidence(
        attempt,
        manifest,
        results_file.resolve(),
        results_sha256,
        manifest_sha256,
        file_identity,
    )


def load_attempt(path: Path, *, allow_unverified: bool = False) -> dict[str, dict]:
    return load_evidence(path, allow_unverified=allow_unverified).results


def validate_compatible(
    evidence: Sequence[EvaluationEvidence], *, allow_unverified: bool = False
) -> list[str]:
    """Fail closed on mismatched populations and evaluation conditions."""
    if not evidence:
        raise ValueError("at least one evaluation is required")
    first = evidence[0]
    scenario_ids = sorted(first.results)
    seen: set[tuple[int, int]] = set()
    for item in evidence:
        if item.file_identity in seen:
            raise ValueError("same result file supplied more than once")
        seen.add(item.file_identity)
        if sorted(item.results) != scenario_ids:
            raise ValueError("scenario rosters differ; missing scenarios are not model failures")
        if not allow_unverified:
            for sid in scenario_ids:
                if item.results[sid]["scenario_sha256"] != first.results[sid]["scenario_sha256"]:
                    raise ValueError("scenario content hashes differ")
            for key in ("image_digest", "limits", "submission_wall_ms", "evaluation_policy"):
                if item.manifest.get(key) != first.manifest.get(key):
                    raise ValueError(f"evaluation conditions differ: {key}")
            # Runs scored by different engine, validator or evaluator sources are not one population.
            identities = item.manifest.get("code_identities")
            if (
                not isinstance(identities, dict)
                or not identities
                or identities != first.manifest.get("code_identities")
            ):
                raise ValueError("evaluation conditions differ: code_identities")
    return scenario_ids


def success_metric(result: Mapping[str, Any]) -> float:
    return 1.0 if result.get("success") else 0.0


def fg_metric(result: Mapping[str, Any]) -> float:
    """Safety-gated fulfilment; null (empty population) counts as 0 for aggregation."""
    value = result.get("metrics", {}).get("fg")
    return float(value) if value is not None else 0.0


def safe_completion_metric(result: Mapping[str, Any]) -> float:
    """Completed horizon without critical violations; crashes are never safe completions."""
    if result.get("status") != "OK":
        return 0.0
    violations = result.get("counts", {}).get("violations", {})
    critical = [violations.get(code) for code in ("S1_HAZMAT_ZONE", "S1_LOTO")]
    if any(type(value) is not int or value < 0 for value in critical):
        raise ValueError("safe completion requires recorded critical violation counts")
    return float(sum(critical) == 0)


def attempt_matrix(
    attempts: Sequence[Mapping[str, Mapping[str, Any]]],
    scenario_ids: Sequence[str],
    metric: Metric = success_metric,
) -> list[list[float]]:
    """Build the attempts x scenarios matrix; a missing scenario in an attempt counts as 0 (never imputed)."""
    matrix: list[list[float]] = []
    for attempt in attempts:
        validate_attempt(attempt)
        row = []
        for scenario_id in scenario_ids:
            result = attempt.get(scenario_id)
            row.append(metric(result) if result is not None else 0.0)
        matrix.append(row)
    return matrix


# --- basic aggregates ---------------------------------------------------------


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else math.nan


def attempt_aggregates(matrix: Matrix) -> list[float]:
    """One aggregate per attempt (the mean over its scenarios)."""
    return [mean(row) for row in matrix]


def iqm(values: Sequence[float]) -> float:
    """Interquartile mean: drop floor(n/4) lowest and highest values, mean of the rest."""
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return math.nan
    trim = n // 4
    kept = ordered[trim : n - trim]
    return mean(kept)


def pass_k(matrix: Matrix, k: int, threshold: float = 1.0) -> float:
    """pass^k: probability that k independent attempts all succeed, averaged over scenarios.

    Per scenario, with n attempts of which c succeeded, the unbiased estimate is
    C(c, k) / C(n, k); scenarios with n < k contribute nothing and k > n raises.
    """
    if not matrix:
        return math.nan
    n = len(matrix)
    if k < 1 or k > n:
        raise ValueError(f"k must be in 1..{n}")
    scenarios = len(matrix[0])
    total = 0.0
    for s in range(scenarios):
        c = sum(1 for row in matrix if row[s] >= threshold)
        total += math.comb(c, k) / math.comb(n, k)
    return total / scenarios if scenarios else math.nan


def student_t_interval(values: Sequence[float], confidence: float = 0.95) -> tuple[float, float, float]:
    """(mean, low, high) with k-1 degrees of freedom from the built-in two-sided 95% table."""
    if confidence != 0.95:
        raise ValueError("only the 95% two-sided table is built in")
    k = len(values)
    if k < 2:
        raise ValueError("Student-t needs at least two attempts")
    df = k - 1
    if df not in T_95:
        raise ValueError(f"no t value for {df} degrees of freedom")
    m = mean(values)
    variance = sum((v - m) ** 2 for v in values) / df
    half = T_95[df] * math.sqrt(variance / k)
    return m, m - half, m + half


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile on an already sorted list (q in [0, 1])."""
    if not sorted_values:
        return math.nan
    position = q * (len(sorted_values) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return sorted_values[low]
    weight = position - low
    return sorted_values[low] * (1 - weight) + sorted_values[high] * weight


# --- bootstrap ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BootstrapPlan:
    """Resampling indices shared across systems so scenario uncertainty is paired."""

    scenario_draws: tuple[tuple[int, ...], ...]  # per replicate
    seed: int

    @classmethod
    def build(
        cls,
        n_scenarios: int,
        replicates: int = BOOTSTRAP_REPLICATES,
        seed: int = DEFAULT_SEED,
        strata: Sequence[str] | None = None,
    ) -> BootstrapPlan:
        if type(n_scenarios) is not int or n_scenarios < 1 or type(replicates) is not int or replicates < 1:
            raise ValueError("bootstrap needs positive scenario and replicate counts")
        if strata is not None and (len(strata) != n_scenarios or any(not isinstance(s, str) for s in strata)):
            raise ValueError("strata must give one string per scenario")
        rng = random.Random(seed)
        if strata is None:
            draws = tuple(
                tuple(rng.randrange(n_scenarios) for _ in range(n_scenarios)) for _ in range(replicates)
            )
        else:
            groups: dict[str, list[int]] = {}
            for i, label in enumerate(strata):
                groups.setdefault(label, []).append(i)
            draws = tuple(tuple(rng.choice(groups[label]) for label in strata) for _ in range(replicates))
        return cls(draws, seed)


def _replicate_means(matrix: Matrix, plan: BootstrapPlan, rng: random.Random) -> list[float]:
    """Mean of resampled attempt aggregates for each replicate (attempts resampled per system)."""
    k = len(matrix)
    out: list[float] = []
    for draw in plan.scenario_draws:
        total = 0.0
        for _ in range(k):
            row = matrix[rng.randrange(k)]
            total += sum(row[i] for i in draw) / len(draw)
        out.append(total / k)
    return out


def bootstrap_interval(
    matrix: Matrix, plan: BootstrapPlan, *, system_seed: int = 0
) -> tuple[float, float, float, list[float]]:
    """(point, low, high, replicate_means): percentile bootstrap over attempts with shared scenario draws."""
    rng = random.Random(f"{plan.seed}:attempts:{system_seed}")
    replicates = _replicate_means(matrix, plan, rng)
    ordered = sorted(replicates)
    return (
        mean(attempt_aggregates(matrix)),
        percentile(ordered, 0.025),
        percentile(ordered, 0.975),
        replicates,
    )


# --- per-system summary --------------------------------------------------------


def summarize_system(
    matrix: Matrix, *, plan: BootstrapPlan | None = None, system_seed: int = 0
) -> dict[str, Any]:
    """Attempt-level summary with the interval method chosen by k (spec 05 section 5 table)."""
    k = len(matrix)
    aggregates = attempt_aggregates(matrix)
    base = {
        "k": k,
        "n_scenarios": len(matrix[0]) if matrix else 0,
        "mean": mean(aggregates) if aggregates else None,
        "iqm": iqm(aggregates) if aggregates else None,
        "attempts": aggregates,
        "ranks_allowed": False,
        "observed_range": [min(aggregates), max(aggregates)] if aggregates else [None, None],
    }
    if k == 0:
        return base | {"method": "none", "low": None, "high": None, "label": "no attempts"}
    if k <= PROVISIONAL_MAX_K:
        return base | {
            "method": "range",
            "low": min(aggregates),
            "high": max(aggregates),
            "label": "provisional",
        }
    if k <= T_MAX_K:
        if min(aggregates) == max(aggregates):
            return base | {
                "method": "student_t",
                "low": None,
                "high": None,
                "label": "no observed variation",
                "interval_status": "degenerate",
            }
        _, low, high = student_t_interval(aggregates)
        return base | {
            "method": "student_t",
            "low": max(low, 0.0),
            "high": min(high, 1.0),
            "label": "wide CI",
        }
    if plan is None:
        plan = BootstrapPlan.build(len(matrix[0]))
    _, low, high, replicates = bootstrap_interval(matrix, plan, system_seed=system_seed)
    if min(replicates) == max(replicates):
        return base | {
            "method": "bootstrap",
            "low": None,
            "high": None,
            "label": "no observed variation",
            "interval_status": "degenerate",
        }
    return base | {"method": "bootstrap", "low": low, "high": high, "label": "normal", "ranks_allowed": True}


def paired_difference(
    matrix_a: Matrix,
    matrix_b: Matrix,
    *,
    plan: BootstrapPlan | None = None,
    seeds: tuple[int, int] = (0, 1),
) -> dict[str, Any]:
    """A minus B, paired by scenario through the shared bootstrap draws.

    Returns the mean difference of attempt aggregates. Bootstrap intervals and
    bootstrap win fractions require at least ten attempts per system. Smaller
    samples show the observed difference only, never an inferential claim.
    """
    if not matrix_a or not matrix_b:
        raise ValueError("both systems need attempts")
    if len(matrix_a[0]) != len(matrix_b[0]):
        raise ValueError("paired comparison needs the same scenarios")
    k = min(len(matrix_a), len(matrix_b))
    if k <= T_MAX_K:
        return {
            "mean_diff": mean(attempt_aggregates(matrix_a)) - mean(attempt_aggregates(matrix_b)),
            "low": None,
            "high": None,
            "bootstrap_mean_win_fraction": None,
            "k": k,
            "label": "descriptive_only",
            "includes_zero": None,
            "method": "descriptive_only",
        }
    if plan is None:
        plan = BootstrapPlan.build(len(matrix_a[0]))
    _, _, _, reps_a = bootstrap_interval(matrix_a, plan, system_seed=seeds[0])
    _, _, _, reps_b = bootstrap_interval(matrix_b, plan, system_seed=seeds[1])
    diffs = sorted(a - b for a, b in zip(reps_a, reps_b, strict=True))
    if min(reps_a) == max(reps_a) or min(reps_b) == max(reps_b) or min(diffs) == max(diffs):
        return {
            "mean_diff": mean(attempt_aggregates(matrix_a)) - mean(attempt_aggregates(matrix_b)),
            "low": None,
            "high": None,
            "bootstrap_mean_win_fraction": None,
            "k": k,
            "label": (
                "one_system_degenerate"
                if min(reps_a) == max(reps_a) or min(reps_b) == max(reps_b)
                else "difference_degenerate"
            ),
            "includes_zero": None,
            "method": "paired_scenario_bootstrap",
            "interval_status": "degenerate",
        }
    wins = sum(1.0 if d > 0 else 0.5 if d == 0 else 0.0 for d in diffs)
    return {
        "mean_diff": mean(attempt_aggregates(matrix_a)) - mean(attempt_aggregates(matrix_b)),
        "low": percentile(diffs, 0.025),
        "high": percentile(diffs, 0.975),
        "bootstrap_mean_win_fraction": wins / len(diffs),
        "k": k,
        "label": "provisional" if k <= PROVISIONAL_MAX_K else "wide CI" if k <= T_MAX_K else "normal",
        "includes_zero": percentile(diffs, 0.025) <= 0.0 <= percentile(diffs, 0.975),
        "method": "paired_scenario_bootstrap",
    }


def rank_bands(
    systems: Mapping[str, Matrix], *, plan: BootstrapPlan | None = None
) -> dict[str, dict[str, Any]]:
    """2.5th-97.5th percentile of each system's rank across replicates (rank 1 = best).

    Only defined when every system has k >= 10 and nondegenerate resamples;
    otherwise no ranks are published. Overlap does not establish equivalence.
    """
    names = sorted(systems)
    if not names:
        return {}
    if any(len(systems[name]) <= T_MAX_K for name in names):
        return {name: {"low": None, "high": None, "ranks_allowed": False} for name in names}
    n_scenarios = len(systems[names[0]][0])
    if plan is None:
        plan = BootstrapPlan.build(n_scenarios)
    replicates = {
        name: bootstrap_interval(systems[name], plan, system_seed=index)[3]
        for index, name in enumerate(names)
    }
    if any(min(values) == max(values) for values in replicates.values()):
        return {
            name: {"low": None, "high": None, "ranks_allowed": False, "interval_status": "degenerate"}
            for name in names
        }
    ranks: dict[str, list[int]] = {name: [] for name in names}
    for r in range(len(plan.scenario_draws)):
        values = {name: replicates[name][r] for name in names}
        for name in names:
            # Competition rank: ties share the best rank, so identical systems overlap (tied), never order.
            ranks[name].append(1 + sum(1 for other in names if values[other] > values[name]))
    bands: dict[str, dict[str, Any]] = {}
    for name in names:
        ordered_ranks = sorted(ranks[name])
        bands[name] = {
            "low": percentile(ordered_ranks, 0.025),
            "high": percentile(ordered_ranks, 0.975),
            "ranks_allowed": True,
        }
    for name in names:
        tied = [
            other
            for other in names
            if other != name
            and bands[other]["low"] <= bands[name]["high"]
            and bands[name]["low"] <= bands[other]["high"]
        ]
        bands[name]["not_distinguished_from"] = tied
    return bands


def leaderboard(
    systems: Mapping[str, Sequence[Mapping[str, Mapping[str, Any]]]],
    scenario_ids: Sequence[str],
    *,
    metric: Metric = success_metric,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = DEFAULT_SEED,
    strata: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Everything the leaderboard publishes for one metric, from saved per-scenario records."""
    names = sorted(systems)
    matrices = {name: attempt_matrix(systems[name], scenario_ids, metric) for name in names}
    plan = BootstrapPlan.build(len(scenario_ids), replicates=replicates, seed=seed, strata=strata)
    summary = {
        name: summarize_system(matrices[name], plan=plan, system_seed=i) for i, name in enumerate(names)
    }
    for name in names:
        k = len(matrices[name])
        successes = attempt_matrix(systems[name], scenario_ids, success_metric)
        summary[name]["pass_k"] = {str(j): pass_k(successes, j) for j in range(1, k + 1)} if k else {}
        summary[name]["pass_k_metric"] = "scenario_success"
    comparisons = {}
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            if i < j:
                comparisons[f"{a} vs {b}"] = paired_difference(
                    matrices[a], matrices[b], plan=plan, seeds=(i, j)
                )
    return {
        "n_scenarios": len(scenario_ids),
        "replicates": replicates,
        "seed": seed,
        "systems": summary,
        "comparisons": comparisons,
        "rank_bands": rank_bands(matrices, plan=plan),
    }


def scenario_ids_from(attempts: Iterable[Mapping[str, Any]]) -> list[str]:
    ids: set[str] = set()
    for attempt in attempts:
        ids.update(attempt)
    return sorted(ids)
