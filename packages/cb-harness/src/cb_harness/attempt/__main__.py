"""Foreground operator CLI for sealed attempts. Secrets come only from the environment the
gateway child inherits; nothing here prints or stores them."""

import argparse
import json
import sys
from pathlib import Path

from . import receipt
from .dockerctl import DockerError
from .runner import AttemptConfig, PreflightError, run_attempt


def _request_settings(config):
    """Request knobs a formal plan fixes, in the gateway's observed spelling."""
    declared = config.get("settings", {}) if isinstance(config, dict) else {}
    mapping = {
        "temperature_milli": "temperature_milli",
        "top_p_milli": "top_p_milli",
        "reasoning_effort": "reasoning_effort",
        "thinking_type": "thinking_type",
        "reasoning_budget_tokens": "thinking_budget_tokens",
        "service_tier": "service_tier_requested",
    }
    result = {}
    for plan_name, gateway_name in mapping.items():
        observation = declared.get(plan_name)
        if not isinstance(observation, dict):
            continue
        status = observation.get("status")
        if status == "unknown":
            raise PreflightError(f"formal request setting {plan_name} is unresolved")
        if plan_name == "service_tier" and status == "observed":
            raise PreflightError("formal service_tier cannot be requested through this gateway")
        if status == "observed" and type(observation.get("value")) in (str, int):
            result[gateway_name] = observation["value"]
        elif status in ("not_requested", "unobservable", "not_observable", "not_applicable"):
            result[gateway_name] = "unrequested"
        else:
            raise PreflightError(f"invalid formal request setting {plan_name}")
    return result


def _plan_declared(plan_path, attempt_id, harness_override=None):
    """Read a StudyPlan (records lane format) and derive the declared block and runner settings."""
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    plan_sha256 = receipt.plan_seal_value(plan)
    attempts = {item["id"]: item for item in plan.get("attempts", [])}
    if attempt_id not in attempts:
        raise PreflightError("attempt id is not in the plan")
    system_id = attempts[attempt_id]["system_id"]
    systems = {item["id"]: item for item in plan.get("systems", [])}
    if system_id not in systems:
        raise PreflightError("plan system is missing")
    system = systems[system_id]
    config = system.get("config", {})
    budgets = plan.get("budgets", {})
    settings = {
        "declared": {
            "plan_sha256": plan_sha256,
            "system_id": system_id,
            "system_config_sha256": system.get("config_sha256"),
            "budgets": budgets,
            "benchmark": plan.get("benchmark"),
            "environment": plan.get("environment"),
        },
        "wall_clock_s": budgets.get("wall_clock_s"),
        "grace_s": budgets.get("grace_s"),
        "spend_cap_micro_usd": budgets.get("safety_cap_micro_usd"),
        "max_steps": budgets.get("max_steps"),
        "harness": harness_override or config.get("harness", {}).get("name"),
        "model_requested": config.get("model", {}).get("requested"),
        "upstream": (config.get("provider", {}).get("upstream") or {}).get("value"),
        "image": config.get("agent_image"),
        "image_digest": config.get("agent_image_digest"),
        "request_settings": _request_settings(config),
    }
    environment = plan.get("environment", {})
    if isinstance(environment, dict):
        settings["vcpus"] = environment.get("vcpus")
        settings["memory_bytes"] = environment.get("memory_bytes")
        settings["pids_limit"] = environment.get("pids_limit")
    return settings


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cb_harness.attempt")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run one sealed attempt and write build-receipt.json")
    run.add_argument("--attempt-id", required=True)
    run.add_argument("--out", required=True, help="attempt directory to create (must not exist)")
    run.add_argument("--gateway-config", required=True, help="operator TOML; credentials via key_env names")
    run.add_argument("--plan", help="sealed StudyPlan JSON; declares budgets, system and benchmark")
    run.add_argument("--harness", choices=receipt.HARNESSES)
    run.add_argument("--model", help="public model name in the gateway model map")
    run.add_argument("--upstream")
    run.add_argument("--image", default=None)
    run.add_argument("--wall-clock-s", type=int)
    run.add_argument("--grace-s", type=int)
    run.add_argument("--spend-cap-micro-usd", type=int)
    run.add_argument("--max-output-tokens", type=int, default=4096)
    run.add_argument("--cpus-milli", type=int)
    run.add_argument("--memory-bytes", type=int)
    run.add_argument("--pids-limit", type=int)
    run.add_argument("--harness-option", action="append", default=[], metavar="KEY=VALUE")
    run.add_argument("--docker", default="docker")
    run.add_argument(
        "--allow-ptrace-scope-0",
        action="store_true",
        help="run although kernel.yama.ptrace_scope is 0; the receipt then carries a failed "
        "integrity check and the attempt cannot be published",
    )
    check = sub.add_parser("validate-receipt", help="validate a build-receipt.json and print its sha256")
    check.add_argument("path")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-receipt":
            data = Path(args.path).read_bytes()
            receipt.load_receipt(args.path)
            print(receipt.sha256_hex(data))
            return 0
        settings = {}
        if args.plan:
            settings = _plan_declared(args.plan, args.attempt_id, args.harness)
        harness = args.harness or settings.get("harness")
        model = args.model or settings.get("model_requested")
        upstream = args.upstream or settings.get("upstream")
        if not (harness and model and upstream):
            raise PreflightError("harness, model and upstream are required (from --plan or flags)")
        options = {}
        for item in args.harness_option:
            key, sep, value = item.partition("=")
            if not sep:
                raise PreflightError("harness options are KEY=VALUE")
            options[key] = value
        config = AttemptConfig(
            attempt_id=args.attempt_id,
            harness=harness,
            model_requested=model,
            upstream=upstream,
            gateway_config=args.gateway_config,
            harness_options=options,
            docker=args.docker,
            max_output_tokens=args.max_output_tokens,
            request_settings=settings.get("request_settings"),
            allow_ptrace_scope_0=args.allow_ptrace_scope_0,
        )
        if settings.get("declared"):
            config.declared = settings["declared"]
        if args.image or settings.get("image"):
            config.image = args.image or settings["image"]
        for name, key in (
            ("wall_clock_s", "wall_clock_s"),
            ("grace_s", "grace_s"),
            ("spend_cap_micro_usd", "spend_cap_micro_usd"),
            ("max_steps", "max_steps"),
            ("cpus_milli", None),
            ("memory_bytes", "memory_bytes"),
            ("pids_limit", "pids_limit"),
        ):
            value = getattr(args, name, None)
            if value is None and key is not None:
                value = settings.get(key)
            if value is not None:
                setattr(config, name, value)
        if args.cpus_milli is None and settings.get("vcpus"):
            config.cpus_milli = int(settings["vcpus"]) * 1000
        document = run_attempt(config, args.out)
        print(
            json.dumps(
                {
                    "attempt_id": document["attempt_id"],
                    "outcome": document["outcome"]["class"],
                    "reason": document["outcome"]["reason"],
                    "receipt": str(Path(args.out) / receipt.RECEIPT_NAME),
                }
            )
        )
        return 0 if document["outcome"]["class"] != "INFRA_ERROR" else 3
    except PreflightError as error:
        print(f"cb-attempt: preflight failed: {error}", file=sys.stderr)
        return 2
    except receipt.ReceiptError as error:
        print(f"cb-attempt: receipt invalid: {error}", file=sys.stderr)
        return 2
    except (DockerError, OSError) as error:
        # Infrastructure failure outside the attempt's control; no receipt was written.
        print(
            f"cb-attempt: infrastructure failure: {type(error).__name__}: {str(error)[:200]}", file=sys.stderr
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
