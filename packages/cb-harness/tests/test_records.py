"""Synthetic operator records; no real models, private scenarios or Docker."""
import copy
import hashlib
import json
from pathlib import Path

import jsonschema
import pytest
from cb_harness.records import (
    BUDGET_STAMP_SLACK_MS,
    EVALUATION_COMPLETENESS_KEYS,
    AttemptLedger,
    RecordError,
    build_run_manifest,
    canonical_json,
    file_sha256,
    finalize_run_manifest,
    load_document,
    load_plan,
    planned_order,
    scenario_set_sha256,
    seal_document,
    system_config_sha256,
    telemetry_from_summary,
    unknown_telemetry,
    validate_plan,
    validate_run_manifest,
    verify_seal,
)

HERE = Path(__file__).parent
EXAMPLE = json.loads((HERE / "fixtures/run_records_example.json").read_text())
SCHEMA = json.loads((HERE.parents[2] / "schemas/conveyorbench-0.1.schema.json").read_text())
HASH = "1" * 64


@pytest.fixture
def plan():
    result = copy.deepcopy(EXAMPLE["plan"])
    result["budgets"]["max_steps"] = None
    return seal_document(result)


def receipt_observation(value):
    if type(value) is not dict:
        return value
    if value["status"] == "observed":
        return value["value"]
    if value["status"] == "not_requested":
        return "unrequested"
    return {"status": "not_observed", "reason": "Fixture observation unavailable."}


def receipt_for(plan, attempt_id="attempt-a-1", outcome="NO_SUBMISSION"):
    config = plan["systems"][0]["config"]
    observed = {
        "harness": config["harness"]["name"], "command_line": config["command_line"],
        "model_requested": config["model"]["requested"], "upstream": config["provider"]["upstream"]["value"],
        "api_style": config["provider"]["api_style"], "wall_clock_s": plan["budgets"]["wall_clock_s"],
        "grace_s": plan["budgets"]["grace_s"], "spend_cap_micro_usd": plan["budgets"]["safety_cap_micro_usd"],
        "cpus_milli": plan["environment"]["vcpus"] * 1000, "memory_bytes": plan["environment"]["memory_bytes"],
        "pids_limit": plan["environment"]["pids_limit"], "tmpfs_bytes": {"/work": plan["environment"]["disk_bytes"]},
        "web_tools": {"disabled_by_flag": True, "gateway_rejects": True}, "network": {"egress": "gateway"},
        "sandbox_argv": ["docker", "run", "--network=none"],
        "network_policy_sha256": plan["environment"]["network_policy_sha256"],
        "settings": {k: receipt_observation(config["settings"][k]) for k in
                     ("temperature_milli", "top_p_milli", "context_window_tokens", "compaction")},
    }
    summary = {"requests": 0, "unattributed_requests": 0, "rows_incomplete": False,
               "throttle_ms": 0, "throttle_incomplete": False, "gateway_limit_ms": 0,
               "gateway_limit_incomplete": False, "ledger_spend_micro_usd": 0, "configurations": []}
    models = []
    if outcome in ("SUBMITTED", "BUDGET_EXHAUSTED"):
        group = configuration_group(
            model_configured=config["model"]["configured"], reasoning_effort="unrequested",
            thinking_type="unrequested", thinking_budget_tokens="unrequested")
        summary.update(requests=1, configurations=[group], ledger_spend_micro_usd=50)
        snapshot = config["model"]["snapshot"]
        if snapshot["status"] == "observed":
            models = [snapshot["value"]]
    return {
        "receipt_version": "cb-build/0.1", "attempt_id": attempt_id,
        "declared": {"plan_sha256": plan["seal"]["value"], "system_id": plan["systems"][0]["id"],
                     "system_config_sha256": plan["systems"][0]["config_sha256"],
                     **{k: plan[k] for k in ("benchmark", "budgets", "environment")}},
        "config": observed, "config_sha256": hashlib.sha256(canonical_json(observed)).hexdigest(),
        "env": {"names": sorted(config["env_names"])},
        "image": {"id": config["agent_image_digest"], "harness_version": config["harness"]["version"],
                  "harness_binary_sha256": config["harness"]["binary_sha256"],
                  "harness_config_sha256": receipt_observation(config["harness"]["config_sha256"])},
        "task_pack": {"template_sha256": plan["benchmark"]["task_pack_sha256"],
                      "dev_set_manifest_sha256": plan["benchmark"]["dev_set_sha256"], "verified_in_image": True},
        "prompt": {**config["prompts"]["opening"], "instruction_files": {}},
        "gateway": {"config_sha256": config["gateway_config_sha256"], "summary": summary,
                    "summary_sha256": hashlib.sha256(canonical_json(summary)).hexdigest(),
                    "ledger_sha256": HASH, "ledger_spend_micro_usd": summary["ledger_spend_micro_usd"],
                    "model_upstream_reported": models, "throttle_ms": 0,
                    "provider_name": receipt_observation(config["provider"]["name"]),
                    "endpoint": receipt_observation(config["provider"]["endpoint"])},
        "host": {k: plan["environment"][k]["value"] for k in ("cpu_model", "kernel", "runtime")},
        "timing": {"agent_start_utc_ms": 3, "agent_end_utc_ms": 4, "export_done_utc_ms": 5},
        "outcome": {"class": outcome, "reason": "synthetic", "container_exit_code": 0,
                    "oom_killed": False, "killed_by_runner": False},
        "submission": {"sha256": HASH if outcome in ("SUBMITTED", "BUDGET_EXHAUSTED") else None},
        "integrity": {"all_ok": True, "checks": [{"name": "synthetic", "ok": True, "detail": "fixture"}]},
    }


def original(plan, outcome="NO_SUBMISSION", ledger=None):
    ledger = ledger or AttemptLedger(plan)
    registration = ledger.register(plan["attempts"][0]["id"], registered_utc_ms=2)
    manifest = build_run_manifest(plan, receipt_for(plan, outcome=outcome), registration=registration)
    return ledger, manifest


def evaluator_summary(results_bytes):
    """What the evaluator records in manifest.json about the results.json it wrote."""
    rows = json.loads(results_bytes)
    return {"result_artifacts": {"results.json": hashlib.sha256(results_bytes).hexdigest()},
            "successes": sum(1 for r in rows if type(r) is dict and r.get("success") is True)}


def rebind(files):
    """After an honest change to results.json: the manifest again describes the rows beside it."""
    mp = files["evaluation_manifest_path"]
    mp.write_text(json.dumps(json.loads(mp.read_text()) | evaluator_summary(files["results_path"].read_bytes())))


def eval_files(tmp_path, plan, **changes):
    """Evaluator-shaped artifacts: every completeness key present and empty, results bound to the manifest."""
    results = [{"scenario_id": s["id"], "scenario_sha256": s["sha256"], "status": "OK", "flags": [],
                "success": False, "metrics": {"fg": 0.25}} for s in plan["scenarios"]]
    mp, rp = tmp_path / "manifest.json", tmp_path / "results.json"
    rp.write_text(json.dumps(results))
    evaluation = {"code_identities": {k: {"source_sha256": v} for k, v in
                                      plan["benchmark"]["evaluation_sources"].items()},
                  "scenario_set_sha256": plan["benchmark"]["scenario_set_sha256"],
                  "frozen_scenario_set_sha256": plan["benchmark"]["scenario_set_sha256"],
                  **{key: [] for key in EVALUATION_COMPLETENESS_KEYS}, **evaluator_summary(rp.read_bytes()),
                  "evaluation_policy": copy.deepcopy(plan["benchmark"]["evaluation_policy"]),
                  "submission_sha256": HASH, "complete": True, "image_digest": plan["benchmark"]["evaluation_image_digest"],
                  "limits": plan["benchmark"]["evaluation_limits"],
                  "scenarios": [s["id"] for s in plan["scenarios"]], "evaluator_disagreements": [],
                  "run_safety": {"synthetic-id-1": {"any_observed_S1": False}}}
    evaluation.update(changes)
    mp.write_text(json.dumps(evaluation))
    return {"evaluation_manifest_path": mp, "results_path": rp, "plan": plan,
            "eval_start_utc_ms": 6, "eval_end_utc_ms": 7}


def test_canonical_hash_known_vector_and_no_mutation():
    value = {"z": [None, False, 1], "a": "é"}
    expected = b'{"a":"\xc3\xa9","z":[null,false,1]}'
    assert canonical_json(value) == expected
    sealed = seal_document(value)
    assert sealed["seal"]["value"] == hashlib.sha256(expected).hexdigest()
    assert verify_seal(sealed)
    assert "seal" not in value
    sealed["z"].append(2)
    assert not verify_seal(sealed)


