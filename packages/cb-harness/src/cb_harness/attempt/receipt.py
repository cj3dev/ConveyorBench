"""BuildReceipt `cb-build/0.1`: canonical bytes, typed validation, read and write.

The receipt is observed fact about one attempt. It is not sealed (the run-records lane hashes
the file bytes and seals the run manifest) and never rewritten. Integers only, no secret
values, no host paths, no raw client metadata. See docs/harness/attempt-runner.md.
"""

import hashlib
import json
import os
import re
from pathlib import Path

RECEIPT_VERSION = "cb-build/0.1"
RECEIPT_NAME = "build-receipt.json"
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
ATTEMPT_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
OUTCOMES = ("SUBMITTED", "BUDGET_EXHAUSTED", "NO_SUBMISSION", "AGENT_ERROR", "INFRA_ERROR")
HARNESSES = ("fake-agent", "claude-code", "codex-cli", "opencode")
ARTIFACT_NAMES = (
    "trajectory",
    "harness_stderr",
    "devlog",
    "diff",
    "requests_log",
    "requests_log_backup",
    "requests_suppressed",
    "audit_log",
    "ledger",
    "export_tar",
    "submission_tar",
    "runner_log",
)
TIMING_KEYS = (
    "created_utc_ms",
    "container_start_utc_ms",
    "agent_start_utc_ms",
    "cutoff_utc_ms",
    "agent_end_utc_ms",
    "export_done_utc_ms",
    "receipt_utc_ms",
)


class ReceiptError(ValueError):
    """The receipt does not have the typed `cb-build/0.1` shape."""


