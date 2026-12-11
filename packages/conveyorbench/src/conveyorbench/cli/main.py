"""Stdlib-only developer CLI. Exit 1 means a failed run/check; 2 means bad input."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import stat
import sys
import tempfile
import time
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from conveyorbench.canon import canonical_json
from conveyorbench.engine import load_scenario
from conveyorbench.engine.engine import DEFAULT_LIMITS
from conveyorbench.engine.replay import iter_replay
from conveyorbench.runner import run_episode
from conveyorbench.sdk.submission import copy_submission

from .text import safe_text


class ScoringUnavailable(RuntimeError):
    pass


def official_scorer():
    """Do not silently replace the independent evaluator with engine counts."""
    try:
        return importlib.import_module("cb_validator.score").score_file
    except ModuleNotFoundError as error:
        if error.name not in {"cb_validator", "cb_validator.score"}:
            raise
        raise ScoringUnavailable(
            "official scoring unavailable: cb_validator.score is missing; merge/install Lane V"
        ) from error


def _positive(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return result


def _nonnegative(value: str) -> int:
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return result


def parser() -> argparse.ArgumentParser:
    from .checking import CHECK_DISCLOSURE

    root = argparse.ArgumentParser(prog="cb", description="SortHub developer kit")
    commands = root.add_subparsers(dest="subcommand", required=True)
    disclosure = "Local execution is not a sandbox; controllers have the caller's host file access. Use trusted code only."
    run = commands.add_parser("run", help="run one episode", description=disclosure)
    run.add_argument("scenario", type=Path)
    run.add_argument("--controller", required=True, type=Path)
    run.add_argument("--replay", type=Path)
    run.add_argument("--mode", choices=("subprocess", "inprocess"), default="subprocess")
    run.add_argument("--json", action="store_true")
    evaluate = commands.add_parser(
        "eval-dev", help="local estimate using the official scorer", description=disclosure
    )
    evaluate.add_argument("--controller", required=True, type=Path)
    evaluate.add_argument("--jobs", type=_positive, default=min(2, os.cpu_count() or 1))
    evaluate.add_argument("--scenarios", type=Path, help="override the packaged public dev set")
    evaluate.add_argument(
        "--repeat", type=int, choices=(1, 2), default=1, help="repeat each scenario to check determinism"
    )
    gen = commands.add_parser("gen", help="generate using the public dev key")
    gen.add_argument("--family", required=True, type=str.upper, choices=("NOMINAL", "SURGE", "DISRUPT"))
    gen.add_argument("--index", required=True, type=_nonnegative)
    gen.add_argument("--split", choices=("dev", "hidden-shift"), default="dev")
    gen.add_argument("--param", action="append", default=[], metavar="k=v", nargs="+")
    gen.add_argument("--out", required=True, type=Path)
    render = commands.add_parser("render", help="draw recorded plant state after a tick")
    render.add_argument("replay", type=Path)
    render.add_argument("--tick", required=True, type=_nonnegative)
    render.add_argument("--around")
    render.add_argument("--unverified", action="store_true", help="inspect despite failed integrity checks")
    explain = commands.add_parser("explain", help="explain recorded facts")
    explain.add_argument("replay", type=Path)
    explain.add_argument("--unverified", action="store_true", help="inspect despite failed integrity checks")
    selection = explain.add_mutually_exclusive_group(required=True)
    selection.add_argument("--item", type=_positive)
    selection.add_argument("--violation", type=_nonnegative)
    selection.add_argument("--tick", type=_nonnegative)
    check = commands.add_parser(
        "check",
        help="executes the submission's code for protocol/determinism smoke tests",
        description=CHECK_DISCLOSURE,
    )
    check.add_argument("directory", type=Path)
    view = commands.add_parser("view", help="print viewer instructions")
    view.add_argument("replay", type=Path)
    return root


def timing_summary(values: list[int]) -> dict:
    ordered = sorted(values)
    if not ordered:
        return {"p50": None, "p95": None, "max": None}
    return {
        "p50": ordered[(50 * len(ordered) + 99) // 100 - 1],
        "p95": ordered[(95 * len(ordered) + 99) // 100 - 1],
        "max": ordered[-1],
    }


def episode_summary(
    scenario,
    controller: Path,
    *,
    mode: str = "subprocess",
    replay_path: Path | None = None,
    require_score: bool = False,
) -> dict:
    loaded = load_scenario(scenario)
    try:
        score = official_scorer()
    except ScoringUnavailable as error:
        if require_score:
            raise
        score = None
        scoring_message = str(error)
    with tempfile.TemporaryDirectory(prefix="cb-run-") as temporary:
        path = replay_path or Path(temporary) / "episode.cbr.jsonl.gz"
        # Never reuse an earlier run's output if this invocation fails.
        if replay_path is not None:
            path.unlink(missing_ok=True)
        execution_controller = controller
        if mode == "inprocess":
            execution_controller = copy_submission(controller, Path(temporary) / "submission")
        started_ns = time.monotonic_ns()
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as controller_logs:
            with redirect_stdout(controller_logs), redirect_stderr(controller_logs):
                episode = run_episode(loaded, execution_controller, mode=mode, replay_path=str(path))
            controller_logs.flush()
            controller_logs.seek(0, os.SEEK_END)
            controller_logs.seek(max(0, controller_logs.tell() - 4096))
            local_log_tail = controller_logs.read()
        elapsed_ms = (time.monotonic_ns() - started_ns) // 1_000_000
        result = dict(episode.summary)
        result.update(
            {
                "status": episode.status,
                "scenario_id": loaded.id,
                "success": None,
                "failed_objectives": [],
                "metrics": {},
                "validator_errors": [],
            }
        )
        # The runner establishes the replay before reset, so a reset crash is
        # scored as a failed aborted episode, including every eligible item.
        if score is not None and path.exists():
            scored = score(loaded.raw, path)
            flags = set(result.get("flags", [])) | set(scored.get("flags", []))
            result.update(scored)
            result["validator_errors"] = list(result["validator_errors"])
            for field, engine_value in (
                ("status", episode.status),
                ("fingerprint", episode.summary.get("fingerprint")),
            ):
                result[f"engine_{field}"] = engine_value
                if result.get(field) != engine_value:
                    flags.add("evaluator_disagreement")
                    result["validator_errors"].append(
                        f"engine/validator {field} mismatch: {engine_value!r} != {result.get(field)!r}"
                    )
            result["flags"] = sorted(flags)
        result["score_available"] = score is not None and path.exists()
        if not result["score_available"]:
            result["scoring_message"] = (
                scoring_message
                if score is None
                else "episode produced no replay; official scoring unavailable"
            )
        violations = []
        errors = Counter()
        violation_count = 0
        for record in iter_replay(path) if path.exists() else ():
            if record["type"] == "tick":
                violation_count += len(record["vio"])
                violations.extend(
                    {"tick": record["t"], "code": code, "item": item, "segment": seg}
                    for code, item, seg in record["vio"][: max(0, 20 - len(violations))]
                )
                errors.update(code for _, code, _ in record["act"]["rej"])
        flags = set(result.get("flags", []))
        if (
            any(4 * ms > DEFAULT_LIMITS["step_ms"] for ms in episode.timing)
            or 4 * elapsed_ms > DEFAULT_LIMITS["episode_ms"]
        ):
            flags.add("timing_sensitive")
        result.update(
            {
                "violations": violations[:20],
                "violation_count": violation_count,
                "action_errors": dict(sorted(errors.items())),
                "timing_ms": timing_summary(episode.timing),
                "elapsed_ms": elapsed_ms,
                "tmp_isolation": getattr(episode, "tmp_isolation", False),
                "network_namespace": getattr(episode, "network_namespace", False),
                "execution_policy": "local execution is not a sandbox; trusted code only",
                "flags": sorted(flags),
                "log_tail": (episode.log_tail + local_log_tail)[-4096:],
            }
        )
        return result


def _run(args) -> int:
    result = episode_summary(args.scenario, args.controller, mode=args.mode, replay_path=args.replay)
    if args.mode == "subprocess" and not result["tmp_isolation"]:
        from conveyorbench.runner.local import TMP_ISOLATION_WARNING

        print(TMP_ISOLATION_WARNING, file=sys.stderr)
    if args.json:
        # Result metrics allow floats in the schema; simulation/replay data does not.
        print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False))
    else:
        print(f"Scenario: {result['scenario_id']}\nStatus: {result['status']}")
        if result["score_available"]:
            print("Success: " + ("PASS" if result["success"] else "FAIL"))
            print("Failed objectives: " + (", ".join(result["failed_objectives"]) or "none"))
        else:
            print(result["scoring_message"])
        print("Counts: " + json.dumps(result["counts"], sort_keys=True))
        print("Metrics: " + json.dumps(result["metrics"], sort_keys=True))
        print(f"Violations: {result['violation_count']} (first 20)")
        for violation in result["violations"]:
            print("  tick={tick} item={item} segment={segment} {code}".format(**violation))
        print("Action errors: " + json.dumps(result["action_errors"], sort_keys=True))
        print("Timing ms: " + " ".join(f"{k}={v}" for k, v in result["timing_ms"].items()))
        for error in result["validator_errors"]:
            print(f"Validator error: {error}")
        if result["status"] != "OK" and result["log_tail"]:
            print("Controller log:\n" + result["log_tail"])
    return int(result["status"] != "OK" or result["success"] is False or bool(result["validator_errors"]))


def _gen(args) -> int:
    from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
    from conveyorbench.scenarios.generate import generate

    params = {}
    for group in args.param:
        for pair in group:
            key, separator, value = pair.partition("=")
            if not separator or not key:
                raise ValueError(f"invalid parameter {pair!r}; expected k=integer")
            if key in params:
                raise ValueError(f"duplicate parameter {key!r}")
            params[key] = int(value)
    # `--split hidden-shift` makes a PUBLIC practice day from the shift column (TASK.md section 5).
    # generate() refuses the public key for any hidden split unless the caller says so explicitly.
    scenario = generate(
        args.family,
        key=DEV_KEY,
        key_id=DEV_KEY_ID,
        index=args.index,
        split=args.split,
        params=params,
        public_practice=args.split != "dev",
    )
    args.out.write_bytes(canonical_json(scenario) + b"\n")
    print(f"Generated {scenario['id']}: {args.out}")
    return 0


def _dispatch(args) -> int:
    if args.subcommand == "run":
        return _run(args)
    if args.subcommand == "gen":
        return _gen(args)
    if args.subcommand == "view":
        if not args.replay.is_file():
            raise ValueError(f"replay does not exist: {args.replay}")
        print(
            'Open the ConveyorBench viewer in your browser, choose "Open replay file", and select\n'
            f"{args.replay.resolve()}\n"
            "(or drop that file anywhere on the viewer page). The viewer reads the local replay file."
        )
        return 0
    if args.subcommand in {"render", "explain"}:
        from .reading import verified_replay
        from .replay import explain, render

        with verified_replay(args.replay, unverified=args.unverified) as (records, warning):
            try:
                output = (
                    render(records, args.tick, args.around)
                    if args.subcommand == "render"
                    else explain(records, item=args.item, violation=args.violation, tick=args.tick)
                )
            except (KeyError, IndexError, AttributeError, StopIteration, TypeError) as error:
                raise ValueError(
                    f"replay shape: inconsistent recorded state ({type(error).__name__})"
                ) from error
            if warning:
                print(warning)
            print("Integrity proves consistency, not legality or provenance.")
            print(output)
        return 0
    if args.subcommand == "check":
        from .checking import check_submission

        return check_submission(args.directory)
    from .evaluate import evaluate

    return evaluate(args)


COMMANDS = {"run", "eval-dev", "gen", "render", "explain", "check", "view", "help"}


def _devlog(subcommand: str, exit_code: int) -> None:
    try:
        path = Path(os.environ.get("CB_DEVLOG", "~/.conveyorbench/devlog.jsonl")).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        command = subcommand if subcommand in COMMANDS else "help"
        line = canonical_json({"ts": int(time.time()), "subcommand": command, "exit_code": exit_code})
        fd = os.open(
            path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600
        )
        try:
            metadata = os.fstat(fd)
            if stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1:
                os.write(fd, line + b"\n")
        finally:
            os.close(fd)
    except (OSError, ValueError, RuntimeError):
        pass


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command = arguments[0] if arguments and arguments[0] in COMMANDS else "help"
    code = 2
    try:
        args = parser().parse_args(arguments)
        code = _dispatch(args)
    except SystemExit as error:
        code = int(error.code or 0)
    except (MemoryError, OverflowError) as error:
        print(f"cb: resource limit ({type(error).__name__})", file=sys.stderr)
        code = 2
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        ImportError,
        EOFError,
    ) as error:
        print(f"cb: {safe_text(error)}", file=sys.stderr)
        code = 2
    except KeyboardInterrupt:
        code = 130
    finally:
        _devlog(command, code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