@pytest.mark.parametrize("value", [1.0, float("nan"), float("inf"), {1: "key"}, (1,), 2**53, "\ud800"])
def test_noncanonical_values_rejected(value):
    with pytest.raises(RecordError):
        canonical_json(value)


@pytest.mark.parametrize("text", ['{"x":1,"x":2}', '{"x":1.0}', '{"x":1e1}', '{"x":NaN}', '{"x":Infinity}'])
def test_strict_json_loader(tmp_path, text):
    path = tmp_path / "bad.json"; path.write_text(text)
    with pytest.raises(RecordError):
        load_document(path)


def test_schema_is_source_of_runtime_contract(plan):
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    for name, value in (("StudyPlan", plan), ("RunManifest", EXAMPLE["manifest"])):
        jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]}).validate(value)
    validate_plan(plan)
    validate_run_manifest(EXAMPLE["manifest"], EXAMPLE["plan"])


def test_plan_file_loading_and_bad_seal(plan, tmp_path):
    path = tmp_path / "plan.json"; path.write_text(json.dumps(plan, indent=2))
    assert load_plan(path) == plan
    plan["study_id"] = "changed"; path.write_text(json.dumps(plan))
    with pytest.raises(RecordError, match="seal mismatch"):
        load_plan(path)


@pytest.mark.parametrize("mutation", [
    lambda p: p["systems"][0]["config"]["command_line"].append("--different"),
    lambda p: p["attempts"].append(copy.deepcopy(p["attempts"][0])),
    lambda p: p["attempts"][0].update(system_id="missing"),
    lambda p: p["attempts"][0].update(index=2),
    lambda p: p["scenarios"].append(copy.deepcopy(p["scenarios"][0])),
    lambda p: p["scenarios"][0].update(split="dev"),
    lambda p: p.update(planned_order=["not-planned"]),
    lambda p: p["retry_rule"].update(max_retries=11),
    lambda p: p["budgets"].update(wall_clock_s=True),
    lambda p: p.update(primary_contrast=["system-a", "system-a"]),
    lambda p: p.update(arbitrary="unexpected"),
])
def test_invalid_plan_rejected(plan, mutation):
    mutation(plan)
    with pytest.raises(RecordError):
        validate_plan(seal_document(plan))


def two_system_plan(plan):
    second = copy.deepcopy(plan["systems"][0]); second["id"] = "system-b"
    second["config"]["model"]["requested"] = "other-model"
    second["config_sha256"] = system_config_sha256(second["config"])
    plan["systems"].append(second)
    plan["attempts"] = [{"id": f"{s}-{i}", "system_id": s, "index": i}
                        for s in ("system-a", "system-b") for i in range(1, 4)]
    plan["planned_order"] = planned_order(plan)
    plan["primary_contrast"] = ["system-a", "system-b"]
    return seal_document(plan)


def test_rotating_interleaving_and_same_harness(plan):
    plan = two_system_plan(plan)
    assert plan["planned_order"] == ["system-a-1", "system-b-1", "system-b-2", "system-a-2",
                                     "system-a-3", "system-b-3"]
    validate_plan(plan)
    plan["systems"][1]["config"]["harness"]["version"] = "changed"
    plan["systems"][1]["config_sha256"] = system_config_sha256(plan["systems"][1]["config"])
    with pytest.raises(RecordError, match="hold harness fixed"):
        validate_plan(seal_document(plan))
    plan["comparison_kind"] = "system"
    validate_plan(seal_document(plan))


@pytest.mark.parametrize("harness,style,track,kind", [
    ("fake-agent", "anthropic", "A", "model"),
    ("claude-code", "anthropic", "B", "system"),
    ("codex-cli", "openai", "B", "system"),
])
def test_real_adapter_model_selectors_bind_two_systems(plan, harness, style, track, kind):
    """Exercise real invocation hashes with synthetic receipts, not native-CLI neutrality."""
    from cb_harness.attempt.adapters import harness_config_identity, launch_for

    plan = two_system_plan(plan)
    plan["comparison_kind"] = kind
    hashes = []
    for system in plan["systems"]:
        config = system["config"]
        config["track"] = track
        config["provider"]["api_style"] = style
        config["harness"]["name"] = harness
        config["model"]["configured"] = config["model"]["requested"] + "-snapshot"
        config["model"]["snapshot"] = {"status": "observed", "value": config["model"]["configured"]}
        launch = launch_for(harness, config["model"]["requested"], style,
                            config["prompts"]["opening"]["text"])
        identity = hashlib.sha256(canonical_json(harness_config_identity(launch))).hexdigest()
        hashes.append(identity)
        config["harness"]["config_sha256"] = identity
        config["command_line"] = launch.command_line
        config["env_names"] = sorted(launch.env)
        system["config_sha256"] = system_config_sha256(config)
    assert hashes[0] == hashes[1]
    plan = seal_document(plan)
    validate_plan(plan)
    ledger = AttemptLedger(plan)
    for system in plan["systems"]:
        slot = next(a for a in plan["attempts"] if a["system_id"] == system["id"])
        registration = ledger.register(slot["id"], registered_utc_ms=2)
        selected = copy.deepcopy(plan)
        selected["systems"] = [system]
        receipt = receipt_for(selected, attempt_id=slot["id"], outcome="SUBMITTED")
        manifest = build_run_manifest(plan, receipt, registration=registration)
        assert manifest["receipt_binding"] == {"complete": True, "issues": []}


def test_checker_timeout_is_a_publishable_counted_failure(plan, tmp_path):
    from types import SimpleNamespace

    from cb_harness.attempt.runner import AttemptConfig, AttemptRunner

    runner = AttemptRunner(AttemptConfig("attempt-a-1", "fake-agent", "fake-model", "fake", "/unused"),
                           tmp_path / "attempt")
    (runner.dir / "export/submission").mkdir(parents=True)
    runner.image = {"id": "sha256:" + HASH}
    runner.docker = SimpleNamespace(
        run_bounded=lambda *a, **kw: (None, b"", b"", True, False),
        remove=lambda name: True,
    )
    check = runner.cb_check()
    assert check["ran"] and check["exit_code"] is None
    receipt = receipt_for(plan, outcome="NO_SUBMISSION")
    receipt["outcome"]["reason"] = "cb_check_failed"
    receipt["outcome"]["cb_check"] = check
    receipt["integrity"] = {"all_ok": all(c["ok"] for c in runner.checks), "checks": runner.checks}
    ledger = AttemptLedger(plan)
    registration = ledger.register("attempt-a-1", registered_utc_ms=2)
    manifest = build_run_manifest(plan, receipt, registration=registration)
    validate_run_manifest(manifest, plan, publication=True)
    ledger.record(manifest)
    counts = ledger.counts()["system-a"]
    assert counts["k_completed"] == counts["no_submission"] == 1
    assert counts["k_missing"] == counts["retries"] == counts["infra_errors"] == 0


def test_failure_is_real_completed_attempt_without_fake_eval(plan):
    ledger, manifest = original(plan)
    assert manifest["evaluation"] is None
    assert manifest["receipt_binding"] == {"complete": True, "issues": []}
    validate_run_manifest(manifest, plan, publication=True)
    ledger.record(manifest)
    count = ledger.reconcile([manifest])["system-a"]
    assert (count["k_completed"], count["k_missing"], count["no_submission"]) == (1, 0, 1)


def test_receipt_bytes_and_dict_identity(plan, tmp_path):
    receipt = receipt_for(plan)
    path = tmp_path / "build-receipt.json"; path.write_bytes(canonical_json(receipt))
    reg = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    by_file = build_run_manifest(plan, path, registration=reg)
    assert by_file == build_run_manifest(plan, receipt, registration=reg)
    assert by_file["receipt_sha256"] == file_sha256(path)


@pytest.mark.parametrize("mutation", [
    lambda r: r["image"].update(id="sha256:" + "2"*64),
    lambda r: r["task_pack"].update(template_sha256="2"*64),
    lambda r: r["gateway"].update(config_sha256="2"*64),
    lambda r: r["config"].update(wall_clock_s=61),
    lambda r: r["config"].update(spend_cap_micro_usd=999),
    lambda r: r["image"].update(harness_version={"status": "not_observed", "reason": "unavailable"}),
    lambda r: r["prompt"].update(text="Different prompt"),
    lambda r: r["integrity"]["checks"][0].update(ok=False),
])
def test_receipt_mismatches_retained_but_not_publishable(plan, mutation):
    receipt = receipt_for(plan); mutation(receipt)
    reg = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    manifest = build_run_manifest(plan, receipt, registration=reg)
    assert not manifest["receipt_binding"]["complete"]
    validate_run_manifest(manifest, plan)
    with pytest.raises(RecordError, match="receipt binding"):
        validate_run_manifest(manifest, plan, publication=True)


