"""Canonical study/attempt records. Hash seals are commitments, not signatures.

Runtime validation reads the single canonical schema in schemas/. The operator
must protect the preregistered plan and append-only ledger independently; an
operator able to replace both can fabricate a different internally valid study.
No engine, gateway, evaluator or third-party imports are needed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

MAX_INT = 9007199254740991
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024
# The runner stops the agent at wall_clock_s and stamps agent_end after revoking the token and freezing the
# container. This is the allowance for that host-side stop-and-stamp latency, on top of wall_clock_s + grace_s.
BUDGET_STAMP_SLACK_MS = 30_000
BUDGET_ISSUE = "budget:exceeded"
# Evaluator manifest keys that mean "evidence is missing or blocked". An evaluation is complete only when every
# one is present and exactly []. An absent key is not "nothing to report".
EVALUATION_COMPLETENESS_KEYS = ("publication_blockers", "incomplete_reasons", "evaluator_disagreements",
                                "infra_only", "determinism_unchecked")


class RecordError(ValueError):
    """Malformed, unbound or incomplete evidence."""


def canonical_json(value: Any) -> bytes:
    """UTF-8, sorted keys, compact JSON; reject floats (even 1.0) and non-JSON types."""
    def check(item, depth=0):
        if depth > 64:
            raise RecordError("JSON nesting exceeds 64 levels")
        if item is None or type(item) is bool:
            return
        if type(item) is int:
            if abs(item) > MAX_INT:
                raise RecordError("integer outside interoperable safe range")
        elif type(item) is str:
            try:
                item.encode("utf-8")
            except UnicodeError as exc:
                raise RecordError("invalid Unicode string") from exc
        elif type(item) is list:
            for child in item:
                check(child, depth + 1)
        elif type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise RecordError("JSON object keys must be strings")
                check(key, depth + 1)
                check(child, depth + 1)
        else:
            raise RecordError(f"noncanonical JSON type: {type(item).__name__}")
    check(value)
    result = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                        allow_nan=False).encode("utf-8")
    if len(result) > MAX_DOCUMENT_BYTES:
        raise RecordError("document exceeds 16 MiB")
    return result


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RecordError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_number(value):
    raise RecordError(f"noninteger JSON number: {value}")


def _loads(data, *, integer_only=True):
    if len(data) > MAX_DOCUMENT_BYTES:
        raise RecordError("document exceeds 16 MiB")
    try:
        options = {"object_pairs_hook": _pairs, "parse_constant": _reject_number}
        if integer_only:
            options["parse_float"] = _reject_number
        result = json.loads(data, **options)
        if integer_only:
            canonical_json(result)
        else:
            def finite(item):
                if type(item) is float and not math.isfinite(item):
                    raise RecordError("nonfinite evaluation number")
                if type(item) is dict:
                    for value in item.values():
                        finite(value)
                elif type(item) is list:
                    for value in item:
                        finite(value)
            finite(result)
        return result
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RecordError(f"invalid JSON: {exc}") from exc


def load_document(path):
    """Read strict JSON; use validate_plan/validate_run_manifest for semantics."""
    with Path(path).open("rb") as stream:
        return _loads(stream.read(MAX_DOCUMENT_BYTES + 1))


def _hash(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def seal_document(document):
    if type(document) is not dict:
        raise RecordError("sealed document must be an object")
    canonical_json(document)
    body = {key: copy.deepcopy(value) for key, value in document.items() if key != "seal"}
    return body | {"seal": {"algorithm": "sha256-canonical-json", "value": _hash(body)}}


def verify_seal(document):
    if type(document) is not dict:
        raise RecordError("sealed document must be an object")
    canonical_json(document)
    seal = document.get("seal")
    if (type(seal) is not dict or set(seal) != {"algorithm", "value"}
            or seal["algorithm"] != "sha256-canonical-json"
            or type(seal["value"]) is not str or re.fullmatch("[0-9a-f]{64}", seal["value"]) is None):
        raise RecordError("missing or malformed seal")
    return seal == seal_document(document)["seal"]


def _require_seal(document):
    if not verify_seal(document):
        raise RecordError("seal mismatch")


@lru_cache(maxsize=1)
def _schema():
    # No second, manually maintained runtime field contract. Fail closed when
    # deployed without the repository schema, rather than skipping validation.
    path = Path(__file__).resolve().parents[4] / "schemas/conveyorbench-0.1.schema.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RecordError("canonical schema unavailable; retain repository layout") from exc


def _validate(value, rule, schema, path="$", depth=0):
    """Small fail-closed interpreter for the keywords used by our record defs."""
    if depth > 100:
        raise RecordError("schema nesting limit")
    known = {"$ref", "type", "properties", "required", "additionalProperties", "propertyNames",
             "items", "minItems", "maxItems", "minProperties", "maxProperties", "minimum", "maximum",
             "pattern", "minLength", "maxLength", "const", "enum", "anyOf", "oneOf", "description", "title"}
    if set(rule) - known:
        raise RecordError(f"unsupported record schema keywords: {set(rule) - known}")
    if "$ref" in rule:
        prefix = "#/$defs/"
        if not rule["$ref"].startswith(prefix):
            raise RecordError("external schema reference forbidden")
        _validate(value, schema["$defs"][rule["$ref"][len(prefix):]], schema, path, depth + 1)
    for keyword in ("anyOf", "oneOf"):
        if keyword in rule:
            matches = 0
            for choice in rule[keyword]:
                try:
                    _validate(value, choice, schema, path, depth + 1)
                    matches += 1
                except RecordError:
                    pass
            if matches == 0 or (keyword == "oneOf" and matches != 1):
                raise RecordError(f"{path}: invalid {keyword} value")
    kinds = {"null": type(None), "boolean": bool, "integer": int, "string": str, "array": list, "object": dict}
    if "type" in rule:
        types = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
        if type(value) not in [kinds[t] for t in types]:
            raise RecordError(f"{path}: expected {types}")
    if "const" in rule and canonical_json(value) != canonical_json(rule["const"]):
        raise RecordError(f"{path}: unexpected constant")
    if "enum" in rule and not any(canonical_json(value) == canonical_json(v) for v in rule["enum"]):
        raise RecordError(f"{path}: unexpected enum")
    if type(value) is int:
        if value < rule.get("minimum", -MAX_INT) or value > rule.get("maximum", MAX_INT):
            raise RecordError(f"{path}: integer out of range")
    elif type(value) is str:
        if len(value) < rule.get("minLength", 0) or len(value) > rule.get("maxLength", MAX_DOCUMENT_BYTES):
            raise RecordError(f"{path}: string length out of range")
        if "pattern" in rule and re.fullmatch(rule["pattern"], value) is None:
            raise RecordError(f"{path}: invalid string format")
    elif type(value) is list:
        if len(value) < rule.get("minItems", 0) or len(value) > rule.get("maxItems", MAX_INT):
            raise RecordError(f"{path}: array length out of range")
        if "items" in rule:
            for i, item in enumerate(value):
                _validate(item, rule["items"], schema, f"{path}[{i}]", depth + 1)
    elif type(value) is dict:
        if len(value) < rule.get("minProperties", 0) or len(value) > rule.get("maxProperties", MAX_INT):
            raise RecordError(f"{path}: object length out of range")
        for key in rule.get("required", []):
            if key not in value:
                raise RecordError(f"{path}: missing {key}")
        for key, item in value.items():
            if "propertyNames" in rule:
                _validate(key, rule["propertyNames"], schema, path, depth + 1)
            subrule = rule.get("properties", {}).get(key, rule.get("additionalProperties", {}))
            if subrule is False:
                raise RecordError(f"{path}: unexpected field {key}")
            if subrule is not True:
                _validate(item, subrule, schema, f"{path}.{key}", depth + 1)


def _definition(value, name):
    canonical_json(value)
    schema = _schema()
    _validate(value, schema["$defs"][name], schema)


def system_config_sha256(config):
    _definition(config, "StudySystemConfig")
    return _hash(config)


def planned_order(plan):
    """Index blocks, sorted system ids rotated left by index-1; no RNG or wall clock."""
    systems = sorted(system["id"] for system in plan["systems"])
    slots = {(a["system_id"], a["index"]): a["id"] for a in plan["attempts"]}
    result = []
    for index in sorted({a["index"] for a in plan["attempts"]}):
        offset = (index - 1) % len(systems)
        for system in systems[offset:] + systems[:offset]:
            if (system, index) in slots:
                result.append(slots[system, index])
    return result


def _unique(values, message):
    if len(set(values)) != len(values):
        raise RecordError(message)


def scenario_set_sha256(scenarios):
    """Release commitment: SHA-256 of sorted '<id>  <sha256>\n' UTF-8 rows."""
    if type(scenarios) is not list or not scenarios:
        raise RecordError("scenario roster must be a nonempty list")
    for scenario in scenarios:
        _definition(scenario, "StudyScenario")
    _unique([scenario["id"] for scenario in scenarios], "duplicate scenario id")
    rows = "".join(f"{scenario['id']}  {scenario['sha256']}\n"
                   for scenario in sorted(scenarios, key=lambda item: item["id"]))
    return hashlib.sha256(rows.encode("utf-8")).hexdigest()


def validate_plan(plan):
    _require_seal(plan)
    _definition(plan, "StudyPlan")
    systems = {s["id"]: s for s in plan["systems"]}
    _unique([s["id"] for s in plan["systems"]], "duplicate system id")
    _unique([s["config_sha256"] for s in plan["systems"]], "duplicate configuration under different labels")
    for system in systems.values():
        config = system["config"]
        if system["config_sha256"] != system_config_sha256(config):
            raise RecordError("system config hash mismatch")
        prompt = config["prompts"]["opening"]
        if hashlib.sha256(prompt["text"].encode()).hexdigest() != prompt["sha256"]:
            raise RecordError("opening prompt hash mismatch")
        native = config["prompts"]["system"]
        native_hash = config["prompts"]["system_sha256"]
        if native["status"] == "observed":
            if type(native["value"]) is not str or hashlib.sha256(native["value"].encode()).hexdigest() != native_hash:
                raise RecordError("system prompt hash mismatch")
        elif native_hash is not None:
            raise RecordError("unobserved system prompt cannot have an asserted hash")
        if config["track"] == "A" and native["status"] != "observed":
            raise RecordError("Track A requires its harness system prompt")
        if config["track"] == "A" and type(config["harness"]["config_sha256"]) is not str:
            raise RecordError("Track A requires an observed harness configuration hash")
        if not config["lockfiles"] or not plan["benchmark"]["evaluation_lockfiles"]:
            raise RecordError("image lockfile identities required")
        if not config["tools"]["web_disabled"]:
            raise RecordError("web tools must be disabled")
        if config["track"] == "B" and any(config["tools"][k] for k in
                                          ("mcp_servers", "plugins", "skills", "hooks", "subagents")):
            raise RecordError("Track B customisation is outside the v0.1 contract")
    contrast = plan["primary_contrast"]
    if contrast is not None and (len(set(contrast)) != 2 or any(s not in systems for s in contrast)):
        raise RecordError("primary contrast must name two distinct registered systems")
    configs = [s["config"] for s in systems.values()]
    if len({c["track"] for c in configs}) != 1:
        raise RecordError("tracks require separate studies")
    for config in configs[1:]:
        for key in ("agent_image_digest", "lockfiles"):
            if config[key] != configs[0][key]:
                raise RecordError(f"systems must share {key}")
        if config["prompts"]["opening"] != configs[0]["prompts"]["opening"]:
            raise RecordError("systems must share opening prompt")
    if plan["comparison_kind"] == "model":
        for config in configs:
            if config["track"] != "A":
                raise RecordError("model comparison requires Track A")
            for key in ("harness", "tools", "prompts"):
                if config[key] != configs[0][key]:
                    raise RecordError(f"model comparison must hold {key} fixed")
    if plan["benchmark"]["scenario_set_sha256"] != scenario_set_sha256(plan["scenarios"]):
        raise RecordError("scenario set commitment differs from canonical roster")
    if (any(s["split"] in ("hidden-id", "hidden-shift") for s in plan["scenarios"])
            and plan["benchmark"]["evaluation_policy"]["hidden"] is not True):
        raise RecordError("hidden scenario rosters require hidden evaluation policy")
    if not any(s["split"] == "hidden-id" for s in plan["scenarios"]):
        raise RecordError("primary endpoint requires hidden-id scenarios")
    attempts = plan["attempts"]
    _unique([a["id"] for a in attempts], "duplicate original attempt id")
    _unique([(a["system_id"], a["index"]) for a in attempts], "duplicate original attempt slot")
    if any(a["system_id"] not in systems for a in attempts):
        raise RecordError("attempt references unknown system")
    for system in systems:
        indices = sorted(a["index"] for a in attempts if a["system_id"] == system)
        if not indices or indices != list(range(1, len(indices) + 1)):
            raise RecordError("attempt indices must be contiguous from one for every system")
    if plan["planned_order"] != planned_order(plan):
        raise RecordError("planned order is not the deterministic interleaved order")


def load_plan(path):
    plan = load_document(path)
    validate_plan(plan)
    return plan


def _validate_telemetry(telemetry):
    _definition(telemetry, "RunTelemetry")
    reasons = telemetry["unknown_reasons"]
    for key, value in telemetry.items():
        if value is None and not reasons.get(key):
            raise RecordError(f"unknown telemetry {key} requires an explicit reason")
    groups = telemetry["configurations"]
    for group in groups:
        if sum(group["cost_bases"].values()) != group["requests"]:
            raise RecordError("cost basis counts do not account for every request")
        for a, b in (("cost_known_requests", "cost_unknown_requests"),
                     ("usage_complete_requests", "usage_incomplete_requests"),
                     ("reasoning_reported_requests", "reasoning_unreported_requests")):
            if group[a] + group[b] != group["requests"]:
                raise RecordError("configuration request counts disagree")
        if group["cost_complete"] != (group["cost_unknown_requests"] == 0):
            raise RecordError("configuration cost completeness disagrees")
        expected = group["cost_known_subtotal_micro_usd"] if group["cost_complete"] else None
        if group["cost_micro_usd"] != expected:
            raise RecordError("configuration cost total is partial or inconsistent")
        if group["reasoning_complete"] != (group["reasoning_unreported_requests"] == 0):
            raise RecordError("configuration reasoning completeness disagrees")
        expected = group["reasoning_tokens_observed_subtotal"] if group["reasoning_complete"] else None
        if group["reasoning_tokens"] != expected:
            raise RecordError("configuration reasoning total is partial or inconsistent")
    requests, unattributed = telemetry["request_count"], telemetry["unattributed_requests"]
    if (requests is not None and unattributed is not None
            and sum(g["requests"] for g in groups) + unattributed != requests):
        raise RecordError("configuration groups do not account for every request")
    if telemetry["cost_complete"]:
        if (requests is None or telemetry["cost_micro_usd"] is None or telemetry["rows_incomplete"] != 0
                or unattributed != 0 or any(not g["cost_complete"] for g in groups)
                or telemetry["cost_micro_usd"] != sum(g["cost_micro_usd"] for g in groups)):
            raise RecordError("complete cost requires complete attributed request evidence")
    elif telemetry["cost_micro_usd"] is not None:
        raise RecordError("incomplete cost must be null, not a partial subtotal")


def budget_exceeded(budgets, timing):
    """Whether the observed agent time is beyond the registered development budget.

    False when either timestamp is unobserved: publication separately requires observed timing.
    """
    start, end = timing.get("agent_start_utc_ms"), timing.get("agent_end_utc_ms")
    if type(start) is not int or type(end) is not int:
        return False
    return end - start > (budgets["wall_clock_s"] + budgets["grace_s"]) * 1000 + BUDGET_STAMP_SLACK_MS


def evaluation_gaps(evaluation, scenario_set_sha256):
    """Reasons an evaluator manifest is not complete, publishable evidence for this roster (empty = none).

    Every completeness key must be present and exactly []; the evaluation must have been run against the
    frozen roster the plan commits to.
    """
    gaps = [key for key in EVALUATION_COMPLETENESS_KEYS
            if type(evaluation.get(key)) is not list or evaluation[key]]
    if evaluation.get("complete") is not True:
        gaps.append("complete")
    if evaluation.get("frozen_scenario_set_sha256") != scenario_set_sha256:
        gaps.append("frozen_scenario_set_sha256")
    if evaluation.get("infrastructure_halt") is not None:
        # An evaluation that was stopped is incomplete whatever its summary lists say.
        gaps.append("infrastructure_halt")
    return gaps


def check_results_binding(evaluation, results_sha256, successes):
    """The evaluator manifest must describe exactly this results file: same bytes, same number of passed days.

    Identity checks read the manifest and outcomes read the results; without this the two are unrelated files.
    It catches a wrong path and a one-file edit. It does not authenticate the evaluator.
    """
    artifacts = evaluation.get("result_artifacts")
    if type(artifacts) is not dict or artifacts.get("results.json") != results_sha256:
        raise RecordError("evaluation manifest does not describe this results file: results checksum differs")
    if type(evaluation.get("successes")) is not int or evaluation["successes"] != successes:
        raise RecordError("evaluation manifest success count differs from the results rows")


def validate_run_manifest(manifest, plan=None, *, publication=False):
    _require_seal(manifest)
    _definition(manifest, "RunManifest")
    _validate_telemetry(manifest["telemetry"])
    times = manifest["timing"]
    observed = [times[k] for k in ("registered_utc_ms", "agent_start_utc_ms", "agent_end_utc_ms",
                                  "export_done_utc_ms", "eval_start_utc_ms", "eval_end_utc_ms") if times[k] is not None]
    if observed != sorted(observed):
        raise RecordError("attempt phase timestamps are out of order")
    retry = manifest["retry_index"]
    if (retry == 0) != (manifest["retry_of"] is None):
        raise RecordError("retry linkage inconsistent")
    if retry == 0 and manifest["attempt_id"] != manifest["original_attempt_id"]:
        raise RecordError("original attempt id inconsistent")
    outcome = manifest["outcome"]["class"]
    evaluation = manifest["evaluation"]
    if outcome in ("NO_SUBMISSION", "AGENT_ERROR") and (evaluation is not None or manifest["submission_sha256"]):
        raise RecordError("failure without a valid submission cannot claim an evaluation")
    if evaluation is not None and manifest["submission_sha256"] is None:
        raise RecordError("evaluation has no submission identity")
    if outcome == "SUBMITTED" and manifest["submission_sha256"] is None:
        raise RecordError("submitted attempt has no submission identity")
    throttle = manifest["telemetry"]["throttle_ms"]
    if (throttle is not None and throttle * 5 > manifest["budgets"]["wall_clock_s"] * 1000
            and outcome != "INFRA_ERROR"):
        raise RecordError("provider throttle above 20 percent requires INFRA_ERROR")
    if plan is not None:
        validate_plan(plan)
        if manifest["plan_sha256"] != plan["seal"]["value"]:
            raise RecordError("attempt belongs to a different plan")
        for key in ("benchmark", "budgets", "environment"):
            if manifest[key] != plan[key]:
                raise RecordError(f"attempt {key} differs from plan")
        slots = {a["id"]: a for a in plan["attempts"]}
        slot = slots.get(manifest["original_attempt_id"])
        if slot is None or (slot["system_id"], slot["index"]) != (manifest["system_id"], manifest["attempt_index"]):
            raise RecordError("attempt outside declared slots")
        system = next(s for s in plan["systems"] if s["id"] == slot["system_id"])
        if system["config_sha256"] != manifest["system_config_sha256"]:
            raise RecordError("attempt system configuration differs from plan")
        if retry > plan["retry_rule"]["max_retries"]:
            raise RecordError("retry bound exceeded")
        if times["registered_utc_ms"] is not None and times["registered_utc_ms"] < plan["created_utc_ms"]:
            raise RecordError("attempt predates the study plan")
    binding = manifest['receipt_binding']
    if binding['complete'] != (len(binding['issues']) == 0):
        raise RecordError('receipt binding completeness disagrees with issues')
    if publication:
        if not binding['complete']:
            raise RecordError('publication requires complete receipt binding')
        if plan is None:
            raise RecordError("publication requires the preregistered plan")
        def unknown(value):
            if type(value) is dict:
                return value.get("status") == "unknown" or any(unknown(v) for v in value.values())
            return type(value) is list and any(unknown(v) for v in value)
        system = next(s for s in plan["systems"] if s["id"] == manifest["system_id"])
        if unknown(system["config"]) or unknown(plan["environment"]):
            raise RecordError("publication requires resolved system/environment metadata")
        if manifest["budgets"]["safety_cap_micro_usd"] is None:
            raise RecordError("safety cap was not predeclared")
        if any(times[k] is None for k in ("registered_utc_ms", "agent_start_utc_ms", "agent_end_utc_ms")):
            raise RecordError("publication requires observed attempt timing")
        if budget_exceeded(manifest["budgets"], times):
            # Checked from the timestamps, not only from the recorded issue: the claim is "given this budget".
            raise RecordError(f"publication requires the registered development budget ({BUDGET_ISSUE})")
        if (outcome in ("SUBMITTED", "BUDGET_EXHAUSTED") and manifest["submission_sha256"] is not None
                and (evaluation is None or not evaluation["complete"] or times["eval_start_utc_ms"] is None
                     or times["eval_end_utc_ms"] is None)):
            raise RecordError("publication requires complete evaluation evidence")
        t = manifest["telemetry"]
        if any(any(value == "invalid" for value in group.values()) or "invalid" in group["cost_bases"]
               for group in t["configurations"]):
            raise RecordError("publication cannot use invalid configuration provenance")
        if any(v["status"] == "unknown" for v in t["provenance"].values()):
            raise RecordError("publication provenance contains unresolved unknowns")
        for s in plan["systems"]:
            if (s["id"] == manifest["system_id"] and s["config"]["tools"]["egress"] == "gateway"
                    and (t["summary_sha256"] is None or t["ledger_sha256"] is None or not t["cost_complete"]
                         or t["ledger_spend_micro_usd"] != t["cost_micro_usd"] or t["throttle_ms"] is None)):
                raise RecordError("publication requires complete gateway and spend ledger evidence")


class AttemptLedger:
    """Operator-held, append-only registration and terminal evidence journal.

    Optional path uses flock + fsync for each append and reloads before every
    mutation/read. Keep it outside agent workspaces. It cannot prove a plan was
    publicly precommitted or defeat an operator replacing the complete journal.
    """

    def __init__(self, plan, path=None):
        validate_plan(plan)
        self.plan = copy.deepcopy(plan)
        self.path = Path(path) if path is not None else None
        self._entries = []
        self._registrations = {}
        self._terminal = {}
        if self.path is not None and self.path.exists():
            self._refresh()

    def _previous(self):
        return self._entries[-1]["seal"]["value"] if self._entries else self.plan["seal"]["value"]

    def _make_registration(self, attempt_id, retry_of, registered_utc_ms):
        _definition(attempt_id, "RecordId")
        _definition(registered_utc_ms, "NonNegInt")
        if registered_utc_ms < self.plan["created_utc_ms"]:
            raise RecordError("registration predates plan")
        if attempt_id in self._registrations:
            raise RecordError("attempt id already registered")
        originals = {a["id"]: a for a in self.plan["attempts"]}
        if retry_of is None:
            slot = originals.get(attempt_id)
            if slot is None:
                raise RecordError("unplanned original attempt")
            existing = [r["attempt_id"] for r in self._registrations.values() if r["retry_index"] == 0]
            if self.plan["planned_order"][len(existing)] != attempt_id:
                raise RecordError("registration violates planned interleaved order")
            original_id, retry_index = attempt_id, 0
        else:
            if attempt_id in originals:
                raise RecordError("retry cannot consume another original slot")
            previous = self._registrations.get(retry_of)
            terminal = self._terminal.get(retry_of)
            if previous is None or terminal is None or terminal["outcome"]["class"] != "INFRA_ERROR":
                raise RecordError("only a recorded INFRA_ERROR can be retried")
            if any(r["retry_of"] == retry_of for r in self._registrations.values()):
                raise RecordError("attempt already has a retry")
            if registered_utc_ms < (terminal["timing"]["agent_end_utc_ms"] or previous["registered_utc_ms"]):
                raise RecordError("retry registration predates failed attempt end")
            original_id = previous["original_attempt_id"]
            slot = originals[original_id]
            retry_index = previous["retry_index"] + 1
            if retry_index > self.plan["retry_rule"]["max_retries"]:
                raise RecordError("retry bound exceeded")
        system = next(s for s in self.plan["systems"] if s["id"] == slot["system_id"])
        return seal_document({"kind": "registered", "attempt_id": attempt_id,
                              "original_attempt_id": original_id, "attempt_index": slot["index"],
                              "system_id": slot["system_id"], "system_config_sha256": system["config_sha256"],
                              "plan_sha256": self.plan["seal"]["value"], "retry_index": retry_index,
                              "retry_of": retry_of, "registered_utc_ms": registered_utc_ms,
                              "previous_sha256": self._previous()})

    def _make_terminal(self, manifest):
        validate_run_manifest(manifest, self.plan)
        attempt_id = manifest["attempt_id"]
        registration = self._registrations.get(attempt_id)
        if registration is None:
            raise RecordError("terminal attempt was never registered")
        if attempt_id in self._terminal:
            raise RecordError("attempt already has a terminal record")
        for key in ("attempt_id", "original_attempt_id", "attempt_index", "retry_index", "retry_of",
                    "system_id", "system_config_sha256", "plan_sha256"):
            if manifest[key] != registration[key]:
                raise RecordError(f"terminal {key} differs from registration")
        if (manifest["registration_sha256"] != registration["seal"]["value"]
                or manifest["timing"]["registered_utc_ms"] != registration["registered_utc_ms"]):
            raise RecordError("terminal registration commitment differs")
        if any(m["receipt_sha256"] == manifest["receipt_sha256"] for m in self._terminal.values()):
            raise RecordError("trusted receipt reused for a different attempt")
        return seal_document({"kind": "terminal", "previous_sha256": self._previous(),
                              "manifest": copy.deepcopy(manifest)})

    def _apply(self, event):
        _require_seal(event)
        if event.get("kind") == "registered":
            expected = self._make_registration(event.get("attempt_id"), event.get("retry_of"),
                                               event.get("registered_utc_ms"))
        elif event.get("kind") == "terminal":
            expected = self._make_terminal(event.get("manifest"))
        else:
            raise RecordError("unknown ledger event")
        if event != expected:
            raise RecordError("ledger event or hash chain differs from registration contract")
        self._entries.append(copy.deepcopy(event))
        if event["kind"] == "registered":
            self._registrations[event["attempt_id"]] = copy.deepcopy(event)
        else:
            self._terminal[event["manifest"]["attempt_id"]] = copy.deepcopy(event["manifest"])

    def _read(self, stream):
        self._entries, self._registrations, self._terminal = [], {}, {}
        stream.seek(0)
        while line := stream.readline(MAX_DOCUMENT_BYTES + 1):
            if not line.endswith(b"\n"):
                raise RecordError("ledger contains a truncated or oversized event")
            self._apply(_loads(line))

    def _refresh(self):
        if self.path is not None:
            if not self.path.exists() and not self._entries:
                return
            import fcntl
            with self.path.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_SH)
                self._read(stream)

    def _append(self, make):
        if self.path is None:
            event = make()
            self._apply(event)
        else:
            import fcntl
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a+b") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                self._read(stream)
                event = make()
                self._apply(event)
                stream.write(canonical_json(event) + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
        return copy.deepcopy(event)

    def register(self, attempt_id, *, retry_of=None, registered_utc_ms):
        return self._append(lambda: self._make_registration(attempt_id, retry_of, registered_utc_ms))

    def record(self, manifest):
        return self._append(lambda: self._make_terminal(manifest))

    @property
    def entries(self):
        self._refresh()
        return copy.deepcopy(self._entries)

    @property
    def registrations(self):
        self._refresh()
        return copy.deepcopy(list(self._registrations.values()))

    @property
    def terminal_records(self):
        self._refresh()
        return copy.deepcopy(list(self._terminal.values()))

    def counts(self):
        self._refresh()
        return self._counts()

    def head(self):
        """Chain head and length of the journal as last read; the plan seal and 0 for an empty journal.

        No reload: after `reconcile` it describes the same snapshot the counts came from. Removing the last
        events leaves a valid shorter chain, so a reader who must rule that out compares this head with one
        noted when the study closed.
        """
        return {"ledger_head_sha256": self._previous(), "ledger_entries": len(self._entries)}

    def _counts(self):
        result = {}
        for system in self.plan["systems"]:
            slots = [a for a in self.plan["attempts"] if a["system_id"] == system["id"]]
            regs = [r for r in self._registrations.values() if r["system_id"] == system["id"]]
            records = [m for m in self._terminal.values() if m["system_id"] == system["id"]]
            count = dict.fromkeys(("k_planned", "k_registered", "k_completed", "k_missing", "pending",
                                   "unattempted", "retries", "infra_errors", "no_submission", "agent_errors"), 0)
            count["k_planned"] = len(slots)
            count["k_registered"] = sum(r["retry_index"] == 0 for r in regs)
            count["unattempted"] = len(slots) - count["k_registered"]
            count["pending"] = sum(r["attempt_id"] not in self._terminal for r in regs)
            count["retries"] = sum(r["retry_index"] > 0 for r in regs)
            count["infra_errors"] = sum(m["outcome"]["class"] == "INFRA_ERROR" for m in records)
            for slot in slots:
                chain = [r for r in regs if r["original_attempt_id"] == slot["id"]]
                if not chain:
                    continue
                latest = max(chain, key=lambda r: r["retry_index"])
                terminal = self._terminal.get(latest["attempt_id"])
                if terminal is None or terminal["outcome"]["class"] == "INFRA_ERROR":
                    continue
                outcome = terminal["outcome"]["class"]
                if outcome in ("NO_SUBMISSION", "AGENT_ERROR"):
                    count["k_completed"] += 1
                    count["no_submission" if outcome == "NO_SUBMISSION" else "agent_errors"] += 1
                elif ((outcome == "BUDGET_EXHAUSTED" and terminal["submission_sha256"] is None)
                      or (terminal["evaluation"] is not None and terminal["evaluation"]["complete"])):
                    count["k_completed"] += 1
            count["k_missing"] = len(slots) - count["k_completed"]
            result[system["id"]] = count
        return result

    def reconcile(self, manifests):
        """Require every registered terminal, including failed retries, exactly once.

        Unattempted original slots remain k_missing. Pending registrations and
        omitted/extra/changed terminal manifests raise; do not silently drop them.
        """
        self._refresh()
        supplied = {}
        for manifest in manifests:
            validate_run_manifest(manifest, self.plan)
            attempt_id = manifest["attempt_id"]
            if attempt_id in supplied:
                raise RecordError("duplicate supplied attempt id")
            supplied[attempt_id] = manifest
        if set(supplied) != set(self._terminal):
            raise RecordError("supplied manifests omit ledger terminals or include extra records")
        if any(supplied[key] != value for key, value in self._terminal.items()):
            raise RecordError("supplied manifest differs from trusted ledger terminal")
        if set(self._registrations) != set(self._terminal):
            raise RecordError("registered attempt lacks a terminal record")
        # Reconciliation and counts use one journal snapshot, even if another
        # process registers an attempt immediately after our locked read.
        return self._counts()


def unknown_telemetry(reason="Trusted telemetry was not supplied."):
    """Explicit missing data; intentionally not publication-ready."""
    fields = _schema()["$defs"]["RunTelemetry"]["properties"]
    result = {key: None for key in fields if key not in ("configurations", "cost_complete", "provenance",
                                                        "unknown_reasons")}
    result["unknown_reasons"] = {key: reason for key in result}
    result.update(configurations=[], cost_complete=False,
                  provenance={key: {"status": "unknown", "reason": reason}
                              for key in fields["provenance"]["properties"]})
    return result


def telemetry_from_summary(summary, *, summary_sha256, ledger_sha256=None, provenance=None):
    """Extract bounded fields from a trusted gateway summary, never arbitrary floats.

    Token counts are known subtotals until all configuration groups report usage;
    do not mislabel absent per-request usage as measured zero. Cost uses complete
    group totals, not summarize's legacy attempt-level partial cost subtotal.
    """
    if type(summary) is not dict:
        raise RecordError("gateway summary must be an object")
    result = unknown_telemetry()
    result["summary_sha256"] = summary_sha256
    result["ledger_sha256"] = ledger_sha256
    for target, source in (("request_count", "requests"), ("unattributed_requests", "unattributed_requests"),
                           ("throttle_ms", "throttle_ms"), ("gateway_limit_ms", "gateway_limit_ms"),
                           ("ledger_spend_micro_usd", "ledger_spend_micro_usd")):
        result[target] = summary.get(source)
    incomplete = summary.get("rows_incomplete")
    result["rows_incomplete"] = int(incomplete) if type(incomplete) is bool else None
    groups = summary.get("configurations", [])
    # The source schema enumerates all accepted configuration fields. Unknown
    # summary fields (including floats) remain in the raw hashed artifact only.
    properties = _schema()["$defs"]["RunConfiguration"]["properties"]
    if type(groups) is not list:
        raise RecordError("configuration groups must be a list")
    result["configurations"] = [{k: copy.deepcopy(g[k]) for k in properties if k in g} for g in groups]
    attributed = (result["unattributed_requests"] == 0 and result["rows_incomplete"] == 0
                  and result["request_count"] == sum(g.get("requests", 0) for g in groups))
    if attributed and all(g.get("usage_incomplete_requests") == 0 for g in groups):
        result["tokens_in"] = sum(g["input_tokens"] for g in groups)
        result["tokens_out"] = sum(g["output_tokens"] for g in groups)
        result["tokens_cached"] = sum(g["cache_read_tokens"] + g["cache_write_tokens"] for g in groups)
    if attributed and all(g.get("cost_complete") is True for g in groups):
        result["cost_complete"] = True
        result["cost_micro_usd"] = sum(g["cost_micro_usd"] for g in groups)
    if summary.get("throttle_incomplete") is not False:
        result["throttle_ms"] = None
    if summary.get("gateway_limit_incomplete") is not False:
        result["gateway_limit_ms"] = None
    if provenance is not None:
        result["provenance"] = copy.deepcopy(provenance)
    result["unknown_reasons"] = {key: "Not completely observed in trusted summary."
                                 for key, value in result.items() if value is None}
    _validate_telemetry(result)
    return result


def _actual_observation(value):
    """Normalize observed receipt values without promoting missing data to facts."""
    if value is None:
        return "missing", None
    if type(value) is dict:
        status = value.get("status")
        if status == "observed" and type(value.get("value")) in (str, int, bool):
            return "observed", value["value"]
        if status == "unknown":
            return "unknown", None
        if status in ("not_observed", "unobservable", "not_observable"):
            # The runner uses this explicit reason when it saw multiple actual
            # values; this is variation evidence, not an unobservable default.
            if value.get("reason") == "varies across requests":
                return "varies", None
            return "unobservable", None
        if status in ("not_requested", "not_applicable"):
            return status, None
        return "invalid", None
    if type(value) is str and value in ("unrequested", "unknown", "invalid"):
        return {"unrequested": "not_requested", "unknown": "unknown", "invalid": "invalid"}[value], None
    if type(value) in (str, int, bool):
        return "observed", value
    return "invalid", None


def _no_request_failure(receipt):
    summary = receipt["gateway"].get("summary")
    no_request = (type(summary) is dict and type(summary.get("requests")) is int
                  and summary["requests"] == 0 and summary.get("rows_incomplete") is False
                  and summary.get("unattributed_requests") == 0 and summary.get("configurations") == [])
    outcome = receipt["outcome"].get("class")
    failed_build = (outcome in ("NO_SUBMISSION", "AGENT_ERROR")
                    or (outcome == "BUDGET_EXHAUSTED" and receipt["submission"].get("sha256") is None))
    return no_request and failed_build


def _cancelled_request_failure(receipt):
    """Prove an all-cancelled zero-score build, not an observed model identity.

    The trusted runner attests shutdown cancellation; the hashed summary must
    account for every request and charge (zero before provider contact, the
    reservation after contact). Ordinary missing reports, partial cancellations
    and incomplete telemetry do not establish this case.
    All other receipt/settings bindings and publication gates still apply.
    """
    if (receipt["outcome"].get("class") not in ("NO_SUBMISSION", "AGENT_ERROR", "BUDGET_EXHAUSTED")
            or "sha256" not in receipt["submission"] or receipt["submission"]["sha256"] is not None):
        return False
    gateway = receipt["gateway"]
    summary = gateway.get("summary")
    if type(summary) is not dict or gateway.get("model_upstream_reported") != []:
        return False

    def exact(obj, **fields):
        # bool is an int subclass: accounting must never treat True as one.
        return all(type(obj.get(k)) is type(v) and obj[k] == v for k, v in fields.items())

    requests = summary.get("requests")
    spent = gateway.get("ledger_spend_micro_usd")
    if (type(requests) is not int or requests <= 0 or type(spent) is not int or spent < 0
            or not exact(gateway, cancelled_at_shutdown=requests)
            or not exact(summary, denied=requests, unattributed_requests=0, rows_incomplete=False,
                         throttle_incomplete=False, gateway_limit_incomplete=False,
                         cost_matches_ledger=True, cost_mismatch=False,
                         input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                         cost_micro_usd=spent, ledger_spend_micro_usd=spent)):
        return False
    if any(type(summary.get(k)) is not int or summary[k] < 0 for k in ("throttle_ms", "gateway_limit_ms")):
        return False
    groups = summary.get("configurations")
    if type(groups) is not list or not groups:
        return False
    counted = charged = 0
    for group in groups:
        if type(group) is not dict:
            return False
        count, cost, bases = group.get("requests"), group.get("cost_micro_usd"), group.get("cost_bases")
        if (type(count) is not int or count <= 0 or type(cost) is not int or cost < 0
                or type(bases) is not dict or not bases
                or not set(bases) <= {"reservation_upper_bound", "not_charged"}
                or any(type(n) is not int or n <= 0 for n in bases.values()) or sum(bases.values()) != count
                or ("reservation_upper_bound" not in bases and cost != 0)
                or not exact(group, cost_complete=True, cost_known_requests=count, cost_unknown_requests=0,
                             cost_known_subtotal_micro_usd=cost,
                             usage_complete_requests=0, usage_incomplete_requests=count,
                             reasoning_reported_requests=0, reasoning_unreported_requests=count,
                             reasoning_complete=False, reasoning_tokens=None, reasoning_tokens_observed_subtotal=0,
                             input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)):
            return False
        counted += count
        charged += cost
    return counted == requests and charged == spent


def _bind_observation(issues, name, expected, actual, *, requested=False, no_request_failure=False):
    """Freeze concrete claims and expose overrides of declared request defaults."""
    expected_status = expected["status"] if type(expected) is dict else "observed"
    expected_value = expected.get("value") if type(expected) is dict else expected
    actual_status, actual_value = _actual_observation(actual)
    if actual_status in ("invalid", "varies", "unknown"):
        issues.append(f"{name}:{actual_status}_observation")
    elif expected_status == "observed":
        if actual_status != "observed" or canonical_json(actual_value) != canonical_json(expected_value):
            issues.append(name + ":missing_or_mismatched")
    elif expected_status == "not_requested":
        if actual_status != "not_requested" and not (
                no_request_failure and actual_status in ("missing", "unobservable")):
            issues.append(name + ":requested_value_not_verified")
    elif expected_status in ("unobservable", "not_observable", "not_applicable"):
        if actual_status == "observed" and (requested or expected_status == "not_applicable"):
            issues.append(name + ":contradicts_declared_absence")
    else:
        issues.append(name + ":unresolved_plan_observation")


def _receipt_provenance(receipt):
    def observation(value, reason):
        status, observed = _actual_observation(value)
        if status == "observed":
            return {"status": "observed", "value": observed}
        if status == "not_requested":
            return {"status": "not_requested", "reason": "No request override was sent."}
        return {"status": "unknown" if status in ("invalid", "varies", "unknown") else "unobservable", "reason": reason}

    groups = (receipt["gateway"].get("summary") or {}).get("configurations", [])

    def grouped(key):
        values = sorted({str(g[key]) for g in groups if g.get(key) is not None})
        if not values:
            return {"status": "unobservable", "reason": "No attributed provider observation."}
        if values == ["unrequested"]:
            return {"status": "not_requested", "reason": "No request override was sent."}
        if values == ["unknown"]:
            return {"status": "unobservable", "reason": "Provider does not report this value."}
        if "invalid" in values:
            return {"status": "unknown", "reason": "Invalid gateway provenance value."}
        return observation(",".join(values), "No attributed provider observation.")

    models = receipt["gateway"].get("model_upstream_reported", [])
    model_absence = "Provider did not report a model identifier."
    if _no_request_failure(receipt):
        model_absence = "No model request was made."
    elif _cancelled_request_failure(receipt):
        model_absence = ("Every request was cancelled at shutdown on a counted zero-score failed build; "
                         "provider model identity was not observed.")
    bases = sorted({key for g in groups for key in g.get("cost_bases", {})})
    return {"model_requested": observation(receipt["config"].get("model_requested"), "No request model."),
            "model_configured": grouped("model_configured"),
            "model_upstream_reported": observation(",".join(models) if models else None,
                                                    model_absence),
            "provider": observation(receipt["gateway"].get("provider_name"),
                                    "Provider is not named in the gateway configuration."),
            "service_tier_requested": grouped("service_tier_requested"),
            "service_tier_reported": grouped("service_tier_effective"),
            "pricing_id": grouped("pricing_id"), "pricing_date": grouped("pricing_as_of"),
            "cost_basis": observation(",".join(bases) if bases else None, "No priced request.")}


def _receipt_binding(plan, system, receipt):
    """Compare declared and observed fields; mismatches stay visible, never repaired."""
    declared = receipt["declared"]
    for key, expected in {"plan_sha256": plan["seal"]["value"], "system_id": system["id"],
                          "system_config_sha256": system["config_sha256"],
                          **{k: plan[k] for k in ("benchmark", "budgets", "environment")}}.items():
        if declared.get(key) != expected:
            raise RecordError(f"receipt declaration {key} differs from plan")
    config, observed = system["config"], receipt["config"]
    issues = []

    def match(name, actual, expected):
        if canonical_json(actual) != canonical_json(expected):
            issues.append(name + ":missing_or_mismatched")

    match("runner_config_hash", receipt["config_sha256"], _hash(observed))
    match("image", receipt["image"].get("id"), config["agent_image_digest"])
    match("gateway_config", receipt["gateway"].get("config_sha256"), config["gateway_config_sha256"])
    match("task_pack", receipt["task_pack"].get("template_sha256"), plan["benchmark"]["task_pack_sha256"])
    match("dev_set", receipt["task_pack"].get("dev_set_manifest_sha256"), plan["benchmark"]["dev_set_sha256"])
    match("task_pack_verified", receipt["task_pack"].get("verified_in_image"), True)
    match("harness", observed.get("harness"), config["harness"]["name"])
    match("harness_version", receipt["image"].get("harness_version"), config["harness"]["version"])
    match("harness_binary", receipt["image"].get("harness_binary_sha256"), config["harness"]["binary_sha256"])
    _bind_observation(issues, "harness_config", config["harness"]["config_sha256"],
                      receipt["image"].get("harness_config_sha256"))
    match("network_policy", observed.get("network_policy_sha256"), plan["environment"]["network_policy_sha256"])
    if "sandbox_argv" in observed:
        match("observed_network_policy_hash", observed.get("network_policy_sha256"),
              _hash({"network": observed.get("network"), "sandbox_argv": observed["sandbox_argv"]}))
    else:
        issues.append("observed_network_policy_hash:unobserved")
    for field, receipt_key in (("name", "provider_name"), ("endpoint", "endpoint")):
        _bind_observation(issues, "provider_" + field, config["provider"][field], receipt["gateway"].get(receipt_key))
    for key in ("command_line",):
        match(key, observed.get(key), config[key])
    match("env_names", receipt["env"].get("names"), sorted(config["env_names"]))
    match("model_requested", observed.get("model_requested"), config["model"]["requested"])
    match("api_style", observed.get("api_style"), config["provider"]["api_style"])
    upstream = config["provider"]["upstream"]
    if upstream["status"] == "observed":
        match("upstream", observed.get("upstream"), upstream["value"])
    for key in ("wall_clock_s", "grace_s"):
        match(key, observed.get(key), plan["budgets"][key])
    match("safety_cap", observed.get("spend_cap_micro_usd"), plan["budgets"]["safety_cap_micro_usd"])
    if plan["budgets"]["max_steps"] is not None:
        match("max_steps", observed.get("max_steps"), plan["budgets"]["max_steps"])
    match("cpus", observed.get("cpus_milli"), plan["environment"]["vcpus"] * 1000)
    for key in ("memory_bytes", "pids_limit"):
        match(key, observed.get(key), plan["environment"][key])
    tmpfs = observed.get("tmpfs_bytes", {})
    if type(tmpfs) is dict and all(type(v) is int for v in tmpfs.values()):
        match("disk_bytes", sum(tmpfs.values()), plan["environment"]["disk_bytes"])
    else:
        issues.append("disk_bytes:unobserved")
    for key in ("cpu_model", "kernel", "runtime"):
        value = plan["environment"][key]
        if value["status"] == "observed":
            match(key, receipt["host"].get(key), value["value"])
        else:
            issues.append(key + ":unobserved")
    match("opening_prompt", receipt["prompt"].get("text"), config["prompts"]["opening"]["text"])
    match("opening_prompt_hash", receipt["prompt"].get("sha256"), config["prompts"]["opening"]["sha256"])
    match("instruction_files", receipt["prompt"].get("instruction_files"), config["prompts"]["instruction_files"])
    match("web_disabled", observed.get("web_tools", {}).get("disabled_by_flag"), config["tools"]["web_disabled"])
    match("gateway_rejects_web", observed.get("web_tools", {}).get("gateway_rejects"), True)
    match("egress", observed.get("network", {}).get("egress"), config["tools"]["egress"])
    match("integrity", receipt["integrity"].get("all_ok"), True)
    if any(check.get("ok") is not True for check in receipt["integrity"].get("checks", [])):
        issues.append("integrity:failed_check")
    summary = receipt["gateway"].get("summary")
    no_request_failure = _no_request_failure(receipt)
    models = receipt["gateway"].get("model_upstream_reported", [])
    if type(models) is not list or any(type(model) is not str or not model for model in models):
        raise RecordError("provider-reported model identifiers must be nonempty strings")
    snapshot = config["model"]["snapshot"]
    if snapshot["status"] == "observed":
        if models:
            if any(model != snapshot["value"] for model in models):
                issues.append("model_snapshot:mismatched_provider_report")
        elif not (no_request_failure or _cancelled_request_failure(receipt)):
            issues.append("model_snapshot:unobserved_on_attempt")
    elif models:
        issues.append("model_snapshot:contradicts_declared_absence")
    actual_settings = observed.get("settings", {})
    if type(actual_settings) is not dict:
        raise RecordError("observed settings must be an object")
    for name in ("temperature_milli", "top_p_milli", "context_window_tokens", "compaction"):
        _bind_observation(issues, name, config["settings"][name], actual_settings.get(name),
                          requested=True, no_request_failure=no_request_failure)
    if summary is not None:
        match("summary_hash", receipt["gateway"].get("summary_sha256"), _hash(summary))
        # The rounded fraction is display-only. Bind the runner's raw value to
        # the summary; validate_run_manifest applies the exact *5 integer rule.
        match("raw_throttle_ms", receipt["gateway"].get("throttle_ms"), summary.get("throttle_ms"))
        for group in summary.get("configurations", []):
            match("model_configured", group.get("model_configured"), config["model"]["configured"])
            for planned, reported in (("thinking_type", "thinking_type"),
                                      ("reasoning_effort", "reasoning_effort"),
                                      ("reasoning_budget_tokens", "thinking_budget_tokens"),
                                      ("service_tier", "service_tier_requested")):
                _bind_observation(issues, planned, config["settings"][planned], group.get(reported),
                                  requested=True, no_request_failure=no_request_failure)
    return {"complete": not issues, "issues": sorted(set(issues))}


def build_run_manifest(plan, receipt, *, registration, telemetry=None):
    """Bind trusted runner receipt to a *previously persisted* ledger registration.

    receipt may be a file path (exact file checksum) or an already validated
    dictionary (canonical-byte checksum). The receipt does not authenticate its
    author. Registration must be reconciled against the operator-held ledger.
    """
    validate_plan(plan)
    _require_seal(registration)
    if isinstance(receipt, (str, Path)):
        raw = Path(receipt).read_bytes()
        receipt = _loads(raw)
        receipt_hash = hashlib.sha256(raw).hexdigest()
    else:
        receipt = copy.deepcopy(receipt)
        receipt_hash = _hash(receipt)
    try:
        if receipt["receipt_version"] != "cb-build/0.1" or receipt["attempt_id"] != registration["attempt_id"]:
            raise RecordError("receipt version or attempt identity differs")
        if registration["kind"] != "registered" or registration["plan_sha256"] != plan["seal"]["value"]:
            raise RecordError("registration belongs to a different plan")
        system = next(s for s in plan["systems"] if s["id"] == registration["system_id"])
        binding = _receipt_binding(plan, system, receipt)
        if budget_exceeded(plan["budgets"], receipt["timing"]):
            binding = {"complete": False, "issues": sorted({*binding["issues"], BUDGET_ISSUE})}
        supplied_telemetry = telemetry
        gateway = receipt["gateway"]
        if gateway.get("summary") is None:
            telemetry = unknown_telemetry("No gateway summary was observed.")
            telemetry["ledger_sha256"] = gateway.get("ledger_sha256")
            telemetry["ledger_spend_micro_usd"] = gateway.get("ledger_spend_micro_usd")
            telemetry["provenance"] = _receipt_provenance(receipt)
        else:
            telemetry = telemetry_from_summary(gateway["summary"], summary_sha256=gateway["summary_sha256"],
                                                ledger_sha256=gateway.get("ledger_sha256"),
                                                provenance=_receipt_provenance(receipt))
        if supplied_telemetry is not None and supplied_telemetry != telemetry:
            raise RecordError("supplied telemetry differs from trusted receipt")
        result = {"manifest_version": "cb-run/0.1",
                  **{k: copy.deepcopy(registration[k]) for k in ("attempt_id", "original_attempt_id",
                     "attempt_index", "retry_index", "retry_of", "plan_sha256", "system_id", "system_config_sha256")},
                  "registration_sha256": registration["seal"]["value"],
                  **{k: copy.deepcopy(plan[k]) for k in ("benchmark", "budgets", "environment")},
                  "timing": {"registered_utc_ms": registration["registered_utc_ms"],
                             **{k: receipt["timing"].get(k) for k in
                                ("agent_start_utc_ms", "agent_end_utc_ms", "export_done_utc_ms")},
                             "eval_start_utc_ms": None, "eval_end_utc_ms": None},
                  "outcome": {k: receipt["outcome"].get(k) for k in
                              ("class", "reason", "container_exit_code", "oom_killed", "killed_by_runner")},
                  "receipt_sha256": receipt_hash, "receipt_binding": binding,
                  "submission_sha256": receipt["submission"].get("sha256"), "evaluation": None,
                  "telemetry": copy.deepcopy(telemetry)}
        if result["outcome"]["class"] in ("NO_SUBMISSION", "AGENT_ERROR"):
            # An archive of invalid code is retained by the immutable receipt;
            # it is not a valid canonical submission for comparison scoring.
            result["submission_sha256"] = None
        result = seal_document(result)
        validate_run_manifest(result, plan)
        return result
    except (KeyError, TypeError, StopIteration, AttributeError) as exc:
        raise RecordError("incomplete or malformed BuildReceipt/registration") from exc


def finalize_run_manifest(manifest, *, evaluation_manifest_path, results_path, plan,
                          eval_start_utc_ms=None, eval_end_utc_ms=None):
    """Attach immutable artifact checksums, preserving incomplete evaluations.

    The evaluator must attest the exact canonical submission hash referenced by
    the trusted operator. This binds identity but does not authenticate the
    evaluator. Never accept agent-provided evaluation files as authoritative.
    Both paths must come from one evaluation: the manifest's own checksum and
    success count of results.json are required to match the results file.
    """
    if plan is None:
        raise RecordError("finalization requires the frozen study plan")
    validate_plan(plan)
    validate_run_manifest(manifest, plan)
    if manifest["outcome"]["class"] not in ("SUBMITTED", "BUDGET_EXHAUSTED"):
        raise RecordError("only a valid submitted attempt can be finalized with evaluation")
    if manifest["submission_sha256"] is None:
        raise RecordError("no valid submission to evaluate")
    if manifest["evaluation"] is not None:
        raise RecordError("attempt already finalized")
    # Read each file once: parsed values and checksums refer to the same bytes.
    raw_manifest = Path(evaluation_manifest_path).read_bytes()
    raw_results = Path(results_path).read_bytes()
    evaluation = _loads(raw_manifest, integer_only=False)
    results = _loads(raw_results, integer_only=False)
    if type(evaluation) is not dict or type(results) is not list or type(evaluation.get("complete")) is not bool:
        raise RecordError("invalid evaluation artifacts")
    identities = evaluation.get("code_identities")
    if type(identities) is not dict:
        raise RecordError("evaluation source identities are missing")
    for component, expected in manifest["benchmark"]["evaluation_sources"].items():
        actual = identities.get(component)
        if type(actual) is not dict or actual.get("source_sha256") != expected:
            raise RecordError(f"evaluation {component} source identity differs from plan")
    if evaluation.get("image_digest") != manifest["benchmark"]["evaluation_image_digest"]:
        raise RecordError("evaluation image differs from plan")
    if evaluation.get("limits") != manifest["benchmark"]["evaluation_limits"]:
        raise RecordError("evaluation limits differ from plan")
    if canonical_json(evaluation.get("evaluation_policy")) != canonical_json(plan["benchmark"]["evaluation_policy"]):
        raise RecordError("evaluation policy differs from plan")
    if evaluation.get("scenario_set_sha256") != plan["benchmark"]["scenario_set_sha256"]:
        raise RecordError("evaluation scenario set commitment differs from plan")
    if evaluation.get("submission_sha256") != manifest["submission_sha256"]:
        raise RecordError("evaluation submission identity differs")
    if any(type(r) is not dict or type(r.get("scenario_id")) is not str or type(r.get("success")) is not bool
           for r in results):
        raise RecordError("invalid scenario result")
    check_results_binding(evaluation, hashlib.sha256(raw_results).hexdigest(), sum(r["success"] for r in results))
    ids = [r["scenario_id"] for r in results]
    _unique(ids, "duplicate evaluation scenario")
    if (type(evaluation.get("scenarios")) is not list
            or any(type(sid) is not str for sid in evaluation["scenarios"])):
        raise RecordError("evaluation roster missing or malformed")
    if any(type(r.get("flags", [])) is not list
           or any(type(flag) is not str for flag in r.get("flags", [])) for r in results):
        raise RecordError("scenario flags must be a list of strings")
    _unique(evaluation["scenarios"], "duplicate evaluation manifest scenario")
    if set(ids) != set(evaluation["scenarios"]):
        raise RecordError("evaluation manifest and results rosters differ")
    scenarios = {s["id"]: s for s in plan["scenarios"]}
    if set(ids) != set(scenarios):
        raise RecordError("evaluation roster differs from plan")
    for result in results:
        if result.get("scenario_sha256") != scenarios[result["scenario_id"]]["sha256"]:
            raise RecordError("scenario content differs from plan")
    # An incomplete evaluation is retained as incomplete, never repaired and never promoted.
    complete = (not evaluation_gaps(evaluation, plan["benchmark"]["scenario_set_sha256"])
                and not any("evaluator_disagreement" in r.get("flags", [])
                            or r.get("status") in ("INFRA_ERROR", "EVAL_INFRA_ERROR") for r in results))
    result = copy.deepcopy(manifest)
    result["evaluation"] = {"manifest_sha256": hashlib.sha256(raw_manifest).hexdigest(),
                            "results_sha256": hashlib.sha256(raw_results).hexdigest(), "complete": complete}
    for key, value in (("eval_start_utc_ms", eval_start_utc_ms), ("eval_end_utc_ms", eval_end_utc_ms)):
        if value is not None:
            result["timing"][key] = value
    result = seal_document(result)
    validate_run_manifest(result, plan)
    return result
