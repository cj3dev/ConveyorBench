"""Local public-development estimate, using the independent streaming scorer."""

from __future__ import annotations

import os
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from conveyorbench.canon import canonical_hash, sha256_hex
from conveyorbench.engine.engine import DEFAULT_LIMITS

from . import main as cli
from .text import safe_text


def _evaluate_one(arguments: tuple[str, str, int]) -> dict:
    scenario, controller, repeat = arguments
    try:
        runs = [cli.episode_summary(scenario, Path(controller), require_score=True) for _ in range(repeat)]
        flags = {flag for r in runs for flag in r.get("flags", [])}
        if len({r.get("fingerprint") for r in runs}) > 1:
            flags.add("nondeterministic")
        # Includes both step and whole-episode thresholds. Production summaries
        # already set this flag; retaining the summary-based check supports older runners.
        for r in runs:
            maximum = r.get("timing_ms", {}).get("max") or 0
            if (
                4 * maximum > DEFAULT_LIMITS["step_ms"]
                or 4 * r.get("elapsed_ms", 0) > DEFAULT_LIMITS["episode_ms"]
            ):
                flags.add("timing_sensitive")
        # A repeat never hides an invalid episode or improves a failed result.
        result = dict(
            min(
                runs,
                key=lambda r: (
                    not bool(r["validator_errors"]) and r.get("score_available", False),
                    r["status"] == "OK" and r["success"] is True,
                    r.get("metrics", {}).get("fg") or 0,
                ),
            )
        )
        result["flags"] = sorted(flags)
        return result
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        ImportError,
        EOFError,
        MemoryError,
    ) as error:
        return {
            "scenario_id": Path(scenario).stem,
            "status": "CLI_ERROR",
            "success": False,
            "metrics": {},
            "failed_objectives": [],
            "validator_errors": [safe_text(error)],
            "flags": [],
        }


def evaluate(args, *, pool_factory=None, scorer_loader=None) -> int:
    (scorer_loader or cli.official_scorer)()
    with tempfile.TemporaryDirectory(prefix="cb-devset-") as temporary:
        scenarios = args.scenarios
        key_id = None
        if scenarios is None:
            from conveyorbench.scenarios.devset import DEV_KEY_ID, write_dev_set

            scenarios = Path(temporary)
            write_dev_set(scenarios)
            key_id = DEV_KEY_ID
        if not scenarios.is_dir():
            raise ValueError(f"scenario directory does not exist: {scenarios}")
        paths = [p for p in sorted(scenarios.glob("*.json")) if not p.name.endswith(".expect.json")]
        if not paths:
            raise ValueError(f"no scenario JSON files in {scenarios}")
        if not args.controller.is_dir():
            raise ValueError(f"controller directory does not exist: {args.controller}")
        manifest = {
            "key_id": key_id,
            "scenarios": [{"path": p.name, "sha256": sha256_hex(p.read_bytes())} for p in paths],
        }
        print("eval-dev: local estimate; official evaluation also confirms timeouts on the reference host.")
        print(f"Public dev key: {key_id}" if key_id else "Scenario set: explicit local override")
        print(f"MANIFEST SHA-256: {canonical_hash(manifest)}")
        repeat = getattr(args, "repeat", 1)
        print(
            f"Determinism: {repeat} run(s) per scenario"
            + ("; use --repeat 2 to compare fingerprints" if repeat == 1 else "")
        )
        jobs = min(args.jobs, 4, os.cpu_count() or 1)
        with (pool_factory or ProcessPoolExecutor)(max_workers=jobs) as pool:
            results = list(
                pool.map(
                    _evaluate_one, [(str(p.resolve()), str(args.controller.resolve()), repeat) for p in paths]
                )
            )
    print("scenario\tstatus\tsuccess\tfg\tfailed objectives\tflags")
    if any(r.get("tmp_isolation") is False for r in results):
        from conveyorbench.runner.local import TMP_ISOLATION_WARNING

        print(TMP_ISOLATION_WARNING)
    successes = 0
    invalid = 0
    for result in results:
        valid = not result["validator_errors"] and result.get("score_available", False)
        success = valid and result["status"] == "OK" and result["success"] is True
        successes += int(success)
        invalid += int(not valid)
        label = "INVALID" if not valid else "PASS" if success else "FAIL"
        print(
            safe_text(result["scenario_id"]) + f"\t{safe_text(result['status'])}\t{label}\t"
            f"{result['metrics'].get('fg', '-')}\t{','.join(result['failed_objectives']) or '-'}\t"
            f"{','.join(result.get('flags', [])) or '-'}"
        )
        for error in result["validator_errors"]:
            print(f"  validator/CLI error: {safe_text(error)}")
        if result.get("scoring_message"):
            print(f"  {safe_text(result['scoring_message'])}")
    print(f"Success rate: {successes}/{len(results)} ({100 * successes / len(results):.2f}%)")
    if invalid:
        print(f"Invalid/unscorable episodes: {invalid}")
        return 2
    return int(successes != len(results))