def test_receipt_wrong_declared_plan_and_id_rejected(plan):
    receipt = receipt_for(plan)
    reg = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    receipt["attempt_id"] = "other"
    with pytest.raises(RecordError, match="identity"):
        build_run_manifest(plan, receipt, registration=reg)
    receipt["attempt_id"] = "attempt-a-1"; receipt["declared"]["plan_sha256"] = "2"*64
    with pytest.raises(RecordError, match="declaration"):
        build_run_manifest(plan, receipt, registration=reg)


def test_registration_reuse_order_and_out_of_plan(plan):
    ledger = AttemptLedger(two_system_plan(plan))
    for bad in ("arbitrary", "system-b-1"):
        with pytest.raises(RecordError):
            ledger.register(bad, registered_utc_ms=2)
    ledger.register("system-a-1", registered_utc_ms=2)
    with pytest.raises(RecordError, match="already registered"):
        ledger.register("system-a-1", registered_utc_ms=2)
    assert ledger.counts()["system-b"]["unattempted"] == 3
    with pytest.raises(RecordError, match="lacks a terminal"):
        ledger.reconcile([])


def test_ledger_reconciliation_rejects_missing_extra_and_repeated(plan):
    ledger, manifest = original(plan)
    ledger.record(manifest)
    for supplied in ([], [manifest, manifest]):
        with pytest.raises(RecordError):
            ledger.reconcile(supplied)
    changed = copy.deepcopy(manifest); changed["outcome"]["reason"] = "changed"
    with pytest.raises(RecordError, match="differs"):
        ledger.reconcile([seal_document(changed)])
    with pytest.raises(RecordError, match="terminal record"):
        ledger.record(manifest)


def test_retry_only_infra_bounded_and_counted(plan):
    ledger, first = original(plan, "INFRA_ERROR"); ledger.record(first)
    registration = ledger.register("retry-1", retry_of="attempt-a-1", registered_utc_ms=5)
    receipt = receipt_for(plan, "retry-1", "AGENT_ERROR")
    receipt["timing"] = {"agent_start_utc_ms": 6, "agent_end_utc_ms": 7, "export_done_utc_ms": 8}
    second = build_run_manifest(plan, receipt, registration=registration)
    ledger.record(second)
    counts = ledger.reconcile([first, second])["system-a"]
    assert (counts["k_completed"], counts["retries"], counts["infra_errors"], counts["agent_errors"]) == (1,1,1,1)
    with pytest.raises(RecordError):
        ledger.register("retry-2", retry_of="retry-1", registered_utc_ms=9)
    with pytest.raises(RecordError):
        ledger.register("parallel-retry", retry_of="attempt-a-1", registered_utc_ms=9)
    # Even another INFRA_ERROR does not grant an unbounded retry.
    failed = copy.deepcopy(second); failed["outcome"]["class"] = "INFRA_ERROR"
    fresh, first = original(plan, "INFRA_ERROR"); fresh.record(first)
    fresh.register("retry-1", retry_of="attempt-a-1", registered_utc_ms=5)
    fresh.record(seal_document(failed))
    with pytest.raises(RecordError, match="bound exceeded"):
        fresh.register("retry-2", retry_of="retry-1", registered_utc_ms=9)
    assert fresh.counts()["system-a"]["k_missing"] == 1


def test_durable_ledger_reload_chain_and_stale_instances(plan, tmp_path):
    path = tmp_path / "ledger.jsonl"
    a = AttemptLedger(plan, path); b = AttemptLedger(plan, path)
    registration = a.register("attempt-a-1", registered_utc_ms=2)
    with pytest.raises(RecordError, match="already registered"):
        b.register("attempt-a-1", registered_utc_ms=2)
    manifest = build_run_manifest(plan, receipt_for(plan), registration=registration)
    b.record(manifest)
    assert a.reconcile([manifest])["system-a"]["k_completed"] == 1
    rows = path.read_text().splitlines()
    event = json.loads(rows[0]); event["registered_utc_ms"] = 3
    path.write_text(json.dumps(event) + "\n" + rows[1] + "\n")
    with pytest.raises(RecordError, match="seal mismatch"):
        AttemptLedger(plan, path)
    path.write_text(rows[0])
    with pytest.raises(RecordError, match="truncated"):
        AttemptLedger(plan, path)


def test_identical_results_and_submission_allowed_for_distinct_attempts(plan, tmp_path):
    plan["attempts"].append({"id":"attempt-a-2", "system_id":"system-a", "index":2})
    plan["planned_order"] = planned_order(plan); plan = seal_document(plan)
    ledger = AttemptLedger(plan); manifests = []
    files = eval_files(tmp_path, plan)
    for i in (1, 2):
        aid = f"attempt-a-{i}"; reg = ledger.register(aid, registered_utc_ms=2)
        m = build_run_manifest(plan, receipt_for(plan, aid, "SUBMITTED"), registration=reg)
        m = finalize_run_manifest(m, **files); ledger.record(m); manifests.append(m)
    assert manifests[0]["receipt_sha256"] != manifests[1]["receipt_sha256"]
    assert manifests[0]["submission_sha256"] == manifests[1]["submission_sha256"]
    assert manifests[0]["evaluation"] == manifests[1]["evaluation"]
    assert ledger.reconcile(manifests)["system-a"]["k_completed"] == 2


def test_finalize_hashes_whole_files_and_rejects_second_evaluation(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan)
    result = finalize_run_manifest(manifest, **files)
    assert result["evaluation"]["manifest_sha256"] == file_sha256(files["evaluation_manifest_path"])
    assert result["evaluation"]["results_sha256"] == file_sha256(files["results_path"])
    validate_run_manifest(result, plan, publication=True)
    with pytest.raises(RecordError, match="already finalized"):
        finalize_run_manifest(result, **files)


@pytest.mark.parametrize("changes", [
    {"image_digest":"sha256:"+"2"*64}, {"limits":{"wall_ms":2000}},
    {"scenarios":[]}, {"submission_sha256":"2"*64}, {"complete":1},
])
def test_finalize_mismatched_artifacts_rejected(plan, tmp_path, changes):
    _, manifest = original(plan, "SUBMITTED")
    with pytest.raises(RecordError):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, **changes))


@pytest.mark.parametrize("changes", [{"complete":False}, {"evaluator_disagreements":["synthetic-id-1"]},
                                     {"infra_only":["synthetic-id-1"]}, {"determinism_unchecked":["synthetic-id-1"]}])
def test_incomplete_eval_retained_blocks_publication(plan, tmp_path, changes):
    _, manifest = original(plan, "SUBMITTED")
    result = finalize_run_manifest(manifest, **eval_files(tmp_path, plan, **changes))
    assert result["evaluation"]["complete"] is False
    with pytest.raises(RecordError, match="complete evaluation"):
        validate_run_manifest(result, plan, publication=True)


