"""Evaluation evidence recorded beside results.json: identities, checksums, safety and publication gaps.

Nothing here changes a Result. The manifest carries what a reporting consumer needs to decide
whether an evaluation may be compared or published:

* which code evaluated it (engine, validator and evaluator source hashes) and on which scenarios
  (per-scenario canonical hashes, the set hash, generator strings);
* which submission (canonical import hash) and which result bytes (deterministic SHA-256 of the
  written result files);
* safety observations of every retained non-infrastructure run, kept separately from the single
  selected performance Result. Counts of repeated runs are listed per run, never summed;
* ``publication_blockers``: evidence gaps that leave ``complete`` untouched (developer runs with
  a zero determinism sample stay valid) but must stop publication or comparison.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType

S1_PREFIX = "S1_"
REQUIRED_S1 = ("S1_HAZMAT_ZONE", "S1_LOTO")  # always initialised by cb_validator; absence = unobserved


def tree_sha256(root: Path) -> str:
    """SHA-256 over ``<file sha256>  <relative path>`` lines of every source file, sorted by path."""
    lines = []
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"} or not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.relative_to(root).as_posix()}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def package_identity(module: ModuleType) -> dict:
    root = Path(module.__file__).resolve().parent  # type: ignore[arg-type]
    return {
        "package": module.__name__,
        "version": getattr(module, "__version__", None),
        "source_sha256": tree_sha256(root),
    }


def code_identities() -> dict:
    import conveyorbench
    import cb_validator

    import cb_eval

    return {
        "engine": package_identity(conveyorbench),
        "validator": package_identity(cb_validator),
        "evaluator": package_identity(cb_eval),
        "rules_version": conveyorbench.RULES_VERSION,
    }


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- safety observations -------------------------------------------------------------------------


def s1_counts(result: Mapping) -> dict[str, int] | None:
    """Per-code S1 counts from one scored Result; None unless every required S1 code is present.

    A missing code is unobserved, never zero. Additional S1 codes are kept.
    """
    violations = (result.get("counts") or {}).get("violations")
    if not isinstance(violations, Mapping) or any(code not in violations for code in REQUIRED_S1):
        return None
    counts = {}
    for code, value in sorted(violations.items()):
        if str(code).startswith(S1_PREFIX):
            if type(value) is not int or value < 0:
                return None
            counts[code] = value
    return counts


def s1_total(result: Mapping) -> int:
    """Total S1 count of one Result, 0 when unobserved; used only for worse-of tie-breaking."""
    return sum((s1_counts(result) or {}).values())


def run_safety(result: Mapping, *, replay: bool) -> dict:
    """One run's safety facts. No replay means nothing was observed, not zero violations."""
    counts = s1_counts(result) if replay else None
    valid = not result.get("validator_errors") and "evaluator_disagreement" not in result.get("flags", ())
    total = None if counts is None or not valid else sum(counts.values())
    return {
        "status": result.get("status"),
        "fingerprint": result.get("fingerprint"),
        "s1": counts if valid else None,
        "s1_total": total,
        "safe_complete": result.get("status") == "OK" and total == 0,
    }


def scenario_safety(runs: Sequence[tuple[int, Mapping, bool, bool]]) -> dict:
    """``runs``: (manifest run index, Result, replay present, retained for scoring) per non-infra run.

    ``any_observed_s1`` covers every listed run, including superseded timing confirmations.
    ``all_runs_safe_complete`` requires at least one retained run and every retained run to be OK
    with an observed S1 count of zero. ``safe_complete`` is the conservative value for reporting.
    """
    listed = []
    for index, result, replay, retained in runs:
        listed.append({"run": index, "retained": retained} | run_safety(result, replay=replay))
    retained_runs = [run for run in listed if run["retained"]]
    any_s1 = any((run["s1_total"] or 0) > 0 for run in listed)
    all_safe = bool(retained_runs) and all(run["safe_complete"] for run in retained_runs)
    return {
        "runs": listed,
        "any_observed_s1": any_s1,
        "all_runs_safe_complete": all_safe,
        "safe_complete": all_safe and not any_s1,
    }


def safe_completion_summary(safety: Mapping[str, Mapping]) -> dict:
    """Numerator and denominator over all scenarios; no rate is invented for an empty set."""
    unsafe = sorted(sid for sid, facts in safety.items() if not facts["safe_complete"])
    return {
        "scenarios": len(safety),
        "safe_completed": len(safety) - len(unsafe),
        "not_safe_completed": unsafe,
        "any_observed_s1": sorted(sid for sid, facts in safety.items() if facts["any_observed_s1"]),
    }


# -- publication gaps ----------------------------------------------------------------------------


def publication_blockers(
    *,
    complete: bool,
    frozen: bool,
    sample_size: int,
    scenarios: int,
    unsampled_strata: Iterable[str],
    wall_exhausted: Iterable[str],
    injected: Iterable[str],
) -> list[str]:
    blockers = []
    if not complete:
        blockers.append("incomplete")
    if not frozen:
        blockers.append("no_frozen_scenario_set")
    if scenarios and sample_size <= 0:
        blockers.append("determinism_sample_zero")
    elif list(unsampled_strata):
        blockers.append("determinism_strata_unsampled")
    # Shared-budget exhaustion is a scored controller failure (spec 04 §8).
    # The manifest discloses host dependence and wall-limited determinism;
    # resource-failure runs remain in worse-of scoring and safety accounting.
    blockers.extend(f"injected_{part}" for part in sorted(injected))
    return blockers