def canonical_json(value):
    """The same bytes as cb_harness.records.canonical_json: sorted keys, no spaces, UTF-8, no newline."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def file_sha256(path, *, chunk=1 << 20):
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def not_observed(reason):
    return {"status": "not_observed", "reason": str(reason)[:120]}


def _is_not_observed(value):
    return (
        isinstance(value, dict)
        and set(value) == {"status", "reason"}
        and value["status"] == "not_observed"
        and isinstance(value["reason"], str)
    )


def _check(condition, path):
    if not condition:
        raise ReceiptError(f"invalid receipt field: {path}")


def _int(value, path, *, minimum=0, nullable=False):
    if value is None and nullable:
        return
    _check(type(value) is int and value >= minimum, path)


def _hex64(value, path, *, nullable=False, observed=False):
    if value is None and nullable:
        return
    if observed and _is_not_observed(value):
        return
    _check(isinstance(value, str) and HEX64.fullmatch(value) is not None, path)


def _str(value, path, *, nullable=False, observed=False, maximum=4096):
    if value is None and nullable:
        return
    if observed and _is_not_observed(value):
        return
    _check(isinstance(value, str) and len(value) <= maximum, path)


def _bool(value, path):
    _check(type(value) is bool, path)


def _str_list(value, path, *, maximum=256):
    _check(isinstance(value, list) and len(value) <= maximum and all(isinstance(v, str) for v in value), path)


def _no_floats(value, path):
    if isinstance(value, float):
        raise ReceiptError(f"float in receipt: {path}")
    if isinstance(value, dict):
        for key, child in value.items():
            _check(isinstance(key, str), path)
            _no_floats(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _no_floats(child, f"{path}[{index}]")


def validate_receipt(receipt):
    """Typed shape checks for every field the contract names. Raises ReceiptError."""
    _check(isinstance(receipt, dict), "$")
    _no_floats(receipt, "$")
    expected = {
        "receipt_version",
        "attempt_id",
        "declared",
        "runner",
        "config",
        "config_sha256",
        "env",
        "image",
        "task_pack",
        "prompt",
        "gateway",
        "timing",
        "outcome",
        "submission",
        "artifacts",
        "host",
        "integrity",
    }
    _check(set(receipt) == expected, "$.keys")
    _check(receipt["receipt_version"] == RECEIPT_VERSION, "$.receipt_version")
    _check(
        isinstance(receipt["attempt_id"], str) and ATTEMPT_ID.fullmatch(receipt["attempt_id"]), "$.attempt_id"
    )

    declared = receipt["declared"]
    _check(
        isinstance(declared, dict)
        and set(declared)
        == {"plan_sha256", "system_id", "system_config_sha256", "budgets", "benchmark", "environment"},
        "$.declared",
    )
    _hex64(declared["plan_sha256"], "$.declared.plan_sha256", nullable=True)
    _str(declared["system_id"], "$.declared.system_id", nullable=True, maximum=128)
    _hex64(declared["system_config_sha256"], "$.declared.system_config_sha256", nullable=True)
    for name in ("budgets", "benchmark", "environment"):
        _check(declared[name] is None or isinstance(declared[name], dict), f"$.declared.{name}")

    runner = receipt["runner"]
    _check(
        isinstance(runner, dict) and set(runner) == {"package", "repo_commit", "worktree_dirty"}, "$.runner"
    )
    _check(runner["package"] == "cb_harness.attempt", "$.runner.package")
    _check(
        _is_not_observed(runner["repo_commit"])
        or (isinstance(runner["repo_commit"], str) and HEX40.fullmatch(runner["repo_commit"])),
        "$.runner.repo_commit",
    )
    _check(
        _is_not_observed(runner["worktree_dirty"]) or type(runner["worktree_dirty"]) is bool,
        "$.runner.worktree_dirty",
    )

    config = receipt["config"]
    _check(
        isinstance(config, dict)
        and set(config)
        == {
            "harness",
            "command_line",
            "model_requested",
            "upstream",
            "api_style",
            "wall_clock_s",
            "grace_s",
            "budget_minutes",
            "spend_cap_micro_usd",
            "max_output_tokens",
            "max_steps",
            "rate",
            "cpus_milli",
            "memory_bytes",
            "pids_limit",
            "tmpfs_bytes",
            "disk_bytes",
            "export_max_bytes",
            "log_max_bytes",
            "network",
            "network_policy_sha256",
            "web_tools",
            "sandbox_argv",
            "settings",
        },
        "$.config",
    )
    _check(config["harness"] in HARNESSES, "$.config.harness")
    _str_list(config["command_line"], "$.config.command_line")
    _str(config["model_requested"], "$.config.model_requested", maximum=256)
    _str(config["upstream"], "$.config.upstream", maximum=256)
    _check(config["api_style"] in ("anthropic", "openai"), "$.config.api_style")
    for name in (
        "wall_clock_s",
        "grace_s",
        "budget_minutes",
        "max_output_tokens",
        "cpus_milli",
        "memory_bytes",
        "pids_limit",
    ):
        _int(config[name], f"$.config.{name}", minimum=1)
    _int(config["spend_cap_micro_usd"], "$.config.spend_cap_micro_usd")
    _check(config["budget_minutes"] == config["wall_clock_s"] // 60, "$.config.budget_minutes")
    rate = config["rate"]
    _check(
        isinstance(rate, dict) and set(rate) == {"requests_per_minute", "burst", "max_concurrent"},
        "$.config.rate",
    )
    for name, value in rate.items():
        _int(value, f"$.config.rate.{name}", minimum=1)
    tmpfs = config["tmpfs_bytes"]
    _check(isinstance(tmpfs, dict) and set(tmpfs) == {"/work", "/home/agent", "/tmp"}, "$.config.tmpfs_bytes")
    for name, value in tmpfs.items():
        _int(value, f"$.config.tmpfs_bytes.{name}", minimum=1)
    _check(
        config["disk_bytes"] == sum(tmpfs.values()), "$.config.disk_bytes (must equal the tmpfs capacities)"
    )
    # A step cap is Track A only and never enforced by this runner: null means "not enforced".
    _int(config["max_steps"], "$.config.max_steps", minimum=1, nullable=True)
    _int(config["export_max_bytes"], "$.config.export_max_bytes", minimum=1)
    _int(config["log_max_bytes"], "$.config.log_max_bytes", minimum=1)
    network = config["network"]
    _check(
        network
        == {
            "mode": "none",
            "egress": "gateway",
            "gateway_transport": "unix-socket",
            "relay": "127.0.0.1:8080",
        },
        "$.config.network",
    )
    web = config["web_tools"]
    _check(
        isinstance(web, dict)
        and set(web) == {"disabled_by_flag", "gateway_rejects"}
        and type(web["disabled_by_flag"]) is bool
        and web["gateway_rejects"] is True,
        "$.config.web_tools",
    )
    _str_list(config["sandbox_argv"], "$.config.sandbox_argv")
    _hex64(config["network_policy_sha256"], "$.config.network_policy_sha256")
    _check(
        config["network_policy_sha256"]
        == sha256_hex(canonical_json({"network": config["network"], "sandbox_argv": config["sandbox_argv"]})),
        "$.config.network_policy_sha256 (mismatch)",
    )
    settings = config["settings"]
    _check(
        isinstance(settings, dict)
        and set(settings) == {"temperature_milli", "top_p_milli", "context_window_tokens", "compaction"},
        "$.config.settings",
    )
    for name in ("temperature_milli", "top_p_milli", "context_window_tokens"):
        value = settings[name]
        _check(
            value == "unrequested" or _is_not_observed(value) or (type(value) is int and value >= 0),
            f"$.config.settings.{name}",
        )
    _check(
        settings["compaction"] == "unrequested"
        or _is_not_observed(settings["compaction"])
        or (isinstance(settings["compaction"], str) and len(settings["compaction"]) <= 64),
        "$.config.settings.compaction",
    )
    _hex64(receipt["config_sha256"], "$.config_sha256")
    _check(receipt["config_sha256"] == sha256_hex(canonical_json(config)), "$.config_sha256 (mismatch)")

    env = receipt["env"]
    _check(isinstance(env, dict) and set(env) == {"names", "secret_names", "nonsecret_sha256"}, "$.env")
    _str_list(env["names"], "$.env.names")
    _str_list(env["secret_names"], "$.env.secret_names")
    _check(
        env["names"] == sorted(env["names"]) and set(env["secret_names"]) <= set(env["names"]), "$.env.names"
    )
    _hex64(env["nonsecret_sha256"], "$.env.nonsecret_sha256")

    image = receipt["image"]
    _check(
        isinstance(image, dict)
        and set(image)
        == {
            "reference",
            "id",
            "repo_digests",
            "created",
            "labels",
            "harness_version",
            "harness_binary_sha256",
            "harness_config_sha256",
        },
        "$.image",
    )
    _str(image["reference"], "$.image.reference", maximum=256)
    _check(
        isinstance(image["id"], str)
        and image["id"].startswith("sha256:")
        and HEX64.fullmatch(image["id"][7:]),
        "$.image.id",
    )
    _str_list(image["repo_digests"], "$.image.repo_digests")
    _str(image["created"], "$.image.created", maximum=64)
    _check(
        isinstance(image["labels"], dict)
        and all(
            isinstance(k, str) and k.startswith("org.conveyorbench.") and isinstance(v, str) and len(v) <= 512
            for k, v in image["labels"].items()
        ),
        "$.image.labels",
    )
    _str(image["harness_version"], "$.image.harness_version", observed=True, maximum=256)
    _hex64(image["harness_binary_sha256"], "$.image.harness_binary_sha256", observed=True)
    _hex64(image["harness_config_sha256"], "$.image.harness_config_sha256")

    pack = receipt["task_pack"]
    _check(
        isinstance(pack, dict)
        and set(pack)
        == {
            "sha256",
            "template_sha256",
            "files",
            "bytes",
            "dev_set_manifest_sha256",
            "canary_sha256",
            "verified_in_image",
        },
        "$.task_pack",
    )
    for name in ("sha256", "template_sha256", "dev_set_manifest_sha256", "canary_sha256"):
        _hex64(pack[name], f"$.task_pack.{name}")
    _int(pack["files"], "$.task_pack.files", minimum=1)
    _int(pack["bytes"], "$.task_pack.bytes", minimum=1)
    _bool(pack["verified_in_image"], "$.task_pack.verified_in_image")

    prompt = receipt["prompt"]
    _check(isinstance(prompt, dict) and set(prompt) == {"text", "sha256", "instruction_files"}, "$.prompt")
    _str(prompt["text"], "$.prompt.text", maximum=16384)
    _hex64(prompt["sha256"], "$.prompt.sha256")
    _check(prompt["sha256"] == sha256_hex(prompt["text"].encode("utf-8")), "$.prompt.sha256 (mismatch)")
    _check(
        isinstance(prompt["instruction_files"], dict)
        and all(
            isinstance(k, str) and HEX64.fullmatch(str(v)) for k, v in prompt["instruction_files"].items()
        ),
        "$.prompt.instruction_files",
    )

    gateway = receipt["gateway"]
    _check(
        isinstance(gateway, dict)
        and set(gateway)
        == {
            "config_sha256",
            "provider_name",
            "endpoint",
            "listen",
            "token_digest",
            "token_expires_at",
            "revoked_utc_ms",
            "ledger_sha256",
            "ledger_spend_micro_usd",
            "requests_log_sha256",
            "audit_log_sha256",
            "attempt_end_utc_ms",
            "cancelled_at_shutdown",
            "summary",
            "summary_sha256",
            "throttle_ms",
            "throttle_fraction_permille",
            "model_upstream_reported",
        },
        "$.gateway",
    )
    _hex64(gateway["config_sha256"], "$.gateway.config_sha256")
    _str(gateway["provider_name"], "$.gateway.provider_name", observed=True, maximum=64)
    _str(gateway["endpoint"], "$.gateway.endpoint", maximum=512)
    _check(gateway["endpoint"].startswith(("https://", "http://")), "$.gateway.endpoint (scheme)")
    _check(gateway["listen"] == "unix", "$.gateway.listen")
    _hex64(gateway["token_digest"], "$.gateway.token_digest")
    _int(gateway["token_expires_at"], "$.gateway.token_expires_at", minimum=1)
    _int(gateway["revoked_utc_ms"], "$.gateway.revoked_utc_ms", nullable=True)
    _hex64(gateway["ledger_sha256"], "$.gateway.ledger_sha256")
    _int(gateway["ledger_spend_micro_usd"], "$.gateway.ledger_spend_micro_usd")
    _hex64(gateway["requests_log_sha256"], "$.gateway.requests_log_sha256", nullable=True)
    _hex64(gateway["audit_log_sha256"], "$.gateway.audit_log_sha256", nullable=True)
    _int(gateway["attempt_end_utc_ms"], "$.gateway.attempt_end_utc_ms", minimum=1)
    _int(gateway["cancelled_at_shutdown"], "$.gateway.cancelled_at_shutdown")
    _check(gateway["summary"] is None or isinstance(gateway["summary"], dict), "$.gateway.summary")
    _hex64(gateway["summary_sha256"], "$.gateway.summary_sha256", nullable=True)
    _check(
        (gateway["summary"] is None) == (gateway["summary_sha256"] is None)
        and (
            gateway["summary"] is None
            or gateway["summary_sha256"] == sha256_hex(canonical_json(gateway["summary"]))
        ),
        "$.gateway.summary_sha256 (mismatch)",
    )
    _int(gateway["throttle_ms"], "$.gateway.throttle_ms")
    _int(gateway["throttle_fraction_permille"], "$.gateway.throttle_fraction_permille")
    _check(
        gateway["throttle_fraction_permille"]
        == gateway["throttle_ms"] * 1000 // (config["wall_clock_s"] * 1000),
        "$.gateway.throttle_fraction_permille (reporting only; classification uses throttle_ms exactly)",
    )
    _str_list(gateway["model_upstream_reported"], "$.gateway.model_upstream_reported", maximum=64)

    timing = receipt["timing"]
    _check(isinstance(timing, dict) and set(timing) == set(TIMING_KEYS), "$.timing")
    for name in TIMING_KEYS:
        _int(
            timing[name],
            f"$.timing.{name}",
            minimum=1,
            nullable=name != "created_utc_ms" and name != "receipt_utc_ms",
        )

    outcome = receipt["outcome"]
    _check(
        isinstance(outcome, dict)
        and set(outcome)
        == {
            "class",
            "reason",
            "harness_exit_code",
            "container_exit_code",
            "oom_killed",
            "killed_by_runner",
            "cutoff_reached",
            "infra_signals",
            "cb_check",
        },
        "$.outcome",
    )
    _check(outcome["class"] in OUTCOMES, "$.outcome.class")
    _str(outcome["reason"], "$.outcome.reason", maximum=120)
    _check(re.fullmatch(r"[a-z0-9_:.-]+", outcome["reason"]) is not None, "$.outcome.reason (charset)")
    _check(
        outcome["harness_exit_code"] is None or type(outcome["harness_exit_code"]) is int,
        "$.outcome.harness_exit_code",
    )
    _check(
        outcome["container_exit_code"] is None or type(outcome["container_exit_code"]) is int,
        "$.outcome.container_exit_code",
    )
    for name in ("oom_killed", "killed_by_runner", "cutoff_reached"):
        _bool(outcome[name], f"$.outcome.{name}")
    _str_list(outcome["infra_signals"], "$.outcome.infra_signals", maximum=32)
    _check(
        (outcome["class"] == "INFRA_ERROR") == bool(outcome["infra_signals"]),
        "$.outcome.infra_signals (class)",
    )
    check = outcome["cb_check"]
    _check(
        isinstance(check, dict) and set(check) == {"ran", "exit_code", "output_sha256"}, "$.outcome.cb_check"
    )
    _bool(check["ran"], "$.outcome.cb_check.ran")
    _check(check["exit_code"] is None or type(check["exit_code"]) is int, "$.outcome.cb_check.exit_code")
    _hex64(check["output_sha256"], "$.outcome.cb_check.output_sha256", nullable=True)

    submission = receipt["submission"]
    _check(
        isinstance(submission, dict)
        and set(submission) == {"present", "sha256", "files", "bytes", "rejection", "export_tar_sha256"},
        "$.submission",
    )
    _bool(submission["present"], "$.submission.present")
    _hex64(submission["sha256"], "$.submission.sha256", nullable=True)
    _int(submission["files"], "$.submission.files")
    _int(submission["bytes"], "$.submission.bytes")
    _str(submission["rejection"], "$.submission.rejection", nullable=True, maximum=120)
    _hex64(submission["export_tar_sha256"], "$.submission.export_tar_sha256", nullable=True)

    artifacts = receipt["artifacts"]
    _check(isinstance(artifacts, dict) and set(artifacts) <= set(ARTIFACT_NAMES), "$.artifacts")
    for name, item in artifacts.items():
        _check(
            isinstance(item, dict) and set(item) == {"path", "sha256", "bytes", "truncated"},
            f"$.artifacts.{name}",
        )
        _str(item["path"], f"$.artifacts.{name}.path", maximum=256)
        _check(
            not item["path"].startswith("/") and ".." not in item["path"].split("/"),
            f"$.artifacts.{name}.path",
        )
        _hex64(item["sha256"], f"$.artifacts.{name}.sha256")
        _int(item["bytes"], f"$.artifacts.{name}.bytes")
        _bool(item["truncated"], f"$.artifacts.{name}.truncated")

    host = receipt["host"]
    _check(
        isinstance(host, dict)
        and set(host) == {"docker_server_version", "runtime", "kernel", "cpu_model", "vcpus", "ptrace_scope"},
        "$.host",
    )
    for name in ("docker_server_version", "runtime", "kernel"):
        _str(host[name], f"$.host.{name}", maximum=256)
    _str(host["cpu_model"], "$.host.cpu_model", observed=True, maximum=256)
    _int(host["vcpus"], "$.host.vcpus", minimum=1)
    # kernel.yama.ptrace_scope as preflight read it; below 1 the sandbox's processes can trace
    # each other and the attempt carries a failed `host_ptrace_scope_restricted` check.
    _check(
        _is_not_observed(host["ptrace_scope"])
        or (type(host["ptrace_scope"]) is int and 0 <= host["ptrace_scope"] <= 3),
        "$.host.ptrace_scope",
    )

    integrity = receipt["integrity"]
    _check(isinstance(integrity, dict) and set(integrity) == {"all_ok", "checks"}, "$.integrity")
    _bool(integrity["all_ok"], "$.integrity.all_ok")
    checks = integrity["checks"]
    _check(isinstance(checks, list) and len(checks) <= 64, "$.integrity.checks")
    for index, item in enumerate(checks):
        _check(
            isinstance(item, dict) and set(item) == {"name", "ok", "detail"}, f"$.integrity.checks[{index}]"
        )
        _str(item["name"], f"$.integrity.checks[{index}].name", maximum=64)
        _bool(item["ok"], f"$.integrity.checks[{index}].ok")
        _str(item["detail"], f"$.integrity.checks[{index}].detail", maximum=256)
    _check(integrity["all_ok"] == all(item["ok"] for item in checks), "$.integrity.all_ok (mismatch)")


def write_receipt(path, receipt):
    """Validate, write the canonical bytes (no trailing newline) and return their sha256."""
    validate_receipt(receipt)
    data = canonical_json(receipt)
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return sha256_hex(data)


def load_receipt(path, *, max_bytes=8 * 1024 * 1024):
    """Read and validate a receipt; raises ReceiptError for any shape or size problem."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ReceiptError("receipt too large")
    try:
        receipt = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise ReceiptError("receipt is not valid JSON") from error
    validate_receipt(receipt)
    if canonical_json(receipt) != data:
        raise ReceiptError("receipt bytes are not canonical")
    return receipt


def plan_seal_value(plan):
    """The plan identity records expects: plan.seal.value, or the canonical hash of the body."""
    if not isinstance(plan, dict):
        raise ReceiptError("plan must be a JSON object")
    seal = plan.get("seal")
    body = {k: v for k, v in plan.items() if k != "seal"}
    computed = sha256_hex(canonical_json(body))
    if isinstance(seal, dict) and isinstance(seal.get("value"), str):
        if seal["value"] != computed:
            raise ReceiptError("plan seal does not match its canonical body")
        return seal["value"]
    return computed