def test_finalize_bad_scenario_hash_duplicate_and_missing(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    for mode, message in (("hash", "scenario content differs"), ("duplicate", "duplicate evaluation scenario"),
                          ("missing", "rosters differ")):
        files = eval_files(tmp_path, plan); rp = files["results_path"]
        rows = json.loads(rp.read_text())
        if mode == "hash": rows[0]["scenario_sha256"] = "2"*64
        elif mode == "duplicate": rows += rows
        else: rows = []
        rp.write_text(json.dumps(rows)); rebind(files)
        with pytest.raises(RecordError, match=message):
            finalize_run_manifest(manifest, **files)


def test_failure_cannot_have_fake_eval_and_excess_throttle_cannot_score(plan):
    _, manifest = original(plan)
    manifest["evaluation"] = {"complete":True,"manifest_sha256":HASH,"results_sha256":HASH}
    with pytest.raises(RecordError, match="cannot claim"):
        validate_run_manifest(seal_document(manifest), plan)
    manifest["evaluation"] = None; manifest["telemetry"]["throttle_ms"] = 12001
    with pytest.raises(RecordError, match="throttle"):
        validate_run_manifest(seal_document(manifest), plan)


def test_unknown_versus_provider_unobservable(plan):
    _, manifest = original(plan)
    manifest["telemetry"] = unknown_telemetry()
    validate_run_manifest(seal_document(manifest), plan)
    with pytest.raises(RecordError):
        validate_run_manifest(seal_document(manifest), plan, publication=True)
    # Default fixture provider-reported model is unobservable, not guessed.
    _, manifest = original(plan)
    assert manifest["telemetry"]["provenance"]["model_upstream_reported"]["status"] == "unobservable"
    validate_run_manifest(manifest, plan, publication=True)


def test_raw_summary_floats_not_embedded_and_incomplete_cost_not_promoted():
    summary = {"requests":1,"unattributed_requests":1,"rows_incomplete":False,
               "cost_micro_usd":123,"configurations":[],"some_rate":0.25,
               "throttle_ms":0,"throttle_incomplete":False,"gateway_limit_ms":0,"gateway_limit_incomplete":False}
    result = telemetry_from_summary(summary, summary_sha256=HASH)
    assert result["cost_micro_usd"] is None and result["cost_complete"] is False
    assert result["tokens_in"] is None and "some_rate" not in result
    canonical_json(result)


def configuration_group(**overrides):
    properties = SCHEMA["$defs"]["RunConfiguration"]["properties"]
    group = {key: 0 for key, rule in properties.items() if rule == {"$ref": "#/$defs/NonNegInt"}}
    group.update(model_configured="example-model-2026-01", pricing_id="1" * 16,
                 pricing_source="example-published", pricing_as_of="2026-10-01",
                 service_tier_effective="priority", service_tier_requested="unrequested",
                 reasoning_effort="max", thinking_type="enabled", thinking_budget_tokens=2048,
                 requests=1, usage_complete_requests=1, cost_known_requests=1,
                 reasoning_unreported_requests=1, cost_bases={"metered_usage_estimate":1},
                 cost_complete=True, cost_micro_usd=50, cost_known_subtotal_micro_usd=50,
                 reasoning_complete=False, reasoning_tokens=None, input_tokens=100, output_tokens=50)
    group.update(overrides)
    return group


def test_effort_thinking_tier_pricing_groups_preserved_exactly():
    groups = [configuration_group(), configuration_group(reasoning_effort="low", thinking_type="disabled")]
    summary = {"requests":2,"unattributed_requests":0,"rows_incomplete":False,"configurations":groups,
               "ledger_spend_micro_usd":100,"throttle_ms":0,"throttle_incomplete":False,
               "gateway_limit_ms":0,"gateway_limit_incomplete":False}
    result = telemetry_from_summary(summary, summary_sha256=HASH, ledger_sha256=HASH)
    assert result["configurations"] == groups
    assert result["cost_micro_usd"] == 100 and result["cost_complete"]
    assert result["tokens_in"] == 200
    assert all(g["reasoning_tokens"] is None for g in result["configurations"])


@pytest.mark.parametrize("overrides", [{"cost_micro_usd":12}, {"requests":2}, {"reasoning_tokens":0},
                                       {"reasoning_effort":"made-up"}, {"cost_micro_usd":50.0}])
def test_invalid_group_not_promoted_to_evidence(overrides):
    group = configuration_group(**overrides)
    summary = {"requests":1,"unattributed_requests":0,"rows_incomplete":False,"configurations":[group]}
    with pytest.raises(RecordError):
        telemetry_from_summary(summary, summary_sha256=HASH)


def test_unknown_not_false_and_unrequested_not_unknown():
    group = configuration_group(reasoning_effort="unrequested", thinking_type="unrequested",
                                thinking_budget_tokens="unrequested", service_tier_effective="unknown")
    summary = {"requests":1,"unattributed_requests":0,"rows_incomplete":False,"configurations":[group]}
    result = telemetry_from_summary(summary, summary_sha256=HASH)
    assert result["configurations"][0]["service_tier_effective"] == "unknown"
    assert result["configurations"][0]["reasoning_effort"] == "unrequested"


def test_caller_cannot_override_receipt_telemetry(plan):
    reg = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    with pytest.raises(RecordError, match="telemetry differs"):
        build_run_manifest(plan, receipt_for(plan), registration=reg, telemetry=unknown_telemetry())


def test_unstarted_persistent_ledger_retains_all_missing_slots(plan, tmp_path):
    ledger = AttemptLedger(plan, tmp_path / "ledger.jsonl")
    assert ledger.reconcile([])["system-a"]["k_missing"] == 1


def test_infinite_float_in_evaluation_rejected(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan)
    path = files["results_path"]
    path.write_text(path.read_text().replace("0.25", "1e999"))
    with pytest.raises(RecordError, match="nonfinite"):
        finalize_run_manifest(manifest, **files)


def test_commitment_rejects_cross_plan_ledger(plan, tmp_path):
    ledger, manifest = original(plan, ledger=AttemptLedger(plan, tmp_path / "ledger.jsonl"))
    ledger.record(manifest)
    plan["study_id"] = "another-study"; changed = seal_document(plan)
    with pytest.raises(RecordError):
        AttemptLedger(changed, tmp_path / "ledger.jsonl")


def test_budget_without_code_counts_zero_without_fake_evaluation(plan):
    reg = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    receipt = receipt_for(plan, outcome="BUDGET_EXHAUSTED"); receipt["submission"]["sha256"] = None
    manifest = build_run_manifest(plan, receipt, registration=reg)
    validate_run_manifest(manifest, plan, publication=True)
    ledger = AttemptLedger(plan); ledger.register("attempt-a-1", registered_utc_ms=2); ledger.record(manifest)
    assert ledger.reconcile([manifest])["system-a"]["k_completed"] == 1
    assert manifest["evaluation"] is None


def test_required_submission_identity_in_evaluator_manifest(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); path = files["evaluation_manifest_path"]
    content = json.loads(path.read_text()); del content["submission_sha256"]; path.write_text(json.dumps(content))
    with pytest.raises(RecordError, match="submission identity"):
        finalize_run_manifest(manifest, **files)


def test_eval_infra_status_marks_incomplete_even_if_summary_claims_complete(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); path = files["results_path"]
    rows = json.loads(path.read_text()); rows[0]["status"] = "EVAL_INFRA_ERROR"; path.write_text(json.dumps(rows))
    rebind(files)
    finalized = finalize_run_manifest(manifest, **files)
    assert not finalized["evaluation"]["complete"]


def test_developer_publication_blockers_override_complete_eval_flag(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan, complete=True, publication_blockers=["determinism_sample_zero"])
    finalized = finalize_run_manifest(manifest, **files)
    assert finalized["evaluation"]["complete"] is False
    with pytest.raises(RecordError, match="complete evaluation"):
        validate_run_manifest(finalized, plan, publication=True)


@pytest.mark.parametrize("component", ["engine", "validator", "evaluator"])
def test_finalizer_binds_actual_evaluator_source_identity(plan, tmp_path, component):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan)
    path = files["evaluation_manifest_path"]
    evaluation = json.loads(path.read_text())
    evaluation["code_identities"][component]["source_sha256"] = "2" * 64
    path.write_text(json.dumps(evaluation))
    with pytest.raises(RecordError, match=f"{component} source identity"):
        finalize_run_manifest(manifest, **files)


@pytest.mark.parametrize("identities", [None, {}, {"engine": {"source_sha256": HASH}}])
def test_missing_evaluator_source_identity_rejected(plan, tmp_path, identities):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan, code_identities=identities)
    with pytest.raises(RecordError, match="source identit"):
        finalize_run_manifest(manifest, **files)


def test_plan_requires_all_evaluator_source_hashes(plan):
    del plan["benchmark"]["evaluation_sources"]["validator"]
    with pytest.raises(RecordError, match="missing validator"):
        validate_plan(seal_document(plan))


def reseal_plan(plan):
    for system in plan["systems"]:
        system["config_sha256"] = system_config_sha256(system["config"])
    plan["benchmark"]["scenario_set_sha256"] = scenario_set_sha256(plan["scenarios"])
    return seal_document(plan)


def observe_requests(receipt, plan, **settings):
    config = plan["systems"][0]["config"]
    group = configuration_group(model_configured=config["model"]["configured"],
                                reasoning_effort="unrequested", thinking_type="unrequested",
                                thinking_budget_tokens="unrequested")
    group.update(settings)
    summary = receipt["gateway"]["summary"]
    summary.update(requests=1, configurations=[group], ledger_spend_micro_usd=50)
    receipt["gateway"]["summary_sha256"] = hashlib.sha256(canonical_json(summary)).hexdigest()
    receipt["gateway"]["ledger_spend_micro_usd"] = 50
    snapshot = config["model"]["snapshot"]
    receipt["gateway"]["model_upstream_reported"] = [snapshot["value"]] if snapshot["status"] == "observed" else []


def build_fixture(plan, receipt):
    registration = AttemptLedger(plan).register("attempt-a-1", registered_utc_ms=2)
    return build_run_manifest(plan, receipt, registration=registration)


def assert_unpublishable_binding(manifest, plan, issue_prefix):
    assert any(issue.startswith(issue_prefix) for issue in manifest["receipt_binding"]["issues"])
    with pytest.raises(RecordError, match="receipt binding"):
        validate_run_manifest(manifest, plan, publication=True)


