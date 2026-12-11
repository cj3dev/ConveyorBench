"""`cb-eval` command line: import | run | stats | compare."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import stats
from .docker_episode import DEFAULT_IMAGE
from .evaluate import DISK_BUDGET_BYTES, EPISODE_DISK_BYTES
from .importer import SubmissionRejected, import_submission

DEV_SECRET = b"conveyorbench-public-dev-controller-2026.1"


def _scenario_paths(items: list[str]) -> list[Path]:
    paths: list[Path] = []
    for item in items:
        path = Path(item)
        if path.is_dir():
            paths.extend(sorted(p for p in path.glob("*.json") if not p.name.endswith(".expect.json")))
        else:
            paths.append(path)
    return paths


def cmd_import(args: argparse.Namespace) -> int:
    try:
        imported = import_submission(args.src, args.dest_root)
    except SubmissionRejected as error:
        print(json.dumps({"rejected": True, "reason": error.reason, "detail": error.detail}), file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "path": str(imported.path),
                "sha256": imported.sha256,
                "files": list(imported.files),
                "name": imported.manifest.get("name"),
                "canonical_tar": str(imported.canonical_tar),
            },
            indent=1,
        )
    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .evaluate import (
        FINAL_RESERVE_BYTES,
        EvaluationOutputError,
        OutputDirectoryNotFresh,
        claim_fresh_output,
        evaluate,
    )

    if args.secret_file:
        from conveyorbench.rng import read_key_file

        try:  # exactly the key bytes, 16 to 64 of them; a final newline is refused, never stripped
            secret = read_key_file(args.secret_file, what="controller-seed secret")
        except (OSError, ValueError) as error:
            print(f"error: --secret-file: {error}", file=sys.stderr)
            return 2
    else:
        if not args.dev:
            print("error: --secret-file is required unless --dev is explicit", file=sys.stderr)
            return 2
        secret = DEV_SECRET
        print(
            "warning: using the PUBLIC dev controller-seed secret (--secret-file for hidden sets)",
            file=sys.stderr,
        )
    out = Path(args.out)
    if args.disk_budget_mb <= 0:
        print("error: --disk-budget-mb must be positive", file=sys.stderr)
        return 2
    if args.disk_budget_mb * 1024 * 1024 < args.workers * EPISODE_DISK_BYTES:
        print(
            f"error: --disk-budget-mb must be at least {args.workers * EPISODE_DISK_BYTES // (1024 * 1024)} "
            "(one round of episodes); a smaller budget would charge every day to the submission",
            file=sys.stderr,
        )
        return 2
    try:
        # Before anything else is created: an old replay or result must never be taken for this run's,
        # and two evaluations must never write into one directory.
        claim_fresh_output(out)
    except OutputDirectoryNotFresh as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"error: cannot prepare the output directory {out}: {error}", file=sys.stderr)
        return 1
    budget = args.disk_budget_mb * 1024 * 1024
    free = shutil.disk_usage(out).free
    if free < budget + FINAL_RESERVE_BYTES:
        # Checked before any controller code runs: with room for the whole budget, output volume can only
        # exhaust the submission's own budget (a scored failure), never the host's disk (an incomplete run).
        print(
            f"error: {free // (1024 * 1024)} MiB free under {out}, but the disk budget is "
            f"{args.disk_budget_mb} MiB; free space or lower --disk-budget-mb",
            file=sys.stderr,
        )
        return 2
    try:
        imported = import_submission(args.submission, out / "import")
    except SubmissionRejected as error:
        print(json.dumps({"rejected": True, "reason": error.reason, "detail": error.detail}), file=sys.stderr)
        return 2
    scenarios = _scenario_paths(args.scenarios)
    if not scenarios:
        print("error: no scenarios", file=sys.stderr)
        return 2
    limits = json.loads(args.limits) if args.limits else None
    try:
        results = evaluate(
            imported,
            scenarios,
            out,
            controller_seed_secret=secret,
            image=args.image,
            limits=limits,
            workers=args.workers,
            determinism_sample=args.determinism_sample,
            hidden=not args.dev,
            disk_budget_bytes=args.disk_budget_mb * 1024 * 1024,
            **({"frozen_set": args.frozen_set} if args.frozen_set else {}),
        )
    except EvaluationOutputError as error:
        # No manifest was committed, so nothing downstream can accept this directory.
        print(f"error: {error}", file=sys.stderr)
        return 1
    manifest = json.loads((out / "manifest.json").read_text())
    summary = {
        "submission_sha256": imported.sha256,
        "controller": manifest["controller"],
        "scenarios": len(results),
        "successes": manifest["successes"],
        "status_counts": manifest["status_counts"],
        "complete": manifest["complete"],
        "incomplete_reasons": manifest["incomplete_reasons"],
        "infrastructure_halt": manifest["infrastructure_halt"],
        "determinism_unchecked": manifest["determinism_unchecked"],
        "publication_blockers": manifest.get("publication_blockers", []),
        "infra_only": manifest["infra_only"],
        "nondeterministic": manifest["nondeterministic"],
        "evaluator_disagreements": manifest["evaluator_disagreements"],
        "flags": sorted({flag for r in results for flag in r["flags"]}),
        "out": str(out),
    }
    print(json.dumps(summary, indent=1))
    return 1 if manifest["evaluator_disagreements"] or not manifest["complete"] else 0


def _load_attempt(path: Path) -> dict[str, dict]:
    return stats.load_attempt(path)


def cmd_stats(args: argparse.Namespace) -> int:
    systems: dict[str, list[dict[str, dict]]] = {}
    evidence = []
    try:
        if args.replicates < 1:
            raise ValueError("replicates must be positive")
        for spec in args.system:
            name, _, paths = spec.partition("=")
            if not name.strip() or not paths or any(not p for p in paths.split(",")):
                raise ValueError("--system expects NAME=dir1,dir2,...")
            if name in systems:
                raise ValueError("duplicate system name")
            loaded = [
                stats.load_evidence(Path(p), allow_unverified=args.allow_unverified) for p in paths.split(",")
            ]
            evidence.extend(loaded)
            systems[name] = [item.results for item in loaded]
        scenario_ids = stats.validate_compatible(evidence, allow_unverified=args.allow_unverified)
        metric = {
            "success": stats.success_metric,
            "fg": stats.fg_metric,
            "safe-completion": stats.safe_completion_metric,
        }[args.metric]
        board = stats.leaderboard(
            systems, scenario_ids, metric=metric, replicates=args.replicates, seed=args.seed
        )
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    # An evaluator manifest establishes controller results, not independent
    # model attempts, a complete preregistered roster or pinned model settings.
    board["evidence_level"] = "unverified" if args.allow_unverified else "controller_evaluations"
    board["model_comparison_ready"] = False
    board["notice"] = (
        "Exploratory controller analysis; model attempts and their complete roster are not verified."
    )
    for summary in board["systems"].values():
        summary["ranks_allowed"] = False
    board["rank_bands"] = {name: {"low": None, "high": None, "ranks_allowed": False} for name in systems}
    board["metric"] = args.metric
    text = json.dumps(board, indent=1, sort_keys=True, allow_nan=False)
    if args.json:
        Path(args.json).write_text(text)
    print(text)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    from .comparison import compare_study

    try:
        if args.replicates < 1:
            raise ValueError("replicates must be positive")
        report = compare_study(
            Path(args.plan),
            Path(args.ledger),
            [Path(p) for p in args.attempt],
            replicates=args.replicates,
            seed=args.seed,
            ledger_head=args.ledger_head,
        )
        text = json.dumps(report, indent=1, sort_keys=True, allow_nan=False)
        if args.json:
            Path(args.json).write_text(text)
    except (ValueError, OSError, TypeError, KeyError, ImportError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cb-eval",
        description="ConveyorBench clean-room evaluator: safe import, Docker evaluation and attempt-level statistics.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_import = sub.add_parser(
        "import",
        help="safely import a submission tar or directory and print its canonical sha256",
        description=(
            "Enumerates the archive before writing anything and rejects it on absolute paths, '..', "
            "links, devices, FIFOs, sockets, name collisions after NFC+casefold, disallowed extensions, "
            "> 5 MiB, > 2000 files, depth > 12, or a missing/invalid SUBMISSION.toml. Regular files are "
            "extracted with O_EXCL|O_NOFOLLOW into dest_root/<sha256>/ and repacked canonically."
        ),
    )
    p_import.add_argument("src", help="submission .tar / .tar.gz or directory")
    p_import.add_argument("dest_root", help="directory that receives <sha256>/ and <sha256>.tar")
    p_import.set_defaults(func=cmd_import)

    p_run = sub.add_parser(
        "run",
        help="import a submission and evaluate it on scenarios in the hardened container",
        description=(
            "Engine in this process, controller alone in Docker (--network none, read-only, cap-drop ALL, "
            "1 CPU, 1 GiB, 64 pids). Writes replays/, timing/, results/, results.json and manifest.json "
            "under --out. Re-runs timeouts once, re-runs a stratified sample for determinism and scores "
            "nondeterministic scenarios as the worse of two runs. --out must not hold an earlier "
            "evaluation (exit 2, nothing written). Exit 1 if evaluation is incomplete, halted on an "
            "infrastructure problem (disk budget, free space, a container that cannot be removed), "
            "its results cannot be written, or the validator disagrees with the engine."
        ),
    )
    p_run.add_argument("--submission", required=True, help="submission tar or directory (imported first)")
    p_run.add_argument("--scenarios", nargs="+", required=True, help="scenario .json files or directories")
    p_run.add_argument("--out", required=True, help="output directory; must not hold an earlier evaluation")
    p_run.add_argument("--image", default=DEFAULT_IMAGE, help=f"controller image (default {DEFAULT_IMAGE})")
    p_run.add_argument(
        "--secret-file",
        help="file holding exactly the controller-seed secret (16 to 64 bytes, no final newline); "
        "required unless --dev"
    )
    p_run.add_argument(
        "--dev", action="store_true", help="public scenarios only; permit the published dev secret"
    )
    p_run.add_argument("--workers", type=int, default=2, help="concurrent episodes (max 2)")
    p_run.add_argument(
        "--determinism-sample", type=int, default=24, help="scenarios re-run for the determinism check"
    )
    p_run.add_argument("--limits", help="JSON overriding controller limits, e.g. '{\"step_ms\": 500}'")
    p_run.add_argument(
        "--frozen-set", help="SCENARIO-HASHES.sha256 roster; required for publication-ready evidence"
    )
    p_run.add_argument(
        "--disk-budget-mb",
        type=int,
        default=DISK_BUDGET_BYTES // (1024 * 1024),
        help="most this evaluation may write under --out, in MiB; it halts as incomplete before exceeding it",
    )
    p_run.set_defaults(func=cmd_run)

    p_stats = sub.add_parser(
        "stats",
        help="exploratory statistics from compatible saved controller evaluations",
        description=(
            "Each attempt is a `run` output directory (or its results.json). k < 5 attempts: provisional mean "
            "and range; 5-9: Student-t; >= 10: percentile bootstrap with scenario resampling shared across "
            "systems, paired mean differences, pass^k and IQM. This command does not verify independent "
            "model attempts or their complete roster, so it cannot establish a model ranking."
        ),
    )
    p_stats.add_argument(
        "--system", action="append", required=True, metavar="NAME=DIR[,DIR...]", help="attempts of one system"
    )
    p_stats.add_argument("--metric", choices=["success", "fg", "safe-completion"], default="success")
    p_stats.add_argument("--replicates", type=int, default=stats.BOOTSTRAP_REPLICATES)
    p_stats.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    p_stats.add_argument("--json", help="also write the leaderboard JSON to this file")
    p_stats.add_argument(
        "--allow-unverified",
        action="store_true",
        help="exploratory legacy files without complete evaluator evidence; never enables model rankings",
    )
    p_stats.set_defaults(func=cmd_stats)

    p_compare = sub.add_parser(
        "compare",
        help="verify a preregistered study and report model or system comparisons",
        description=(
            "Requires the sealed study plan, operator-owned attempt ledger and every registered terminal "
            "attempt, including infrastructure retries. Failed coding attempts score zero; missing attempts "
            "are disclosed and suppress the primary comparison interval. Only the preregistered primary "
            "contrast supports inferential comparison. Keep the source ledger outside agent access."
        ),
    )
    p_compare.add_argument("--plan", required=True, help="sealed StudyPlan JSON")
    p_compare.add_argument("--ledger", required=True, help="existing append-only attempt ledger")
    p_compare.add_argument(
        "--ledger-head",
        metavar="SHA256",
        help="refuse a ledger whose last event is not this one (the report prints ledger_head_sha256)",
    )
    p_compare.add_argument(
        "--attempt",
        action="append",
        default=[],
        metavar="DIR",
        help="directory with attempt.json, build-receipt.json and, for submissions, eval/ artifacts",
    )
    p_compare.add_argument("--replicates", type=int, default=stats.BOOTSTRAP_REPLICATES)
    p_compare.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    p_compare.add_argument("--json", help="also write the verified comparison JSON to this file")
    p_compare.set_defaults(func=cmd_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
