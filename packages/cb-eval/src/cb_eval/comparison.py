"""Compare a registered study, preserving failed and missing coding attempts.

The trusted operator owns the plan and ledger. Hashes detect changed artifacts;
they do not establish the honesty of an operator who can replace all evidence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import stats

ZERO_OUTCOMES = {"NO_SUBMISSION", "AGENT_ERROR"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _safe_metric(result: dict) -> float:
    if result.get("status") in ZERO_OUTCOMES:
        return 0.0
    value = result.get("_all_runs_safe_complete")
    if type(value) is not bool:
        raise ValueError("comparison requires retained-run safety evidence")
    return float(value)


def _zero_results(scenarios: list[dict], outcome: str) -> dict[str, dict]:
    return {
        item["id"]: {
            "scenario_id": item["id"],
            "scenario_sha256": item["sha256"],
            "success": False,
            "status": outcome,
            "metrics": {"fg": 0},
            "counts": None,
            "_all_runs_safe_complete": False,
        }
        for item in scenarios
    }


def summarize_study(
    plan: dict,
    completed: list[tuple[dict, dict]],
    counts: dict,
    *,
    replicates: int = stats.BOOTSTRAP_REPLICATES,
    seed: int = stats.DEFAULT_SEED,
) -> dict:
    """Aggregate already verified terminal attempts; no files or ledger mutations."""
    systems = {system["id"]: [] for system in plan["systems"]}
    outcomes: dict[str, dict[str, int]] = {system: {} for system in systems}
    for manifest, results in completed:
        system = manifest["system_id"]
        status = manifest["outcome"]["class"]
        outcomes[system][status] = outcomes[system].get(status, 0) + 1
        if status == "INFRA_ERROR":
            continue
        systems[system].append(results)

    subsets = {"hidden-id": [s for s in plan["scenarios"] if s["split"] == "hidden-id"]}
    for split in ("hidden-shift", "dev"):
        subset = [s for s in plan["scenarios"] if s["split"] == split]
        if subset:
            subsets[split] = subset
    for family in ("NOMINAL", "SURGE", "DISRUPT"):
        subset = [s for s in subsets["hidden-id"] if s["family"] == family]
        if subset:
            subsets[f"hidden-id:{family}"] = subset

    metrics = {
        "success": stats.success_metric,
        "fulfilment": stats.fg_metric,
        "safe_completion": _safe_metric,
    }
    profiles: dict[str, Any] = {}
    for name, scenarios in subsets.items():
        if not scenarios:
            continue
        ids = [s["id"] for s in scenarios]
        strata = [f"{s['split']}:{s['family']}" for s in scenarios]
        profiles[name] = {}
        for label, metric in metrics.items():
            matrices = {
                system: stats.attempt_matrix(attempts, ids, metric) for system, attempts in systems.items()
            }
            resampling = stats.BootstrapPlan.build(len(ids), replicates=replicates, seed=seed, strata=strata)
            profiles[name][label] = {
                system: stats.summarize_system(matrix, plan=resampling, system_seed=index)
                for index, (system, matrix) in enumerate(sorted(matrices.items()))
            }
            # Profile summaries do not authorize a ranking. Only the registered
            # primary contrast below receives an inferential difference interval.
            for system, summary in profiles[name][label].items():
                summary["ranks_allowed"] = False
                system_counts = counts[system]
                if any(system_counts.get(k, 0) for k in ("k_missing", "pending", "unattempted")):
                    summary.update(
                        low=None, high=None, label="missing_attempts", interval_status="missing_attempts"
                    )

    missing = any(
        row.get("k_missing", 0) or row.get("pending", 0) or row.get("unattempted", 0)
        for row in counts.values()
    )
    contrast = plan.get("primary_contrast")
    difference = None
    if contrast and all(systems[system] for system in contrast):
        ids = [s["id"] for s in subsets["hidden-id"]]
        if ids:
            matrices = [stats.attempt_matrix(systems[system], ids) for system in contrast]
            resampling = stats.BootstrapPlan.build(
                len(ids),
                replicates=replicates,
                seed=seed,
                strata=[s["family"] for s in subsets["hidden-id"]],
            )
            difference = stats.paired_difference(*matrices, plan=resampling)
            if missing:
                for key in ("low", "high", "bootstrap_mean_win_fraction", "includes_zero"):
                    difference[key] = None
                difference["interval_status"] = "missing_attempts"
                difference["label"] = "missing_attempts"
            difference["systems"] = contrast

    # Compute gaps within the same controller attempt before averaging. An
    # all-zero failed build is in both denominators; missing runs remain absent.
    gaps = {}
    id_ids = [s["id"] for s in subsets["hidden-id"]]
    if id_ids:
        for name, first, second in (
            ("shift_drop", "hidden-id", "hidden-shift"),
            ("generalization_gap", "dev", "hidden-id"),
        ):
            if first not in subsets or second not in subsets:
                continue
            first_ids = [s["id"] for s in subsets[first]]
            second_ids = [s["id"] for s in subsets[second]]
            gaps[name] = {}
            for system, attempts in systems.items():
                values = [
                    stats.mean([stats.success_metric(attempt[s]) for s in first_ids])
                    - stats.mean([stats.success_metric(attempt[s]) for s in second_ids])
                    for attempt in attempts
                ]
                gaps[name][system] = {
                    "mean": stats.mean(values) if values else None,
                    "attempts": values,
                    "method": "descriptive_paired_within_attempt",
                }

    return {
        "format": "cb-comparison/0.1",
        "study_id": plan["study_id"],
        "plan_sha256": plan["seal"]["value"],
        "comparison_kind": plan["comparison_kind"],
        "systems": plan["systems"],
        "benchmark": plan.get("benchmark"),
        "budgets": plan.get("budgets"),
        "environment": plan.get("environment"),
        "primary_endpoint": "hidden-id:SR",
        "counts": counts,
        "outcomes": outcomes,
        "profiles": profiles,
        "gaps": gaps,
        "primary_difference": difference,
        "all_planned_attempts_accounted": not missing,
        "inferential_comparison_ready": bool(
            difference and difference.get("low") is not None and not missing
        ),
        "replicates": replicates,
        "seed": seed,
        "limitations": [
            "Results concern the recorded model, harness, configuration and budget.",
            "Repeated controller evaluations are not independent coding attempts.",
            "Study evidence does not establish industrial validity or release qualification.",
        ],
    }


def compare_study(
    plan_path: Path,
    ledger_path: Path,
    attempt_dirs: list[Path],
    *,
    replicates: int = stats.BOOTSTRAP_REPLICATES,
    seed: int = stats.DEFAULT_SEED,
    ledger_head: str | None = None,
) -> dict:
    """Validate a plan, existing ledger and complete artifact roster before analysis.

    The report names the ledger's chain head and length. A ledger with its last events removed is still a
    valid chain, so ``ledger_head`` lets a reader require the head noted when the study closed.
    """
    from cb_harness.records import (
        AttemptLedger,
        canonical_json,
        evaluation_gaps,
        load_plan,
        validate_run_manifest,
    )

    plan = load_plan(plan_path)
    if not ledger_path.is_file():
        raise ValueError("the preregistered attempt ledger is required")
    ledger = AttemptLedger(plan, ledger_path)
    loaded = []
    manifests = []
    paths = set()
    expected = {s["id"]: s["sha256"] for s in plan["scenarios"]}
    evaluation_conditions = []
    for directory in attempt_dirs:
        resolved = directory.resolve()
        if resolved in paths:
            raise ValueError("duplicate attempt directory")
        paths.add(resolved)
        manifest = json.loads((directory / "attempt.json").read_text())
        status = manifest.get("outcome", {}).get("class")
        validate_run_manifest(manifest, plan, publication=status != "INFRA_ERROR")
        if _sha(directory / "build-receipt.json") != manifest["receipt_sha256"]:
            raise ValueError("build receipt checksum differs")
        manifests.append(manifest)
        results = {}
        if status in ZERO_OUTCOMES or (
            status == "BUDGET_EXHAUSTED" and manifest["submission_sha256"] is None
        ):
            results = _zero_results(
                plan["scenarios"], "NO_SUBMISSION" if status == "BUDGET_EXHAUSTED" else status
            )
        elif status != "INFRA_ERROR":
            evaluation = manifest["evaluation"]
            folder = directory / "eval"
            # load_evidence refuses a results file its manifest does not describe (checksum, success count)
            # and a manifest without its completeness lists. Finalization requires the same; this is the
            # consumer boundary, for attempts sealed by an older finalizer. Compare the digests returned
            # by that parser so the bytes checked here are exactly the bytes it interpreted.
            evidence = stats.load_evidence(
                folder,
                expected_manifest_sha256=evaluation["manifest_sha256"],
                expected_results_sha256=evaluation["results_sha256"],
            )
            gaps = evaluation_gaps(evidence.manifest, plan["benchmark"]["scenario_set_sha256"])
            if gaps:
                raise ValueError(
                    f"evaluation is incomplete, blocked or not on the frozen roster: {', '.join(gaps)}"
                )
            if evidence.manifest.get("submission_sha256") != manifest["submission_sha256"]:
                raise ValueError("evaluation submission identity differs")
            for component, digest in plan["benchmark"]["evaluation_sources"].items():
                actual = evidence.manifest.get("code_identities", {}).get(component, {}).get("source_sha256")
                if actual != digest:
                    raise ValueError("evaluation source identity differs")
            if {sid: row["scenario_sha256"] for sid, row in evidence.results.items()} != expected:
                raise ValueError("evaluation does not exactly cover the registered scenario roster")
            if evidence.manifest.get("scenario_set_sha256") != plan["benchmark"]["scenario_set_sha256"]:
                raise ValueError("evaluation scenario set identity differs from study plan")
            # Finalizer binds these too; repeat at the consumer boundary.
            if evidence.manifest.get("image_digest") != plan["benchmark"]["evaluation_image_digest"]:
                raise ValueError("evaluation image differs from study plan")
            if evidence.manifest.get("limits") != plan["benchmark"]["evaluation_limits"]:
                raise ValueError("evaluation limits differ from study plan")
            if canonical_json(evidence.manifest.get("evaluation_policy")) != canonical_json(
                plan["benchmark"]["evaluation_policy"]
            ):
                raise ValueError("evaluation policy differs from study plan")
            safety = evidence.manifest.get("run_safety", {})
            evaluation_conditions.append(
                {
                    "attempt_id": manifest["attempt_id"],
                    "policy": evidence.manifest["evaluation_policy"],
                    "wall_exhausted": evidence.manifest.get("wall_exhausted", []),
                    "determinism_wall_limited": evidence.manifest.get("determinism_wall_limited", []),
                    "host_dependent": evidence.manifest.get("host_dependent", False),
                }
            )
            for sid, row in evidence.results.items():
                facts = safety.get(sid, {})
                safe = facts.get("safe_complete")
                retained = facts.get("all_runs_safe_complete")
                observed = facts.get("any_observed_s1")
                if any(type(v) is not bool for v in (safe, retained, observed)):
                    raise ValueError("retained-run safety evidence is missing")
                if safe != (retained and not observed):
                    raise ValueError("retained-run safety evidence is inconsistent")
                if sid in evidence.manifest.get("wall_exhausted", []) and safe:
                    raise ValueError("wall exhaustion cannot receive safe-completion credit")
                results[sid] = row | {"_all_runs_safe_complete": safe}
        loaded.append((manifest, results))
    counts = ledger.reconcile(manifests)
    head = ledger.head()  # the snapshot the counts came from
    if ledger_head is not None and ledger_head != head["ledger_head_sha256"]:
        raise ValueError(
            "ledger head differs from the pinned head: the ledger is shorter, longer or another one"
        )
    # Every retry remains in the ledger; only the last terminal run represents
    # its original planned slot. Earlier failure costs remain in total spend.
    selected = {}
    for manifest, results in loaded:
        original = manifest["original_attempt_id"]
        previous = selected.get(original)
        if previous is None or manifest["retry_index"] > previous[0]["retry_index"]:
            selected[original] = (manifest, results)
    report = summarize_study(plan, list(selected.values()), counts, replicates=replicates, seed=seed)
    costs = {}
    for system in (s["id"] for s in plan["systems"]):
        rows = [m for m in manifests if m["system_id"] == system]
        values = [m["telemetry"].get("ledger_spend_micro_usd") for m in rows]
        complete = bool(rows) and all(type(v) is int and v >= 0 for v in values)
        costs[system] = {
            "ledger_debit_micro_usd": sum(values) if complete else None,
            "known_subtotal_micro_usd": sum(v for v in values if type(v) is int and v >= 0),
            "attempt_records": len(rows),
            "complete": complete,
            "basis": "gateway ledger; may include reservations; not a provider invoice",
        }
    report["costs_including_retries"] = costs
    report.update(head)
    report["evaluation_conditions"] = sorted(evaluation_conditions, key=lambda row: row["attempt_id"])
    report["attempt_provenance"] = [
        {
            "attempt_id": m["attempt_id"],
            "system_id": m["system_id"],
            "retry_index": m["retry_index"],
            "outcome": m["outcome"]["class"],
            "timing": m["timing"],
            "telemetry": m["telemetry"],
        }
        for m in sorted(manifests, key=lambda m: (m["system_id"], m["attempt_index"], m["retry_index"]))
    ]
    return report