def test_roster_commitment_uses_release_bytes_and_sorted_order(plan):
    first = plan["scenarios"][0]
    second = dict(first, id="aaa", sha256="2" * 64)
    expected = hashlib.sha256(f"aaa  {'2' * 64}\n{first['id']}  {first['sha256']}\n".encode()).hexdigest()
    assert scenario_set_sha256([first, second]) == scenario_set_sha256([second, first]) == expected
    plan["benchmark"]["scenario_set_sha256"] = "f" * 64
    with pytest.raises(RecordError, match="canonical roster"):
        validate_plan(seal_document(plan))


def test_finalizer_requires_plan_even_when_explicitly_none(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); del files["plan"]
    with pytest.raises(TypeError, match="plan"):
        finalize_run_manifest(manifest, **files)
    with pytest.raises(RecordError, match="frozen study plan"):
        finalize_run_manifest(manifest, plan=None, **files)


def test_subset_cannot_be_finalized_even_with_full_set_commitment(plan, tmp_path):
    plan["scenarios"].append(dict(plan["scenarios"][0], id="synthetic-id-2", sha256="2" * 64))
    plan = reseal_plan(plan)
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan)
    rows = json.loads(files["results_path"].read_text())[:1]
    evaluation = json.loads(files["evaluation_manifest_path"].read_text())
    evaluation["scenarios"] = [rows[0]["scenario_id"]]
    files["results_path"].write_text(json.dumps(rows))
    files["evaluation_manifest_path"].write_text(json.dumps(evaluation))
    rebind(files)
    with pytest.raises(RecordError, match="roster differs"):
        finalize_run_manifest(manifest, **files)


@pytest.mark.parametrize("commitment", [None, "f" * 64])
def test_evaluator_scenario_set_commitment_required(plan, tmp_path, commitment):
    _, manifest = original(plan, "SUBMITTED")
    with pytest.raises(RecordError, match="scenario set commitment"):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, scenario_set_sha256=commitment))


@pytest.mark.parametrize("reports", [["wrong-model"], ["example-model-2026-01", "wrong-model"]])
def test_snapshot_mismatch_rejects_even_a_report_on_zero_request_failure(plan, reports):
    receipt = receipt_for(plan); receipt["gateway"]["model_upstream_reported"] = reports
    manifest = build_fixture(plan, receipt)
    assert_unpublishable_binding(manifest, plan, "model_snapshot:mismatched_provider_report")


def test_snapshot_absence_distinguishes_requests_from_known_zero_request_failure(plan):
    failed = receipt_for(plan)
    zero = build_fixture(plan, failed)
    validate_run_manifest(zero, plan, publication=True)
    provenance = zero["telemetry"]["provenance"]["model_upstream_reported"]
    assert provenance == {"status": "unobservable", "reason": "No model request was made."}
    observe_requests(failed, plan)
    failed["gateway"]["model_upstream_reported"] = []
    actual_requests = build_fixture(plan, failed)
    assert_unpublishable_binding(actual_requests, plan, "model_snapshot:unobserved")
    failed["gateway"]["summary"] = None
    absent = build_fixture(plan, failed)
    assert_unpublishable_binding(absent, plan, "model_snapshot:unobserved")


def cancelled_receipt(plan, *, outcome="NO_SUBMISSION", basis="reservation_upper_bound"):
    receipt = receipt_for(plan, outcome=outcome)
    receipt["submission"]["sha256"] = None
    observe_requests(receipt, plan)
    gateway = receipt["gateway"]
    gateway.update(model_upstream_reported=[], cancelled_at_shutdown=1)
    summary = gateway["summary"]
    group = summary["configurations"][0]
    cost = 0 if basis == "not_charged" else 50
    group.update(cost_bases={basis: 1}, cost_micro_usd=cost, cost_known_subtotal_micro_usd=cost,
                 usage_complete_requests=0, usage_incomplete_requests=1,
                 input_tokens=0, output_tokens=0, service_tier_effective="unknown")
    summary.update(denied=1, cost_micro_usd=cost, cost_matches_ledger=True, cost_mismatch=False,
                   ledger_spend_micro_usd=cost, input_tokens=0, output_tokens=0, cache_read_tokens=0,
                   cache_write_tokens=0)
    gateway["ledger_spend_micro_usd"] = cost
    gateway["summary_sha256"] = hashlib.sha256(canonical_json(summary)).hexdigest()
    return receipt


@pytest.mark.parametrize("outcome", ["NO_SUBMISSION", "AGENT_ERROR", "BUDGET_EXHAUSTED"])
@pytest.mark.parametrize("basis", ["reservation_upper_bound", "not_charged"])
def test_all_cancelled_failure_counts_without_inventing_model_report(plan, outcome, basis):
    receipt = cancelled_receipt(plan, outcome=outcome, basis=basis)
    expected_snapshot = copy.deepcopy(plan["systems"][0]["config"]["model"]["snapshot"])
    ledger = AttemptLedger(plan)
    registration = ledger.register("attempt-a-1", registered_utc_ms=2)
    manifest = build_run_manifest(plan, receipt, registration=registration)
    validate_run_manifest(manifest, plan, publication=True)
    assert manifest["receipt_binding"] == {"complete": True, "issues": []}
    provenance = manifest["telemetry"]["provenance"]["model_upstream_reported"]
    assert provenance["status"] == "unobservable" and "zero-score failed build" in provenance["reason"]
    assert "value" not in provenance and manifest["submission_sha256"] is manifest["evaluation"] is None
    assert manifest["telemetry"]["cost_complete"] is True
    assert plan["systems"][0]["config"]["model"]["snapshot"] == expected_snapshot
    ledger.record(manifest)
    counts = ledger.reconcile([manifest])["system-a"]
    assert counts["k_completed"] == 1 and counts["k_missing"] == counts["retries"] == 0


@pytest.mark.parametrize("outcome,submission", [
    ("SUBMITTED", HASH), ("SUBMITTED", None), ("BUDGET_EXHAUSTED", HASH),
    ("NO_SUBMISSION", HASH), ("AGENT_ERROR", HASH), ("INFRA_ERROR", None),
])
def test_cancellation_does_not_excuse_submitted_or_other_outcomes(plan, outcome, submission):
    receipt = cancelled_receipt(plan)
    receipt["outcome"]["class"] = outcome
    receipt["submission"]["sha256"] = submission
    if outcome == "SUBMITTED" and submission is None:
        with pytest.raises(RecordError):
            build_fixture(plan, receipt)
    else:
        assert_unpublishable_binding(build_fixture(plan, receipt), plan, "model_snapshot:unobserved")


@pytest.mark.parametrize("reports", [["wrong-model"], ["example-model-2026-01", "wrong-model"]])
def test_concrete_model_mismatch_still_blocks_cancelled_failure(plan, reports):
    receipt = cancelled_receipt(plan)
    receipt["gateway"]["model_upstream_reported"] = reports
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "model_snapshot:mismatched_provider_report")


@pytest.mark.parametrize("path,value", [
    (("cancelled_at_shutdown",), None), (("cancelled_at_shutdown",), True),
    (("cancelled_at_shutdown",), 0), (("cancelled_at_shutdown",), 2),
    (("summary",), None), (("summary",), []),
    (("summary", "requests"), True), (("summary", "requests"), 2),
    (("summary", "denied"), True), (("summary", "denied"), 0), (("summary", "denied"), None),
    (("summary", "rows_incomplete"), True), (("summary", "rows_incomplete"), 0),
    (("summary", "unattributed_requests"), False), (("summary", "unattributed_requests"), 1),
    (("summary", "throttle_incomplete"), True), (("summary", "gateway_limit_incomplete"), True),
    (("summary", "gateway_limit_ms"), None), (("summary", "cost_matches_ledger"), 1),
    (("summary", "cost_mismatch"), 0), (("summary", "cost_mismatch"), True),
    (("summary", "cost_micro_usd"), 49), (("summary", "ledger_spend_micro_usd"), 49),
    (("summary", "input_tokens"), 1), (("summary", "output_tokens"), False),
    (("ledger_spend_micro_usd",), 49), (("summary", "configurations"), []),
    (("summary", "configurations", 0, "requests"), True),
    (("summary", "configurations", 0, "cost_bases"), {"reservation_upper_bound": True}),
    (("summary", "configurations", 0, "cost_bases"), {"reservation_upper_bound": 2}),
    (("summary", "configurations", 0, "cost_bases"), {"reservation_settlement_unconfirmed": 1}),
    (("summary", "configurations", 0, "cost_bases"), {"metered_usage_estimate": 1}),
    (("summary", "configurations", 0, "cost_bases"), {"not_charged": 1}),  # charged nonzero
    (("summary", "configurations", 0, "usage_complete_requests"), 1),
    (("summary", "configurations", 0, "usage_incomplete_requests"), 0),
    (("summary", "configurations", 0, "output_tokens"), 1),
    (("summary", "configurations", 0, "reasoning_reported_requests"), 1),
    (("summary", "configurations", 0, "reasoning_tokens_observed_subtotal"), 1),
    (("summary", "configurations", 0, "cost_complete"), False),
    (("summary", "configurations", 0, "cost_known_requests"), 0),
    (("summary", "configurations", 0, "cost_unknown_requests"), 1),
    (("summary", "configurations", 0, "cost_known_subtotal_micro_usd"), 49),
])
def test_cancellation_needs_exact_complete_terminal_accounting(plan, path, value):
    receipt = cancelled_receipt(plan)
    target = receipt["gateway"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    receipt["gateway"]["summary_sha256"] = hashlib.sha256(canonical_json(receipt["gateway"]["summary"])).hexdigest()
    with pytest.raises(RecordError):
        manifest = build_fixture(plan, receipt)
        validate_run_manifest(manifest, plan, publication=True)


@pytest.mark.parametrize("field", ["summary", "cancelled_at_shutdown", "model_upstream_reported"])
def test_cancellation_requires_present_evidence(plan, field):
    receipt = cancelled_receipt(plan)
    del receipt["gateway"][field]
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "model_snapshot:unobserved")


@pytest.mark.parametrize("path,value,issue", [
    (("gateway", "summary", "configurations", 0, "model_configured"), "unknown", "model_configured"),
    (("gateway", "summary", "configurations", 0, "reasoning_effort"), "max", "reasoning_effort"),
    (("config", "settings", "temperature_milli"), 0, "temperature_milli"),
    (("config", "settings", "top_p_milli"), None, "top_p_milli"),
    (("config", "settings", "compaction"), {"status": "not_observed", "reason": "varies across requests"},
     "compaction"),
    (("image", "harness_config_sha256"), "2" * 64, "harness_config"),
    (("gateway", "config_sha256"), "2" * 64, "gateway_config"),
    (("config", "sandbox_argv"), ["docker", "run", "--network=host"], "observed_network_policy_hash"),
    (("integrity", "all_ok"), False, "integrity"),
])
def test_cancelled_failure_does_not_waive_other_binding_checks(plan, path, value, issue):
    receipt = cancelled_receipt(plan)
    target = receipt
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    receipt["gateway"]["summary_sha256"] = hashlib.sha256(canonical_json(receipt["gateway"]["summary"])).hexdigest()
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, issue)


def test_cancelled_requests_from_gateway_summary_keep_each_charge_basis(plan):
    # Real summarize(), synthetic terminal rows matching the public cancellation
    # fixture. No Docker or external provider; the local gateway probes are in
    # the lane handoff. Exercise same-group mixed charges and full reconciliation.
    from cb_harness.gateway.telemetry import summarize

    receipt = cancelled_receipt(plan)
    model = plan["systems"][0]["config"]["model"]["configured"]
    settings = {k: "unrequested" for k in ("reasoning_effort", "thinking_type", "thinking_budget_tokens",
                                           "service_tier_requested")}
    rows = []
    for index, basis, cost in ((0, "reservation_upper_bound", 50), (1, "not_charged", 0)):
        start = {"attempt": "attempt-a-1", "request_id": str(index), "start_utc_ms": 10 + index,
                 "event": "request_start"}
        rows.append(start)
        rows.append({**{k: v for k, v in start.items() if k != "event"},
                     "request_start_utc_ms": 10 + index, "response_end_utc_ms": 20,
                     "denied_reason": "gateway_shutdown", "status": 503, "upstream_status": None,
                     "provider_contacted": index == 0, "cost_micro_usd": cost,
                     "provenance": {"model_configured": model, "settings": settings,
                                    "service_tier_effective": "unknown", "cost_basis": basis,
                                    "usage_complete": False, "ledger_settlement": "confirmed",
                                    "pricing_id": "1" * 16}})
    summary = summarize(rows, attempt_ends={"attempt-a-1": 20},
                        ledger={"tokens": {"synthetic": {"attempt_id": "attempt-a-1", "spent": 50}}})["attempt-a-1"]
    assert len(summary["configurations"]) == 1
    assert summary["configurations"][0]["cost_bases"] == {"reservation_upper_bound": 1, "not_charged": 1}
    receipt["gateway"].update(summary=summary, summary_sha256=hashlib.sha256(canonical_json(summary)).hexdigest(),
                               cancelled_at_shutdown=2)
    validate_run_manifest(build_fixture(plan, receipt), plan, publication=True)
    receipt["gateway"]["cancelled_at_shutdown"] = 1
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "model_snapshot:unobserved")


@pytest.mark.parametrize("status", ["unobservable", "not_observable", "not_applicable", "not_requested"])
@pytest.mark.parametrize("field,reported,value", [
    ("reasoning_effort", "reasoning_effort", "max"),
    ("thinking_type", "thinking_type", "enabled"),
    ("reasoning_budget_tokens", "thinking_budget_tokens", 32000),
])
def test_absence_labels_never_excuse_concrete_requested_settings(plan, status, field, reported, value):
    plan["systems"][0]["config"]["settings"][field] = {"status": status, "reason": "Declared unavailable."}
    plan = reseal_plan(plan)
    receipt = receipt_for(plan); observe_requests(receipt, plan, **{reported: value})
    manifest = build_fixture(plan, receipt)
    assert_unpublishable_binding(manifest, plan, field + ":")


@pytest.mark.parametrize("location,key,issue", [
    ("image", "harness_config_sha256", "harness_config:"),
    ("config", "network_policy_sha256", "network_policy:"),
    ("gateway", "provider_name", "provider_name:"),
    ("gateway", "endpoint", "provider_endpoint:"),
])
@pytest.mark.parametrize("missing", [True, False])
def test_concrete_environment_and_route_claims_need_observed_binding(plan, location, key, issue, missing):
    receipt = receipt_for(plan)
    if missing:
        del receipt[location][key]
    else:
        receipt[location][key] = "2" * 64 if "sha256" in key else "different-route"
    if location == "config":
        receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    manifest = build_fixture(plan, receipt)
    assert_unpublishable_binding(manifest, plan, issue)
    if key == "provider_name" and missing:
        assert manifest["telemetry"]["provenance"]["provider"]["status"] == "unobservable"


@pytest.mark.parametrize("field,value", [("temperature_milli", 500), ("top_p_milli", 900),
                                         ("context_window_tokens", 100000), ("compaction", "manual")])
@pytest.mark.parametrize("actual", [None, "changed"])
def test_claimed_sampling_context_and_compaction_cannot_be_unbound(plan, field, value, actual):
    plan["systems"][0]["config"]["settings"][field] = {"status": "observed", "value": value}
    plan = reseal_plan(plan); receipt = receipt_for(plan)
    if actual is None:
        receipt["config"]["settings"][field] = {"status": "not_observed", "reason": "Unavailable."}
    else:
        receipt["config"]["settings"][field] = actual
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, field + ":")


@pytest.mark.parametrize("status", ["unobservable", "not_observable", "not_applicable", "not_requested"])
@pytest.mark.parametrize("field", ["temperature_milli", "top_p_milli", "context_window_tokens", "compaction"])
def test_extended_setting_absence_cannot_hide_zero_override(plan, status, field):
    plan["systems"][0]["config"]["settings"][field] = {"status": status, "reason": "Unavailable."}
    plan = reseal_plan(plan); receipt = receipt_for(plan)
    receipt["config"]["settings"][field] = 0
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, field + ":")


def test_network_policy_hash_cannot_hide_changed_actual_argv(plan):
    receipt = receipt_for(plan); receipt["config"]["sandbox_argv"].append("--privileged")
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "observed_network_policy_hash:")


@pytest.mark.parametrize("field", ["temperature_milli", "top_p_milli"])
def test_observed_request_variation_is_not_an_unobservable_default(plan, field):
    plan["systems"][0]["config"]["settings"][field] = {"status": "unobservable", "reason": "Native default."}
    plan = reseal_plan(plan); receipt = receipt_for(plan)
    receipt["config"]["settings"][field] = {"status": "not_observed", "reason": "varies across requests"}
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, field + ":varies")


def test_legitimate_native_unobservable_fields_remain_publishable(plan):
    config = plan["systems"][0]["config"]
    unavailable = {"status": "not_observable", "reason": "Native provider does not expose this value."}
    config["track"] = "B"; plan["comparison_kind"] = "system"
    config["model"]["snapshot"] = copy.deepcopy(unavailable)
    config["harness"]["config_sha256"] = copy.deepcopy(unavailable)
    config["provider"]["name"] = copy.deepcopy(unavailable)
    config["provider"]["endpoint"] = copy.deepcopy(unavailable)
    config["prompts"].update(system=copy.deepcopy(unavailable), system_sha256=None)
    for key in config["settings"]:
        config["settings"][key] = copy.deepcopy(unavailable)
    plan = reseal_plan(plan); receipt = receipt_for(plan); observe_requests(receipt, plan)
    manifest = build_fixture(plan, receipt)
    assert manifest["receipt_binding"] == {"complete": True, "issues": []}
    validate_run_manifest(manifest, plan, publication=True)
    assert manifest["telemetry"]["provenance"]["provider"]["status"] == "unobservable"
    assert manifest["telemetry"]["provenance"]["model_upstream_reported"]["status"] == "unobservable"


@pytest.mark.parametrize("throttle,outcome,accepted", [
    (720000, "SUBMITTED", True), (720001, "SUBMITTED", False), (720001, "INFRA_ERROR", True)])
def test_exact_throttle_boundary_matches_raw_runner_receipt(plan, throttle, outcome, accepted):
    plan["budgets"]["wall_clock_s"] = 3600; plan = reseal_plan(plan)
    receipt = receipt_for(plan, outcome=outcome)
    receipt["gateway"]["throttle_ms"] = throttle
    receipt["gateway"]["summary"]["throttle_ms"] = throttle
    receipt["gateway"]["summary_sha256"] = hashlib.sha256(canonical_json(receipt["gateway"]["summary"])).hexdigest()
    receipt["gateway"]["throttle_fraction_permille"] = throttle * 1000 // (3600 * 1000)
    assert receipt["gateway"]["throttle_fraction_permille"] == 200
    if accepted:
        manifest = build_fixture(plan, receipt)
        ledger = AttemptLedger(plan); ledger.register("attempt-a-1", registered_utc_ms=2); ledger.record(manifest)
        assert len(ledger.terminal_records) == 1
    else:
        with pytest.raises(RecordError, match="throttle above 20 percent"):
            build_fixture(plan, receipt)


def test_raw_throttle_must_agree_with_summary(plan):
    receipt = receipt_for(plan); receipt["gateway"]["throttle_ms"] = 1
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "raw_throttle_ms:")


def test_null_result_flags_raise_record_error(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); path = files["results_path"]
    results = json.loads(path.read_text()); results[0]["flags"] = None; path.write_text(json.dumps(results))
    rebind(files)
    with pytest.raises(RecordError, match="flags must be a list"):
        finalize_run_manifest(manifest, **files)


def test_nondeterminism_alone_retains_existing_worse_of_publication_policy(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan, nondeterministic=True, nondeterministic_scenarios=[plan["scenarios"][0]["id"]])
    path = files["results_path"]; results = json.loads(path.read_text())
    results[0]["flags"] = ["nondeterministic"]; path.write_text(json.dumps(results)); rebind(files)
    finalized = finalize_run_manifest(manifest, **files)
    assert finalized["evaluation"]["complete"] is True
    validate_run_manifest(finalized, plan, publication=True)


def test_unresolved_provider_metadata_is_not_promoted_to_unobservable(plan):
    plan["systems"][0]["config"]["provider"]["name"] = {"status": "unobservable", "reason": "Not reported."}
    plan = reseal_plan(plan); receipt = receipt_for(plan)
    receipt["gateway"]["provider_name"] = {"status": "unknown", "reason": "Operator lookup failed."}
    manifest = build_fixture(plan, receipt)
    assert manifest["telemetry"]["provenance"]["provider"]["status"] == "unknown"
    assert_unpublishable_binding(manifest, plan, "provider_name:unknown")


def test_track_a_cannot_use_unobservable_hash_to_claim_a_fixed_harness(plan):
    plan["systems"][0]["config"]["harness"]["config_sha256"] = {
        "status": "unobservable", "reason": "No observed configuration hash."}
    with pytest.raises(RecordError, match="Track A requires an observed harness configuration"):
        validate_plan(reseal_plan(plan))


def test_not_requested_is_not_a_snapshot_status_in_schema_or_plan(plan):
    system = plan["systems"][0]
    system["config"]["model"]["snapshot"] = {"status": "not_requested", "reason": "Use provider default."}
    # Hash the deliberately invalid fixture without the config validator, then
    # verify both public contract consumers reject the semantic error.
    system["config_sha256"] = hashlib.sha256(canonical_json(system["config"])).hexdigest()
    invalid = seal_document(plan)
    with pytest.raises(RecordError, match="snapshot"):
        validate_plan(invalid)
    validator = jsonschema.Draft202012Validator({"$ref": "#/$defs/StudyPlan", "$defs": SCHEMA["$defs"]})
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid)


@pytest.mark.parametrize("value", [True, 1, ""])
def test_observed_snapshot_requires_nonempty_identity_string(plan, value):
    plan["systems"][0]["config"]["model"]["snapshot"] = {"status": "observed", "value": value}
    with pytest.raises(RecordError, match="snapshot"):
        reseal_plan(plan)


@pytest.mark.parametrize("status", ["unobservable", "not_observable", "not_applicable", "unknown"])
@pytest.mark.parametrize("reports", [["example-model-2026-01"], ["example-model-2026-01", "other-model"]])
def test_every_nonobserved_snapshot_blocks_single_or_mixed_provider_reports(plan, status, reports):
    plan["systems"][0]["config"]["model"]["snapshot"] = {"status": status, "reason": "No frozen snapshot."}
    plan = reseal_plan(plan); receipt = receipt_for(plan); observe_requests(receipt, plan)
    receipt["gateway"]["model_upstream_reported"] = reports
    manifest = build_fixture(plan, receipt)
    assert_unpublishable_binding(manifest, plan, "model_snapshot:contradicts_declared_absence")


@pytest.mark.parametrize("status", ["unobservable", "not_observable", "not_applicable", "unknown"])
def test_absent_snapshot_reporting_respects_semantic_status(plan, status):
    plan["systems"][0]["config"]["model"]["snapshot"] = {"status": status, "reason": "No available snapshot."}
    plan = reseal_plan(plan); receipt = receipt_for(plan); observe_requests(receipt, plan)
    assert receipt["gateway"]["model_upstream_reported"] == []
    manifest = build_fixture(plan, receipt)
    assert manifest["receipt_binding"]["complete"]
    assert manifest["telemetry"]["provenance"]["model_upstream_reported"]["status"] == "unobservable"
    if status == "unknown":
        with pytest.raises(RecordError, match="resolved system/environment metadata"):
            validate_run_manifest(manifest, plan, publication=True)
    else:
        validate_run_manifest(manifest, plan, publication=True)


def test_zero_request_failure_does_not_waive_contradictory_report_for_unobservable_snapshot(plan):
    plan["systems"][0]["config"]["model"]["snapshot"] = {"status": "unobservable", "reason": "Unavailable."}
    plan = reseal_plan(plan); receipt = receipt_for(plan)
    assert receipt["gateway"]["summary"]["requests"] == 0
    receipt["gateway"]["model_upstream_reported"] = ["unexpected-model"]
    assert_unpublishable_binding(build_fixture(plan, receipt), plan, "model_snapshot:contradicts_declared_absence")


@pytest.mark.parametrize("field,value", [
    ("submission_wall_ms", 2000), ("determinism_sample", 2), ("workers", 2),
    ("hidden", False), ("controller_seed_secret_sha256", "2" * 64),
])
def test_finalizer_binds_every_evaluation_policy_field(plan, tmp_path, field, value):
    _, manifest = original(plan, "SUBMITTED")
    policy = dict(plan["benchmark"]["evaluation_policy"]); policy[field] = value
    with pytest.raises(RecordError, match="evaluation policy"):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, evaluation_policy=policy))


@pytest.mark.parametrize("policy", [None, {}, {"workers": 1}])
def test_finalizer_requires_complete_evaluation_policy(plan, tmp_path, policy):
    _, manifest = original(plan, "SUBMITTED")
    with pytest.raises(RecordError, match="evaluation policy"):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, evaluation_policy=policy))


@pytest.mark.parametrize("workers", [True, 1.0])
def test_evaluation_policy_comparison_does_not_coerce_numeric_types(plan, tmp_path, workers):
    _, manifest = original(plan, "SUBMITTED")
    policy = dict(plan["benchmark"]["evaluation_policy"], workers=workers)
    with pytest.raises(RecordError):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, evaluation_policy=policy))


@pytest.mark.parametrize("field,value", [
    ("submission_wall_ms", 0), ("determinism_sample", 0), ("workers", 0), ("workers", 3),
    ("workers", True), ("hidden", 1), ("controller_seed_secret_sha256", "not-a-sha256"),
])
def test_plan_rejects_invalid_evaluation_policy_fields(plan, field, value):
    plan["benchmark"]["evaluation_policy"][field] = value
    with pytest.raises(RecordError):
        validate_plan(seal_document(plan))


def test_plan_requires_evaluation_policy(plan):
    del plan["benchmark"]["evaluation_policy"]
    with pytest.raises(RecordError, match="missing evaluation_policy"):
        validate_plan(seal_document(plan))


@pytest.mark.parametrize("split", ["hidden-id", "hidden-shift"])
def test_hidden_roster_requires_hidden_evaluation_policy(plan, split):
    plan["scenarios"][0]["split"] = split
    plan["benchmark"]["evaluation_policy"]["hidden"] = False
    with pytest.raises(RecordError, match="hidden scenario rosters require hidden"):
        validate_plan(reseal_plan(plan))


# -- 2026-11 audit: REC-1..4 ---------------------------------------------------------------------------


def test_rec1_finalize_refuses_results_file_of_another_evaluation(plan, tmp_path):
    """The evaluator manifest of a run beside the results.json of a different run: right days, other outcomes."""
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan)
    assert finalize_run_manifest(manifest, **files)["evaluation"]["complete"] is True
    path = files["results_path"]; rows = json.loads(path.read_text())
    for row in rows: row.update(success=True, metrics={"fg": 1.0})
    path.write_text(json.dumps(rows))  # no rebind: the manifest still describes the failing run
    with pytest.raises(RecordError, match="results checksum differs"):
        finalize_run_manifest(manifest, **files)
    # Same bytes, but the manifest claims another number of passed days.
    with pytest.raises(RecordError, match="success count differs"):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, successes=len(plan["scenarios"])))


@pytest.mark.parametrize("changes,message", [
    ({"result_artifacts": None}, "results checksum differs"), ({"result_artifacts": {}}, "results checksum differs"),
    ({"result_artifacts": {"results.json": HASH}}, "results checksum differs"),
    ({"successes": None}, "success count differs"), ({"successes": False}, "success count differs"),
    ({"successes": "0"}, "success count differs"),
])
def test_rec1_manifest_must_carry_results_checksum_and_success_count(plan, tmp_path, changes, message):
    _, manifest = original(plan, "SUBMITTED")
    with pytest.raises(RecordError, match=message):
        finalize_run_manifest(manifest, **eval_files(tmp_path, plan, **changes))


def test_rec1_result_row_without_boolean_success_is_invalid(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); path = files["results_path"]
    rows = json.loads(path.read_text()); del rows[0]["success"]; path.write_text(json.dumps(rows)); rebind(files)
    with pytest.raises(RecordError, match="invalid scenario result"):
        finalize_run_manifest(manifest, **files)


@pytest.mark.parametrize("key", [*EVALUATION_COMPLETENESS_KEYS, "frozen_scenario_set_sha256"])
@pytest.mark.parametrize("value", ["absent", None, {}, "", 0, False])
def test_rec3_absent_or_wrong_completeness_key_is_incomplete_not_empty(plan, tmp_path, key, value):
    _, manifest = original(plan, "SUBMITTED")
    files = eval_files(tmp_path, plan); path = files["evaluation_manifest_path"]
    evaluation = json.loads(path.read_text())
    if value == "absent": del evaluation[key]
    else: evaluation[key] = value
    path.write_text(json.dumps(evaluation))
    finalized = finalize_run_manifest(manifest, **files)
    assert finalized["evaluation"]["complete"] is False
    with pytest.raises(RecordError, match="complete evaluation"):
        validate_run_manifest(finalized, plan, publication=True)


def test_rec3_evaluation_on_another_frozen_roster_is_incomplete(plan, tmp_path):
    _, manifest = original(plan, "SUBMITTED")
    finalized = finalize_run_manifest(manifest, **eval_files(tmp_path, plan, frozen_scenario_set_sha256="f" * 64))
    assert finalized["evaluation"]["complete"] is False


def timed(plan, duration_ms, outcome="NO_SUBMISSION"):
    receipt = receipt_for(plan, outcome=outcome)
    receipt["timing"] = {"agent_start_utc_ms": 3, "agent_end_utc_ms": 3 + duration_ms,
                         "export_done_utc_ms": 3 + duration_ms}
    return build_fixture(plan, receipt)


@pytest.mark.parametrize("outcome", ["NO_SUBMISSION", "SUBMITTED", "BUDGET_EXHAUSTED"])
def test_rec2_budget_is_checked_against_observed_agent_time(plan, outcome):
    budget_ms = (plan["budgets"]["wall_clock_s"] + plan["budgets"]["grace_s"]) * 1000
    assert BUDGET_STAMP_SLACK_MS == 30_000  # named, small, and part of the published rule
    inside = timed(plan, budget_ms + BUDGET_STAMP_SLACK_MS, outcome)
    assert inside["receipt_binding"] == {"complete": True, "issues": []}
    if outcome == "NO_SUBMISSION":
        validate_run_manifest(inside, plan, publication=True)
    for over in (budget_ms + BUDGET_STAMP_SLACK_MS + 1, 10 * 3600 * 1000):
        manifest = timed(plan, over, outcome)
        assert manifest["receipt_binding"] == {"complete": False, "issues": ["budget:exceeded"]}
        validate_run_manifest(manifest, plan)  # the attempt happened: it is recorded, not publishable
        assert_unpublishable_binding(manifest, plan, "budget:")


def test_rec2_publication_rederives_the_budget_from_the_timestamps(plan):
    manifest = timed(plan, 10 * 3600 * 1000)
    manifest["receipt_binding"] = {"complete": True, "issues": []}  # a record that does not admit the overrun
    hidden = seal_document(manifest)
    with pytest.raises(RecordError, match="budget:exceeded"):
        validate_run_manifest(hidden, plan, publication=True)


def test_rec2_budget_issue_is_kept_beside_other_binding_issues(plan):
    receipt = receipt_for(plan); receipt["config"]["wall_clock_s"] = 36000
    receipt["config_sha256"] = hashlib.sha256(canonical_json(receipt["config"])).hexdigest()
    receipt["timing"]["agent_end_utc_ms"] = 3 + 36000 * 1000
    receipt["timing"]["export_done_utc_ms"] = 3 + 36000 * 1000
    issues = build_fixture(plan, receipt)["receipt_binding"]["issues"]
    assert "budget:exceeded" in issues and "wall_clock_s:missing_or_mismatched" in issues


def test_rec4_ledger_head_names_the_snapshot(plan, tmp_path):
    ledger = AttemptLedger(plan, tmp_path / "ledger.jsonl")
    assert ledger.head() == {"ledger_head_sha256": plan["seal"]["value"], "ledger_entries": 0}
    registration = ledger.register("attempt-a-1", registered_utc_ms=2)
    assert ledger.head() == {"ledger_head_sha256": registration["seal"]["value"], "ledger_entries": 1}
    manifest = build_run_manifest(plan, receipt_for(plan), registration=registration)
    terminal = ledger.record(manifest)
    ledger.reconcile([manifest])
    full = ledger.head()
    assert full == {"ledger_head_sha256": terminal["seal"]["value"], "ledger_entries": 2}
    # Dropping the last event leaves a valid chain with another head: the head is what tells them apart.
    lines = (tmp_path / "ledger.jsonl").read_bytes().splitlines(keepends=True)
    (tmp_path / "short.jsonl").write_bytes(lines[0])
    short = AttemptLedger(plan, tmp_path / "short.jsonl")
    assert short.head() == {"ledger_head_sha256": registration["seal"]["value"], "ledger_entries": 1} != full


def test_a_halted_evaluation_is_a_gap_even_when_its_summary_says_complete():
    """Outside review of REC-3: an explicit halt marker must not be contradicted by empty summary lists."""
    from cb_harness.records import EVALUATION_COMPLETENESS_KEYS, evaluation_gaps

    clean = {key: [] for key in EVALUATION_COMPLETENESS_KEYS} | {"complete": True, "frozen_scenario_set_sha256": "s"}
    assert evaluation_gaps(clean, "s") == []
    assert evaluation_gaps(clean | {"infrastructure_halt": None}, "s") == []
    halted = clean | {"infrastructure_halt": {"code": "I_DISK", "detail": "x"}}
    assert evaluation_gaps(halted, "s") == ["infrastructure_halt"]
