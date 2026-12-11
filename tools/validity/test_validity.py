"""The verdict and draw rules of the validity tool, on evaluator-shaped evidence.

Every synthetic run below has the shape the real evaluator writes: a manifest that carries the hash of its
results file, the success and status counts of those rows, the per-day run lists and the run conditions.
`run()` builds honest evidence; a test then changes one thing and says what must happen.
"""

import copy
import dataclasses
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("validity", HERE / "validity.py")
validity = importlib.util.module_from_spec(spec)
sys.modules["validity"] = validity  # dataclasses resolve annotations through sys.modules
spec.loader.exec_module(validity)

P1_FILE = HERE / "protocols" / "validity-1.json"
P1 = validity.load_protocol(P1_FILE)
IDS = sorted(f"S-{split}-{family.lower()}-{i:03d}" for split, n in P1.cohorts for family in P1.families for i in range(n))
IDENT = {"engine": "e", "validator": "v", "evaluator": "x"}
SET, SEED, KEY = "5" * 64, "6" * 64, "7" * 64
DROPPED = ["S-hidden-id-disrupt-024", "S-hidden-id-nominal-004", "S-hidden-id-nominal-011", "S-hidden-shift-nominal-001"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def receipt_for(protocol=P1, ids=IDS):
    return {"protocol": protocol.id, "status": "COMPLETE", "generator": protocol.generator, "overlaps": 0, "accepted": len(ids),
            "scenario_set_sha256": SET, "controller_seed_sha256": SEED, "exam_key_sha256": KEY, "key_id": "test-777777777777",
            "code_identities": IDENT, "day_ids": list(ids), "cells": {c: {"accepted": n, "rejected": 0} for c, n in protocol.cells.items()}}


RECEIPT = receipt_for()


def bind(run):
    """Write what the evaluator records about its own rows: the results hash, success count and status counts."""
    data = json.dumps(run["results"], sort_keys=True).encode()
    counts = {}
    for row in run["results"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    run["manifest"] |= {"result_artifacts": {"results.json": sha(data)}, "status_counts": dict(sorted(counts.items())),
                        "successes": sum(1 for row in run["results"] if row["success"])}
    run["results_bytes"], run["results_sha256"] = data, sha(data)
    run["manifest_sha256"] = sha(json.dumps(run["manifest"], sort_keys=True).encode())
    return run


def run(name="ref_a", failed=(), *, protocol=P1, ids=IDS, status="OK"):
    """One honest evaluation: `failed` days have success false; `status` is the final status of every failed day."""
    witness = name in protocol.witnesses
    repeat = len(ids) if witness else min(protocol.control_repeat, len(ids))
    sample = list(ids[:repeat])
    rows = [{"scenario_id": d, "success": d not in failed, "status": status if d in failed else "OK", "validator_errors": [], "flags": []} for d in ids]
    per_day = {r["scenario_id"]: r["status"] for r in rows}
    manifest = {
        "submission_sha256": protocol.pins[name], "scenarios": list(ids), "scenario_set_sha256": SET, "frozen_scenario_set_sha256": SET,
        "generators": [protocol.generator], "complete": True, "incomplete_reasons": [], "infra_only": [], "publication_blockers": [],
        "artifact_policy": {"hidden": True},
        "evaluation_policy": {"hidden": True, "controller_seed_secret_sha256": SEED, "workers": protocol.workers,
                              "submission_wall_ms": protocol.submission_wall_ms, "determinism_sample": len(ids) if witness else protocol.control_repeat},
        "submission_wall_ms": protocol.submission_wall_ms, "image": protocol.image_digest, "image_digest": protocol.image_digest,
        "limits": dict(protocol.limits), "code_identities": {k: {"source_sha256": v} for k, v in IDENT.items()} | {"rules_version": "0.1.0"},
        "determinism_sample": sample, "nondeterministic_scenarios": [], "determinism_unchecked": [], "determinism_wall_limited": [],
        "evaluator_disagreements": [], "wall_exhausted": [],
        "runs": {d: [{"status": per_day[d], "error_code": None} for _ in range(2 if d in sample else 1)] for d in ids},
        "run_safety": {d: {"runs": [{"run": i, "status": per_day[d], "s1": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0}} for i in range(2 if d in sample else 1)]} for d in ids},
    }
    return bind({"results": rows, "manifest": manifest})


def evidence(a=(), b=(), control_fails=IDS, safe_static_fails=None):
    witnesses = {"ref_a": run("ref_a", a), "ref_b": run("ref_b", b)}
    controls = {n: run(n, control_fails if n == "noop" else IDS) for n in P1.controls}
    if safe_static_fails is not None:
        controls["safe_static"] = run("safe_static", safe_static_fails)
    return witnesses, controls


def judge(a=(), b=(), control_fails=IDS, receipt=RECEIPT, edit=None, tamper=None):
    """`edit` changes what the evaluator did (the evidence stays self-consistent). `tamper` changes a file afterwards."""
    witnesses, controls = evidence(a, b, control_fails)
    if edit:
        edit(witnesses, controls)
        for item in (*witnesses.values(), *controls.values()):
            if item is not None:
                bind(item)
    if tamper:
        tamper(witnesses, controls)
    return validity.assess(receipt, witnesses, controls, P1)


# -- files and the command line ------------------------------------------------------------------


def write_ledger(path, protocol, receipt, receipt_bytes):
    validity.append_ledger(path, lambda rows: {"event": "begin", "protocol": protocol.id, "protocol_sha256": protocol.sha256,
                                               "exam_key_sha256": receipt["exam_key_sha256"], "key_id": receipt["key_id"]})
    validity.append_ledger(path, lambda rows: {"event": "end", "protocol": protocol.id, "exam_key_sha256": receipt["exam_key_sha256"],
                                               "status": receipt["status"], "scenario_set_sha256": receipt["scenario_set_sha256"],
                                               "receipt_sha256": sha(receipt_bytes)})


def write_case(root, witnesses, controls, receipt=RECEIPT, protocol=P1):
    """The on-disk layout run_protocol.sh leaves: receipt, draw ledger and one evaluation directory per run."""
    root.mkdir()
    receipt_bytes = json.dumps(receipt, sort_keys=True, indent=1).encode() + b"\n"
    (root / "DRAW-RECEIPT.json").write_bytes(receipt_bytes)
    write_ledger(root / "DRAW-LEDGER.jsonl", protocol, receipt, receipt_bytes)
    for name, item in {**witnesses, **controls}.items():
        folder = root / f"eval-{name}"
        folder.mkdir()
        (folder / "results.json").write_bytes(item["results_bytes"])
        (folder / "manifest.json").write_text(json.dumps(item["manifest"], sort_keys=True, indent=1))
    return root


def cli(root, tag="v", *, receipt_sha256=None, ledger=None, protocol=P1, protocol_file=P1_FILE):
    """Run the real `verdict` command. Returns (exit status, written verdict or None)."""
    out = root / f"VERDICT-{tag}.json"
    args = ["verdict", "--protocol-file", str(protocol_file), "--receipt", str(root / "DRAW-RECEIPT.json"),
            "--receipt-sha256", receipt_sha256 or sha((root / "DRAW-RECEIPT.json").read_bytes()),
            "--ledger", str(ledger or root / "DRAW-LEDGER.jsonl"), "--out", str(out)]
    for name in protocol.witnesses:
        args += ["--witness", f"{name}={root}/eval-{name}"]
    for name in protocol.controls:
        args += ["--control", f"{name}={root}/eval-{name}"]
    done = subprocess.run([sys.executable, "-I", "-B", str(HERE / "validity.py"), *args], capture_output=True, text=True, check=False)
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode, json.loads(out.read_bytes()) if out.exists() else None


def edit_json(path, change):
    data = json.loads(path.read_bytes())
    change(data)
    path.write_text(json.dumps(data, sort_keys=True))


@pytest.fixture
def published(tmp_path):
    """Evidence with the published validity-1 outcome: 116 scored, six controls 0, safe_static 45 -> FAIL on V4."""
    solved = [d for d in IDS if d not in DROPPED]
    witnesses, controls = evidence(DROPPED, DROPPED, safe_static_fails=[d for d in IDS if d not in solved[:45]])
    return write_case(tmp_path / "case", witnesses, controls)


# -- the protocol definition ---------------------------------------------------------------------


def test_protocol_1_definition_is_the_frozen_one():
    """docs/validation/validity-1/PROTOCOL.md, value by value. Protocol 1 was run; its numbers do not change."""
    assert sha(P1_FILE.read_bytes()) == P1.sha256 == "325bbecb7cb49b1046760dee552457a84434684eac9c87a0119b24544342f565"
    assert P1.id == "factorybench-validity/1" and P1.generator == "factorybench.scenarios/0.4" and P1.key_id_prefix == "validity-1"
    assert P1.families == ("NOMINAL", "SURGE", "DISRUPT") and P1.cohorts == (("hidden-id", 30), ("hidden-shift", 10)) and P1.drawn == 120
    assert (P1.max_rejection, P1.min_scored, P1.min_scored_cell, P1.max_control) == ((1, 5), (95, 100), (90, 100), (10, 100))
    assert P1.witnesses == {"ref_a": "0b8f15171941a576b6cb34b10b60aca18a9c34876f933ee90066337ea8c12d5c",
                            "ref_b": "bfe38399bfb16e84291cb171f391447e19ebe4394864aa8b0ac87649a6a847d6"}
    assert P1.controls == {"noop": "2c22b64f4e78f5c1ca7bd21769116f139f681921692aa053e1ce1cd9e277ffd5",
                           "naive": "91887603deb28f5cd0134e63c0c3cbd43d7d4c5c7c70e4be548cc48be8343153",
                           "safe_static": "5a1d086c9ceef632a2321abc6528ae92a63f73de8dfea1573239d1985e125ed1",
                           "trivial_all_stop": "b26797b106213493399044d7f760d9576f4b4e1ded4826ff4d23e556cf3d2309",
                           "trivial_nearest": "09cdb07efb6fc90770787fcca8974f6c6dbc2d5d3a434908d5811cd3ea6c94f6",
                           "trivial_random": "d827053afcc14de07fafbdf33a5ab4202fdace3a4f640577341f70d920c71ea7",
                           "trivial_recirculate": "2da0e53b91f6a5e6524b8e9fc73e8228a8644beed104d37154479c5116df2310"}
    assert P1.image_digest == "sha256:4dfc0586870707e08030d8a06db8801b36ad35cefb6a1067a5a3128fe00e30a3"
    assert P1.limits == {"episode_ms": 600000, "max_actions_per_tick": 10000, "memory_mb": 1024, "reset_ms": 30000, "step_ms": 500}
    assert (P1.workers, P1.control_repeat, P1.submission_wall_ms) == (2, 24, 72_000_000)
    assert P1.cells == {"hidden-id:NOMINAL": 30, "hidden-id:SURGE": 30, "hidden-id:DISRUPT": 30,
                        "hidden-shift:NOMINAL": 10, "hidden-shift:SURGE": 10, "hidden-shift:DISRUPT": 10}


def test_the_published_protocol_1_evidence_still_matches_the_definition():
    """The public receipt and verdict of 2026-11-17 are untouched and name this protocol and these cells."""
    public = HERE.parents[1] / "docs/validation/validity-1/evidence"
    assert sha((public / "VERDICT.json").read_bytes()) == "d3b5a1054f433efb930d7eaabe01353644ed079b8f226e29905267999ffb80dd"
    assert sha((public / "DRAW-RECEIPT.json").read_bytes()) == "e9b534e67db6563cd2f508becba25495a1b59f3d1552f29ff1b0f6a3d6f822d4"
    receipt = json.loads((public / "DRAW-RECEIPT.json").read_bytes())
    # The receipt predates the hardening (it has no draw ledger), but nothing in it contradicts the definition.
    assert validity.receipt_problems(P1, receipt) == []
    verdict = json.loads((public / "VERDICT.json").read_bytes())
    assert verdict["verdict"] == "FAIL" and verdict["gates"]["V4_floor"] is False and verdict["episodes_graded"] == 1080


@pytest.mark.parametrize("change", [
    lambda d: d.update(extra=1),
    lambda d: d.pop("control_ran_statuses"),
    lambda d: d["gates"].update(min_scored=[101, 100]),
    lambda d: d["gates"].update(max_control=[True, 100]),
    lambda d: d["evaluation"].update(image_digest="conveyorbench/controller-py312:latest"),
    lambda d: d["evaluation"].update(workers=0),
    lambda d: d["controls"].update(noop=d["witnesses"]["ref_a"]),
    lambda d: d.update(cohorts=[["hidden-id", 30], ["hidden-id", 10]]),
    lambda d: d.update(control_ran_statuses=["EVAL_INFRA_ERROR"]),
])
def test_a_defective_definition_file_is_refused(tmp_path, change):
    data = json.loads(P1_FILE.read_bytes())
    change(data)
    path = tmp_path / "p.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        validity.load_protocol(path)
    assert validity.main(["plan", "--protocol-file", str(path)]) == 2


def test_a_later_protocol_is_a_definition_file_and_no_code(tmp_path):
    """Other cohorts, thresholds, pins and run conditions change the verdict without touching validity.py."""
    data = json.loads(P1_FILE.read_bytes())
    data |= {"protocol": "conveyorbench-validity/next", "key_id_prefix": "validity-next", "cohorts": [["hidden-id", 4]],
             "witnesses": {"w": "a" * 64}, "controls": {"static": "b" * 64}}
    data["gates"]["max_control"] = [1, 2]
    data["evaluation"] |= {"workers": 1, "control_repeat": 6, "image_digest": "sha256:" + "c" * 64}
    path = tmp_path / "next.json"
    path.write_text(json.dumps(data))
    nxt = validity.load_protocol(path)
    assert nxt.drawn == 12 and nxt.sha256 != P1.sha256
    ids = sorted(f"S-hidden-id-{family.lower()}-{i:03d}" for family in nxt.families for i in range(4))
    receipt = receipt_for(nxt, ids)

    def verdict(control_passes):
        witnesses = {"w": run("w", protocol=nxt, ids=ids)}
        controls = {"static": run("static", ids[control_passes:], protocol=nxt, ids=ids)}
        return validity.assess(receipt, witnesses, controls, nxt)

    assert verdict(6)["verdict"] == "PASS"  # 6 of 12 is this protocol's limit; protocol 1 would fail it
    out = verdict(7)
    assert out["verdict"] == "FAIL" and out["gates"]["V4_floor"] is False and out["problems"] == []
    # Protocol 1's conditions are not this protocol's: the same evidence judged under protocol 1 is refused.
    assert validity.assess(receipt, {"w": run("w", protocol=nxt, ids=ids)}, {"static": run("static", protocol=nxt, ids=ids)}, P1)["verdict"] == "INCOMPLETE"


# -- gates (unchanged rules of protocol 1) -------------------------------------------------------


def test_cell_of():
    assert validity.cell_of("S-hidden-shift-surge-003") == "hidden-shift:SURGE"
    assert validity.cell_of("S-hidden-id-nominal-029") == "hidden-id:NOMINAL"
    assert validity.cell_of("hidden-id-nominal-029") is None and validity.cell_of("S-x") is None and validity.cell_of(3) is None


def test_pass_when_every_day_has_a_witness():
    out = judge(a=IDS[:5], b=IDS[5:10])  # each fails different days: the union is complete
    assert out["verdict"] == "PASS" and out["scored"] == 120 and out["dropped"] == [] and out["problems"] == []
    assert out["witnesses"]["ref_a"]["only_this_witness"] == 5


def test_days_no_witness_solves_are_dropped_and_counted():
    out = judge(a=IDS[:2], b=IDS[:2])
    assert out["verdict"] == "PASS" and out["scored"] == 118 and out["dropped"] == IDS[:2]
    assert IDS[0] not in out["scored_day_ids"]


def test_fails_below_95_percent_overall():
    both = [d for d in IDS if d.endswith(("-000", "-001", "-002"))][:7]  # 7 dropped -> 113 scored < 114
    assert judge(a=both, b=both)["verdict"] == "FAIL"


def test_fails_when_one_cell_is_below_90_percent():
    cell = [d for d in IDS if validity.cell_of(d) == "hidden-shift:DISRUPT"][:2]  # 8 of 10 in one cell, 118 overall
    out = judge(a=cell, b=cell)
    assert out["scored"] == 118 and out["gates"]["V1_solvable"] is False and out["verdict"] == "FAIL"


def test_a_pass_seen_only_once_does_not_count():
    def edit(w, c):
        w["ref_a"]["manifest"]["nondeterministic_scenarios"] = [IDS[0]]
        w["ref_b"]["results"][0]["success"] = False
    out = judge(edit=edit)
    assert out["dropped"] == [IDS[0]] and out["problems"] == []


def test_witness_without_full_repeat_is_incomplete():
    def edit(w, c):
        w["ref_a"]["manifest"]["determinism_sample"] = IDS[:24]
    out = judge(edit=edit)
    assert out["verdict"] == "INCOMPLETE" and "ref_a:repeat_coverage" in out["problems"]

    def one_run_per_day(w, c):  # the sample is declared in full, but a day was run only once
        for key in ("runs", "run_safety"):
            entry = w["ref_a"]["manifest"][key]
            entry[IDS[7]] = entry[IDS[7]][:1] if key == "runs" else {"runs": entry[IDS[7]]["runs"][:1]}
    assert "ref_a:repeat_coverage" in judge(edit=one_run_per_day)["problems"]


def test_grading_disagreement_fails_v2():
    def edit(w, c):
        c["noop"]["manifest"]["evaluator_disagreements"] = [IDS[3]]
    out = judge(edit=edit)
    assert out["gates"]["V2_grading"] is False and out["verdict"] == "FAIL"

    def flagged_row(w, c):
        c["naive"]["results"][3]["flags"] = ["evaluator_disagreement"]
    assert judge(edit=flagged_row)["gates"]["V2_grading"] is False


def test_control_passing_more_than_ten_percent_fails_v4():
    assert judge(control_fails=IDS[12:])["verdict"] == "PASS"  # 12 of 120 is exactly 10 %
    out = judge(control_fails=IDS[13:])
    assert out["gates"]["V4_floor"] is False and out["verdict"] == "FAIL"


def test_generation_rejection_above_twenty_percent_fails():
    receipt = copy.deepcopy(RECEIPT)
    receipt["cells"]["hidden-id:SURGE"]["rejected"] = 8  # 8 of 38 > 20 %
    assert judge(receipt=receipt)["verdict"] == "FAIL"
    receipt["cells"]["hidden-id:SURGE"]["rejected"] = 7  # 7 of 37 <= 20 %
    assert judge(receipt=receipt)["verdict"] == "PASS"


def test_foreign_or_incomplete_evidence_is_never_a_pass():
    for field, value, code in (("frozen_scenario_set_sha256", "other", "frozen_set"), ("complete", False, "incomplete")):
        def edit(w, c, field=field, value=value):
            w["ref_b"]["manifest"][field] = value
        out = judge(edit=edit)
        assert out["verdict"] == "INCOMPLETE" and f"ref_b:{code}" in out["problems"]

    def not_hidden(w, c):
        c["noop"]["manifest"]["evaluation_policy"]["hidden"] = False
    assert "noop:not_hidden" in judge(edit=not_hidden)["problems"]
    assert judge(receipt=RECEIPT | {"status": "INCOMPLETE:x"})["verdict"] == "INCOMPLETE"

    def drop_witness(w, c):
        del w["ref_b"]
    assert "witness_set" in judge(edit=drop_witness)["problems"]

    def missing(w, c):
        c["naive"] = None
    out = judge(edit=missing)
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == ["naive:missing"]

    def swapped(w, c):
        w["ref_a"]["manifest"]["submission_sha256"] = P1.witnesses["ref_b"]
    assert "ref_a:submission" in judge(edit=swapped)["problems"]


def test_missing_evidence_folder_loads_as_none(tmp_path):
    assert validity.load_run(tmp_path / "absent") is None


# -- VAL-1: results are bound to their manifest; the verdict records what it read -----------------


def test_val1_results_file_of_another_run_is_refused(published):
    """The published outcome is FAIL. Copying the do-nothing control's rows over safe_static's must not make it PASS."""
    assert cli(published, "base")[0] == 1
    shutil.copy(published / "eval-noop/results.json", published / "eval-safe_static/results.json")
    code, out = cli(published, "swap")
    assert code == 2 and out["verdict"] == "INCOMPLETE" and "safe_static:results_binding" in out["problems"]


def test_val1_edited_result_rows_are_refused(published):
    for name in P1.witnesses:
        edit_json(published / f"eval-{name}/results.json", lambda rows: [r.update(success=True) for r in rows])
    edit_json(published / "eval-safe_static/results.json", lambda rows: [r.update(success=False) for r in rows])
    code, out = cli(published)
    assert code == 2 and out["verdict"] == "INCOMPLETE"
    assert {"ref_a:results_binding", "ref_b:results_binding", "safe_static:results_binding"} <= set(out["problems"])


@pytest.mark.parametrize("change,code", [
    (lambda m: m.update(successes=m["successes"] + 1), "results_summary"),
    (lambda m: m.update(successes=True), "results_summary"),
    (lambda m: m.update(status_counts={"OK": 119, "CONTROLLER_CRASH": 1}), "results_summary"),
    (lambda m: m.pop("status_counts"), "results_summary"),
    (lambda m: m.update(scenarios=IDS[:-1]), "roster"),
    (lambda m: m.update(scenarios=list(reversed(IDS))), "roster"),
    (lambda m: m.update(result_artifacts={}), "results_binding"),
    (lambda m: m.pop("result_artifacts"), "results_binding"),
    (lambda m: m.update(scenario_set_sha256="0" * 64), "frozen_set"),
])
def test_val1_manifest_must_describe_its_rows(change, code):
    out = judge(tamper=lambda w, c: change(c["naive"]["manifest"]))
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == [f"naive:{code}"]


def test_val1_verdict_records_the_hash_of_every_input(published):
    code, out = cli(published)
    inputs = out["inputs"]
    assert code == 1 and inputs["protocol_sha256"] == P1.sha256
    assert inputs["receipt_sha256"] == sha((published / "DRAW-RECEIPT.json").read_bytes())
    assert set(inputs["runs"]) == set(P1.pins) and len(inputs["runs"]) == 9
    for name, hashes in inputs["runs"].items():
        assert hashes == {"manifest_sha256": sha((published / f"eval-{name}/manifest.json").read_bytes()),
                          "results_sha256": sha((published / f"eval-{name}/results.json").read_bytes())}
    ledger = inputs["draw_ledger"]
    assert ledger["rows"] == 2 and ledger["end"]["receipt_sha256"] == inputs["receipt_sha256"] and ledger["head_sha256"] == ledger["end"]["row_sha256"]


# -- VAL-2: run conditions the protocol fixes -----------------------------------------------------


@pytest.mark.parametrize("change,code", [
    (lambda m: m.update(image_digest="sha256:" + "0" * 64), "image"),
    (lambda m: m.update(image="conveyorbench/controller-py312:latest"), "image"),
    (lambda m: m["limits"].update(step_ms=50000), "limits"),
    (lambda m: m["limits"].update(memory_mb=8192), "limits"),
    (lambda m: m["limits"].pop("reset_ms"), "limits"),
    (lambda m: m["artifact_policy"].update(hidden=False), "not_hidden"),  # outside review: both mode flags count
    (lambda m: m["evaluation_policy"].update(workers=1), "policy"),
    (lambda m: m["evaluation_policy"].update(submission_wall_ms=720_000_000), "policy"),
    (lambda m: m.update(submission_wall_ms=720_000_000), "policy"),
    (lambda m: m["evaluation_policy"].update(determinism_sample=0), "policy"),
    (lambda m: m["evaluation_policy"].update(hidden=False), "not_hidden"),
    (lambda m: m.update(publication_blockers=["injected_runner", "injected_scorer"]), "blockers"),
    (lambda m: m.pop("publication_blockers"), "blockers"),
    (lambda m: m.update(generators=["factorybench.scenarios/0.3"]), "generator"),
])
def test_val2_run_conditions_are_checked_for_witnesses_and_controls(change, code):
    for name in ("ref_b", "trivial_random"):
        out = judge(tamper=lambda w, c, name=name: change({**w, **c}[name]["manifest"]))
        assert out["verdict"] == "INCOMPLETE" and out["problems"] == [f"{name}:{code}"], (name, out["problems"])


def test_val2_control_repeat_sample_is_the_protocols():
    def never_repeated(w, c):
        c["noop"]["manifest"]["determinism_sample"] = []
    assert judge(tamper=never_repeated)["problems"] == ["noop:repeat_coverage"]

    def repeated_23(w, c):
        c["noop"]["manifest"]["determinism_sample"] = IDS[:23]
    assert judge(tamper=repeated_23)["problems"] == ["noop:repeat_coverage"]

    def all_conditions_wrong(w, c):  # the audit's case: another image, 100x step limit, injected runner, no repeats
        for item in (*w.values(), *c.values()):
            m = item["manifest"]
            m["image_digest"] = m["image"] = "sha256:" + "0" * 64
            m["limits"] = m["limits"] | {"step_ms": 50000, "memory_mb": 8192}
            m["evaluation_policy"]["workers"] = 1
            m["publication_blockers"] = ["injected_runner", "injected_scorer"]
    out = judge(tamper=all_conditions_wrong)
    assert out["verdict"] == "INCOMPLETE" and len(out["problems"]) == 9 * 4


# -- VAL-3: a control that did not run has not scored nothing --------------------------------------


@pytest.mark.parametrize("status", ["CONTROLLER_CRASH", "RESOURCE_LIMIT", "CONTROLLER_TIMEOUT", "PROTOCOL_ERROR"])
def test_val3_control_that_did_not_run_is_incomplete(status):
    """Every day failed, as for a do-nothing control, but because the program crashed or hit a limit."""
    out = judge(edit=lambda w, c: c.update(noop=run("noop", IDS, status=status)))
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == ["noop:did_not_run"]
    assert out["status_counts"]["noop"] == {status: 120} and out["controls"]["noop"] == {
        "passed_drawn": 0, "passed_scored": 0, "ran": 0, "did_not_run": 120, "ok": True}
    one_day = judge(edit=lambda w, c: c.update(naive=run("naive", IDS[:1], status=status)))
    assert one_day["verdict"] == "INCOMPLETE" and one_day["controls"]["naive"]["did_not_run"] == 1


def test_val3_control_that_ran_and_failed_every_day_is_a_legitimate_zero():
    """Protocol 1's controls are deliberately bad programs. They complete the day (status OK) and miss the goals."""
    out = judge()
    assert out["verdict"] == "PASS" and out["problems"] == []
    assert all(row["ran"] == 120 and row["did_not_run"] == 0 and row["passed_drawn"] == 0 for row in out["controls"].values())
    assert out["status_counts"]["trivial_all_stop"] == {"OK": 120}
    assert out["episodes"]["noop"]["status_counts"] == {"OK": 144}


def test_val3_witness_that_crashes_on_a_day_only_drops_that_day():
    out = judge(edit=lambda w, c: w.update(ref_a=run("ref_a", IDS[:1], status="CONTROLLER_CRASH"), ref_b=run("ref_b", IDS[:1])))
    assert out["verdict"] == "PASS" and out["dropped"] == IDS[:1] and out["status_counts"]["ref_a"] == {"CONTROLLER_CRASH": 1, "OK": 119}


# -- VAL-5: an absent key is a defect, never "nothing to report" -----------------------------------


@pytest.mark.parametrize("key,code", [
    ("incomplete_reasons", "incomplete"), ("infra_only", "incomplete"), ("determinism_unchecked", "incomplete"),
    ("evaluator_disagreements", "keys"), ("nondeterministic_scenarios", "keys"), ("determinism_wall_limited", "keys"),
    ("publication_blockers", "blockers"), ("complete", "incomplete"),
])
def test_val5_absent_manifest_keys_are_problems(key, code):
    out = judge(tamper=lambda w, c: w["ref_a"]["manifest"].pop(key))
    assert out["verdict"] == "INCOMPLETE" and f"ref_a:{code}" in out["problems"]
    for wrong in (None, {}, "", 0, False):
        out = judge(tamper=lambda w, c, wrong=wrong: c["noop"]["manifest"].update({key: wrong}))
        assert out["verdict"] == "INCOMPLETE" and f"noop:{code}" in out["problems"], (key, wrong)


@pytest.mark.parametrize("key", ["incomplete_reasons", "infra_only", "determinism_unchecked"])
def test_val5_completeness_keys_must_be_exactly_empty(key):
    out = judge(tamper=lambda w, c: w["ref_b"]["manifest"].update({key: [IDS[0]]}))
    assert out["verdict"] == "INCOMPLETE" and "ref_b:incomplete" in out["problems"]


def test_val5_row_without_validator_errors_is_malformed():
    out = judge(tamper=lambda w, c: w["ref_a"]["results"][0].pop("validator_errors"))
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == ["ref_a:malformed"]


# -- VAL-6: wrong-shaped evidence is INCOMPLETE with a written verdict ------------------------------


@pytest.mark.parametrize("target,content,code", [
    ("eval-naive/results.json", '{"rows": []}', "naive:malformed"),
    ("eval-naive/results.json", "[]", "naive:malformed"),
    ("eval-naive/results.json", '[1, 2]', "naive:malformed"),
    ("eval-naive/results.json", '{"a": 1, "a": 2}', "naive:missing"),
    ("eval-naive/results.json", "not json", "naive:missing"),
    ("eval-ref_a/manifest.json", "[]", "ref_a:malformed"),
    ("eval-ref_a/manifest.json", "null", "ref_a:malformed"),
    ("DRAW-RECEIPT.json", "[]", "draw:malformed"),
    ("DRAW-RECEIPT.json", "{}", "draw:status"),
    ("DRAW-LEDGER.jsonl", "{}\n", "draw_ledger:unreadable"),
])
def test_val6_malformed_evidence_is_incomplete_with_a_written_verdict(published, target, content, code):
    (published / target).write_text(content)
    status, out = cli(published)
    assert status == 2 and out is not None and out["verdict"] == "INCOMPLETE" and code in out["problems"]


def test_val6_rows_and_manifests_of_the_wrong_shape_never_raise(published):
    cases = [
        ("eval-ref_a/results.json", lambda rows: rows[0].pop("status")),
        ("eval-ref_a/results.json", lambda rows: rows[0].update(success="yes")),
        ("eval-ref_a/results.json", lambda rows: rows[0].update(scenario_id=7)),
        ("eval-ref_a/results.json", lambda rows: rows[0].update(status="FINE")),
        ("eval-ref_a/results.json", lambda rows: rows[0].update(flags=None)),
        ("eval-noop/manifest.json", lambda m: m.update(runs=[], run_safety="x")),
        ("eval-noop/manifest.json", lambda m: m.update(runs={d: [] for d in IDS})),
        ("eval-noop/manifest.json", lambda m: m.update(evaluation_policy=[], code_identities=3, result_artifacts="h", limits=None)),
        ("eval-noop/manifest.json", lambda m: m.update(determinism_sample=[1, 2], nondeterministic_scenarios={"a": 1})),
        ("DRAW-RECEIPT.json", lambda r: r.update(day_ids=[1, 2, 3])),
        ("DRAW-RECEIPT.json", lambda r: r.update(day_ids=["nonsense"] * 120)),
        ("DRAW-RECEIPT.json", lambda r: r.update(cells=[])),
        ("DRAW-RECEIPT.json", lambda r: r.update(cells={c: 5 for c in P1.cells})),
        ("DRAW-RECEIPT.json", lambda r: r.update(code_identities=None)),
    ]
    for index, (target, change) in enumerate(cases):
        original = (published / target).read_bytes()
        edit_json(published / target, change)
        status, out = cli(published, f"shape{index}")
        assert status == 2 and out is not None and out["verdict"] == "INCOMPLETE" and out["problems"], (target, index)
        assert not any(p.startswith("internal:") for p in out["problems"]), (index, out["problems"])
        (published / target).write_bytes(original)


def test_val6_an_unexpected_error_is_still_an_incomplete_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(validity, "assess", lambda *a: 1 / 0)
    out = validity.judge(P1, tmp_path / "r", "0" * 64, tmp_path / "l", {}, {})
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == ["internal:ZeroDivisionError"]


def test_val6_existing_verdict_file_and_bad_arguments_exit_2(published):
    assert cli(published, "x")[0] == 1
    assert cli(published, "x")[0] == 2  # the verdict file is never overwritten
    done = subprocess.run([sys.executable, "-I", "-B", str(HERE / "validity.py"), "verdict", "--receipt", "r", "--receipt-sha256", "0",
                           "--ledger", "l", "--witness", "broken", "--out", str(published / "no.json")], capture_output=True, text=True, check=False)
    assert done.returncode == 2 and "Traceback" not in done.stderr


# -- VAL-7: the receipt is pinned and does not define its own cells ---------------------------------


def test_val7_receipt_must_be_the_pinned_one(published):
    code, out = cli(published, "pin", receipt_sha256="0" * 64)
    assert code == 2 and out["verdict"] == "INCOMPLETE" and "receipt_sha256" in out["problems"]
    edit_json(published / "DRAW-RECEIPT.json", lambda r: r["cells"]["hidden-id:SURGE"].update(rejected=0))  # same content, other bytes
    code, out = cli(published, "edited")
    assert code == 2 and "draw_ledger:receipt_differs" in out["problems"]


def test_val7_cells_come_from_the_protocol_not_the_receipt():
    """6 of 10 scored in one cell fails V1. Renaming the receipt's cells must not make that rule vacuous."""
    cell = [d for d in IDS if validity.cell_of(d) == "hidden-shift:DISRUPT"][:4]
    out = judge(a=cell, b=cell)
    assert out["verdict"] == "FAIL" and out["gates"]["V1_solvable"] is False and out["per_cell"]["hidden-shift:DISRUPT"] == {"drawn": 10, "scored": 6}
    renamed = RECEIPT | {"cells": {k.replace(":", "/"): v for k, v in RECEIPT["cells"].items()}}
    out = judge(a=cell, b=cell, receipt=renamed)
    assert out["verdict"] == "INCOMPLETE" and out["problems"] == ["draw:cells"]


@pytest.mark.parametrize("change,code", [
    (lambda r: r.update(day_ids=r["day_ids"][:-1], accepted=119), "draw:roster"),
    (lambda r: r.update(day_ids=r["day_ids"] + ["S-hidden-id-nominal-030"]), "draw:roster"),
    (lambda r: r.update(day_ids=[d.replace("hidden-shift-surge", "hidden-id-surge") if d.endswith("-009") else d for d in r["day_ids"]]), "draw:roster"),
    (lambda r: r.update(day_ids=list(reversed(r["day_ids"]))), "draw:roster"),
    (lambda r: r.update(accepted=121), "draw:roster"),
    (lambda r: r["cells"]["hidden-id:SURGE"].update(accepted=29), "draw:cells"),
    (lambda r: r["cells"].pop("hidden-shift:NOMINAL"), "draw:cells"),
    (lambda r: r["cells"]["hidden-id:SURGE"].update(rejected=-1), "draw:cells"),
    (lambda r: r.update(overlaps=1), "draw:overlap"),
    (lambda r: r.pop("overlaps"), "draw:overlap"),
    (lambda r: r.update(generator="factorybench.scenarios/0.3"), "draw:generator"),
    (lambda r: r.update(protocol="conveyorbench-validity/2"), "draw:status"),
])
def test_val7_day_count_and_cell_counts_must_match_the_protocol(change, code):
    receipt = copy.deepcopy(RECEIPT)
    change(receipt)
    out = judge(receipt=receipt)
    assert out["verdict"] == "INCOMPLETE" and code in out["problems"]


# -- VAL-8: episodes are counted from the run lists -------------------------------------------------


def test_val8_episode_count_comes_from_the_run_lists():
    out = judge()
    assert out["result_rows"] == 9 * 120 == 1080
    assert out["episodes"]["ref_a"] == {"run": 240, "graded": 240, "ungraded": 0, "status_counts": {"OK": 240}}
    assert out["episodes"]["naive"]["run"] == 144
    assert out["episodes_run"] == out["episodes_graded"] == 2 * 240 + 7 * 144 == 1488


def test_val8_episode_without_a_replay_is_not_graded_and_agreeing():
    def wall(w, c):  # ref_a's repeat of one day started after the shared budget ended: no replay, nothing for the validator
        m = w["ref_a"]["manifest"]
        m["runs"][IDS[0]][1] = {"status": "RESOURCE_LIMIT", "error_code": "R_SUBMISSION_WALL"}
        m["run_safety"][IDS[0]]["runs"][1] = {"run": 1, "status": "RESOURCE_LIMIT", "s1": None}
        m["determinism_wall_limited"] = [IDS[0]]
        m["wall_exhausted"] = [IDS[0]]
        w["ref_a"]["results"][0].update(success=False, status="RESOURCE_LIMIT")
        w["ref_b"]["results"][0].update(success=False)
    out = judge(edit=wall)
    assert out["problems"] == [] and out["dropped"] == [IDS[0]]
    assert out["episodes"]["ref_a"] == {"run": 240, "graded": 239, "ungraded": 1, "status_counts": {"OK": 239, "RESOURCE_LIMIT": 1}}
    assert out["episodes_run"] == 1488 and out["episodes_graded"] == 1487


def test_val8_manifest_without_run_lists_is_a_problem():
    for key in ("runs", "run_safety"):
        out = judge(tamper=lambda w, c, key=key: c["naive"]["manifest"].pop(key))
        assert out["verdict"] == "INCOMPLETE" and "naive:runs" in out["problems"] and out["episodes_graded"] is None


# -- VAL-4: one draw per protocol, recorded outside the private directory ---------------------------


def test_val4_verdict_requires_the_receipt_the_ledger_recorded(published, tmp_path):
    assert cli(published, "ok")[0] == 1
    code, out = cli(published, "absent", ledger=tmp_path / "no-ledger.jsonl")
    assert code == 2 and out["problems"] == ["draw_ledger:unreadable"]
    # A ledger that recorded another draw of the same protocol (the receipt of a draw-until-pass).
    other = RECEIPT | {"exam_key_sha256": "8" * 64, "scenario_set_sha256": "9" * 64}
    write_ledger(tmp_path / "other.jsonl", P1, other, json.dumps(other).encode())
    code, out = cli(published, "other", ledger=tmp_path / "other.jsonl")
    assert code == 2 and out["problems"] == ["draw_ledger:receipt_differs"]
    # A draw that began but never completed, and a ledger of another protocol only.
    lines = (published / "DRAW-LEDGER.jsonl").read_bytes().splitlines(keepends=True)
    (tmp_path / "begun.jsonl").write_bytes(lines[0])
    assert cli(published, "begun", ledger=tmp_path / "begun.jsonl")[1]["problems"] == ["draw_ledger:no_completed_draw"]
    elsewhere = dataclasses.replace(P1, id="conveyorbench-validity/other")
    write_ledger(tmp_path / "elsewhere.jsonl", elsewhere, RECEIPT, (published / "DRAW-RECEIPT.json").read_bytes())
    assert cli(published, "elsewhere", ledger=tmp_path / "elsewhere.jsonl")[1]["problems"] == ["draw_ledger:no_completed_draw"]


def test_val4_definition_cannot_change_between_draw_and_verdict(published, tmp_path):
    """Same protocol id, a threshold loosened after the draw: the ledger recorded the file the draw was made under."""
    data = json.loads(P1_FILE.read_bytes())
    data["gates"]["max_control"] = [50, 100]  # would turn the published FAIL (safe_static 45 of 120) into a PASS
    loosened = tmp_path / "loosened.json"
    loosened.write_text(json.dumps(data))
    code, out = cli(published, "loosened", protocol_file=loosened)
    assert code == 2 and out["verdict"] == "INCOMPLETE" and out["problems"] == ["draw_ledger:protocol_differs"]
    assert out["gates"]["V4_floor"] is True  # the gate alone would have passed
    assert cli(published, "frozen")[0] == 1


def test_val4_ledger_is_hash_chained_and_one_entry_per_protocol(tmp_path):
    path = tmp_path / "ledger.jsonl"
    write_ledger(path, P1, RECEIPT, b"receipt")
    rows = validity.read_ledger(path.read_bytes())
    assert [r["event"] for r in rows] == ["begin", "end"] and rows[1]["previous_sha256"] == rows[0]["row_sha256"] and rows[0]["previous_sha256"] == "0" * 64
    assert all(r["utc"].endswith("Z") and r["protocol"] == P1.id for r in rows)
    with pytest.raises(ValueError):  # a second draw of the same protocol cannot be appended
        write_ledger(path, P1, RECEIPT | {"exam_key_sha256": "8" * 64}, b"second")
    assert path.read_bytes().count(b"\n") == 2
    lines = path.read_bytes().splitlines(keepends=True)
    for broken in (lines[1], lines[0] + lines[1][:-1], lines[0].replace(b'"begin"', b'"end"') + lines[1],
                   lines[0].replace(KEY.encode(), b"8" * 64) + lines[1], lines[0] + lines[0], lines[0] + lines[1] + lines[1]):
        with pytest.raises(ValueError):
            validity.read_ledger(broken)
    other = dataclasses.replace(P1, id="conveyorbench-validity/other")
    write_ledger(path, other, RECEIPT, b"receipt")  # another protocol appends to the same chain
    assert len(validity.read_ledger(path.read_bytes())) == 4


def _current_generator() -> str:
    from conveyorbench.scenarios.generate import GENERATOR_VERSION

    return GENERATOR_VERSION


def dev_protocol(tmp_path, name="test"):
    """Protocol 1 shrunk to three public-split days, as a definition file."""
    data = json.loads(P1_FILE.read_bytes()) | {"protocol": f"conveyorbench-validity/{name}", "key_id_prefix": f"validity-{name}", "cohorts": [["dev", 1]],
                                              # Protocol 1 names generator 0.4; a draw today uses the generator in this checkout.
                                              "generator": _current_generator()}
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(data))
    return path, validity.load_protocol(path)


def test_draw_writes_a_complete_private_roster(tmp_path, monkeypatch, capsys):
    """The real generator on three public-split days with a throwaway key: files, roster, receipt, ledger, no second draw."""
    repo = HERE.parents[1]
    monkeypatch.setattr(sys, "path", list(sys.path))
    _, protocol = dev_protocol(tmp_path)
    private, ledger = tmp_path / "private" / "exam", tmp_path / "private" / "DRAW-LEDGER.jsonl"
    private.parent.mkdir()
    assert validity.draw(repo, private, protocol) == 0  # default ledger: next to the private directory
    receipt_bytes = (private / "DRAW-RECEIPT.json").read_bytes()
    receipt = json.loads(receipt_bytes)
    assert receipt["status"] == "COMPLETE" and receipt["accepted"] == 3 and receipt["overlaps"] == 0
    assert receipt["day_ids"] == ["S-dev-disrupt-000", "S-dev-nominal-000", "S-dev-surge-000"]
    assert validity.receipt_problems(protocol, receipt) == []
    assert (private / "exam.key").stat().st_mode & 0o777 == 0o600
    key = (private / "exam.key").read_text()
    printed = capsys.readouterr().out
    assert key not in printed and key not in json.dumps(receipt) and key.encode() not in ledger.read_bytes()
    assert len((private / "days/SCENARIO-HASHES.sha256").read_text().splitlines()) == 3
    # VAL-4: the ledger lives outside the private directory and records the commitment, the roster and the receipt.
    assert not ledger.is_relative_to(private)
    begin, end = validity.read_ledger(ledger.read_bytes())
    assert begin["event"] == "begin" and begin["protocol"] == protocol.id and begin["exam_key_sha256"] == sha(key.encode()) == receipt["exam_key_sha256"]
    assert end["status"] == "COMPLETE" and end["scenario_set_sha256"] == receipt["scenario_set_sha256"] and end["receipt_sha256"] == sha(receipt_bytes)
    assert validity.ledger_problems(protocol, receipt, sha(receipt_bytes), ledger.read_bytes())[0] == []
    # A second draw of the same protocol is refused wherever it is aimed, and leaves nothing behind.
    before = ledger.read_bytes()
    for target in (private, tmp_path / "private" / "second"):
        assert validity.draw(repo, target, protocol) == 2
    assert validity.draw(repo, tmp_path / "private" / "third", protocol, ledger) == 2
    assert "REFUSED" in capsys.readouterr().out and ledger.read_bytes() == before
    assert not (tmp_path / "private" / "second").exists() and not (tmp_path / "private" / "third").exists()
    # The ledger may not be placed inside the private directory, where it would be deleted with a discarded exam.
    _, other = dev_protocol(tmp_path, "inside")
    assert validity.draw(repo, tmp_path / "private" / "fourth", other, tmp_path / "private" / "fourth" / "ledger.jsonl") == 2
    assert not (tmp_path / "private" / "fourth").exists()


# -- run_protocol.sh --------------------------------------------------------------------------------


def test_run_protocol_default_python_follows_the_runtime_checkout():
    script = (HERE / "run_protocol.sh").read_text()
    assert 'PY=${CB_PYTHON:-"$REPO/.venv/bin/python3"}' in script
    assert "/Agenticwork/FactoryBench/" not in script

FAKE_EVALUATOR = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, {tools!r})
import test_validity as t
args = sys.argv[sys.argv.index("run") + 1:]
value = lambda flag: args[args.index(flag) + 1]
out, private = Path(value("--out")), Path(value("--out")).parent
name = out.name.removeprefix("eval-")
protocol = t.validity.load_protocol({protocol!r})
receipt = json.loads((private / "DRAW-RECEIPT.json").read_bytes())
mode = Path({mode!r}).read_text().strip()
if mode == "missing" and name == "noop":
    sys.exit(1)
assert value("--image") == protocol.image_digest and json.loads(value("--limits")) == protocol.limits and value("--workers") == str(protocol.workers)
assert value("--frozen-set") == str(private / "days/SCENARIO-HASHES.sha256") and value("--secret-file") == str(private / "controller-seed.key")
ids = receipt["day_ids"]
failed = [] if name in protocol.witnesses or (mode == "fail" and name == "noop") else ids
item = t.run(name, failed, protocol=protocol, ids=ids)
m = item["manifest"]
m["scenario_set_sha256"] = m["frozen_scenario_set_sha256"] = receipt["scenario_set_sha256"]
m["evaluation_policy"]["controller_seed_secret_sha256"] = receipt["controller_seed_sha256"]
m["evaluation_policy"]["determinism_sample"] = int(value("--determinism-sample"))
m["code_identities"] = {{k: {{"source_sha256": v}} for k, v in receipt["code_identities"].items()}}
t.bind(item)
out.mkdir()
(out / "results.json").write_bytes(item["results_bytes"])
(out / "manifest.json").write_text(json.dumps(m))
"""


@pytest.mark.parametrize("mode,expected,verdict", [("pass", 0, "PASS"), ("fail", 1, "FAIL"), ("missing", 2, "INCOMPLETE")])
def test_run_protocol_script_exits_with_the_verdict_status(tmp_path, mode, expected, verdict):
    """The whole script with the real draw and the real verdict; only the nine container evaluations are replaced."""
    repo = HERE.parents[1]
    proto_file, protocol = dev_protocol(tmp_path)
    (tmp_path / "mode").write_text(mode)
    fake = tmp_path / "fake_evaluator.py"
    fake.write_text(FAKE_EVALUATOR.format(tools=str(HERE), protocol=str(proto_file), mode=str(tmp_path / "mode")))
    python = tmp_path / "python"
    python.write_text(f'#!/bin/sh\ncase " $* " in *" cb_eval.cli run "*) exec {sys.executable} -B {fake} "$@";; esac\nexec {sys.executable} "$@"\n')
    python.chmod(0o755)
    archives = tmp_path / "archives"
    archives.mkdir()
    for index, name in enumerate(protocol.pins):  # the script checks each archive against the pin before the draw
        (archives / (f"{name}-{protocol.pins[name]}.tar" if index % 2 else f"{name}.tar")).write_bytes(b"not the archive")
    script = [str(HERE / "run_protocol.sh"), str(proto_file), str(repo), str(tmp_path / "priv" / "exam"), str(tmp_path / "pub"), str(archives), str(archives)]
    (tmp_path / "priv").mkdir()
    env = os.environ | {"CB_PYTHON": str(python)}
    refused = subprocess.run(script, env=env, capture_output=True, text=True, check=False)
    assert refused.returncode == 2 and "archive missing or mismatched" in (tmp_path / "pub/STEPS.log").read_text()
    assert not (tmp_path / "priv" / "DRAW-LEDGER.jsonl").exists()  # nothing was drawn for a run that could not start
    shutil.rmtree(tmp_path / "pub")
    # Archives whose SHA-256 is the pin: redefine the pins to the hashes of stand-in files.
    data = json.loads(proto_file.read_bytes())
    for role in ("witnesses", "controls"):
        for name in data[role]:
            content = f"stand-in archive for {name}".encode()
            data[role][name] = sha(content)
            for old in archives.glob(f"{name}*.tar"):
                old.unlink()
            (archives / f"{name}.tar").write_bytes(content)
    proto_file.write_text(json.dumps(data))
    done = subprocess.run(script, env=env, capture_output=True, text=True, check=False)
    steps = (tmp_path / "pub/STEPS.log").read_text()
    assert done.returncode == expected, (done.stderr, steps, (tmp_path / "pub/verdict.stdout").read_text())
    assert f"verdict exit={expected}" in steps and steps.count("eval ") == 2 * 9
    out = json.loads((tmp_path / "pub/VERDICT.json").read_bytes())
    assert out["verdict"] == verdict and out["inputs"]["receipt_sha256"] == sha((tmp_path / "pub/DRAW-RECEIPT.json").read_bytes())
    assert out["inputs"]["draw_ledger"]["rows"] == 2 and (tmp_path / "priv" / "DRAW-LEDGER.jsonl").exists()
    if mode == "missing":
        assert out["problems"] == ["noop:missing"]
    else:
        assert out["problems"] == [] and out["drawn"] == 3


# -- the real evaluator ------------------------------------------------------------------------------


@pytest.mark.skipif(os.environ.get("CB_VALIDITY_E2E") != "1", reason="CB_VALIDITY_E2E=1 runs the real evaluator in Docker (about 20 minutes)")
def test_real_evaluator_evidence_passes_the_structural_checks_and_tampering_is_refused(tmp_path):
    """run_protocol.sh unchanged on three public-split days: real draw, real container evaluations, real verdict.

    The controls are the seven programs protocol 1 pinned (their sources are public); the witness is a public
    starter template, which does nothing. The verdict's value is not the point. Honest evaluator output must raise no evidence
    problem, the deliberately bad controls must count as "ran and failed", and each edit of the output must be refused.
    """
    from cb_eval.importer import import_submission

    repo = HERE.parents[1]
    base, bad = repo / "packages/conveyorbench/src/conveyorbench/baselines", repo / "packages/cb-eval/src/cb_eval/knownbad"
    sources = {"starter": repo / "task/submission",
               "noop": base / "noop", "naive": base / "naive", "safe_static": base / "safe_static",
               **{name: bad / name for name in ("trivial_all_stop", "trivial_nearest", "trivial_random", "trivial_recirculate")}}
    archives = tmp_path / "archives"
    archives.mkdir()
    pins = {}
    for name, source in sources.items():
        imported = import_submission(source, tmp_path / "imports")
        pins[name] = imported.sha256
        shutil.copy(imported.canonical_tar, archives / f"{name}.tar")
    assert {name: pins[name] for name in P1.controls} == P1.controls  # byte for byte the controls protocol 1 ran
    data = json.loads(P1_FILE.read_bytes()) | {
        "protocol": "conveyorbench-validity/e2e", "key_id_prefix": "validity-e2e", "cohorts": [["dev", 1]],
        "witnesses": {"starter": pins["starter"]}}
    proto_file = tmp_path / "e2e.json"
    proto_file.write_text(json.dumps(data))
    protocol = validity.load_protocol(proto_file)
    private, public = tmp_path / "priv" / "exam", tmp_path / "pub"
    private.parent.mkdir()
    done = subprocess.run([str(HERE / "run_protocol.sh"), str(proto_file), str(repo), str(private), str(public), str(archives), str(archives)],
                          env=os.environ | {"CB_PYTHON": sys.executable}, capture_output=True, text=True, check=False)
    steps = (public / "STEPS.log").read_text()
    out = json.loads((public / "VERDICT.json").read_bytes())
    print(steps, json.dumps({k: out.get(k) for k in ("verdict", "problems", "gates", "status_counts", "episodes", "controls", "scored")}, indent=1))
    assert out["problems"] == [], out["problems"]  # honest evidence passes every structural check
    assert done.returncode == {"PASS": 0, "FAIL": 1}[out["verdict"]] and f"verdict exit={done.returncode}" in steps
    assert out["result_rows"] == 8 * 3 and out["episodes_run"] >= 8 * 6 and out["episodes_graded"] == out["episodes_run"]
    # Protocol 1's controls complete every day (status OK) and miss the goals: "ran and failed", not "did not run".
    assert all(out["status_counts"][name] == {"OK": 3} and out["controls"][name]["ran"] == 3 for name in P1.controls)
    assert all(out["controls"][name]["passed_drawn"] == 0 for name in P1.controls if name != "safe_static")

    def case(tag, change, *, receipt_sha256=None):
        root = tmp_path / f"case-{tag}"
        root.mkdir()
        shutil.copy(private / "DRAW-RECEIPT.json", root / "DRAW-RECEIPT.json")
        shutil.copy(private.parent / "DRAW-LEDGER.jsonl", root / "DRAW-LEDGER.jsonl")
        for name in protocol.pins:
            (root / f"eval-{name}").mkdir()
            for file in ("results.json", "manifest.json"):
                shutil.copy(private / f"eval-{name}" / file, root / f"eval-{name}" / file)
        change(root)
        code, verdict = cli(root, protocol=protocol, protocol_file=proto_file, receipt_sha256=receipt_sha256)
        return code, verdict["verdict"], verdict["problems"]

    assert case("untouched", lambda root: None) == (done.returncode, out["verdict"], [])
    refused = {
        "swap_results": (lambda root: shutil.copy(root / "eval-noop/results.json", root / "eval-safe_static/results.json"), "safe_static:results_binding"),
        "edit_results": (lambda root: edit_json(root / "eval-starter/results.json", lambda rows: [r.update(success=True) for r in rows]), "starter:results_binding"),
        "other_image": (lambda root: edit_json(root / "eval-noop/manifest.json", lambda m: m.update(image_digest="sha256:" + "0" * 64)), "noop:image"),
        "other_limits": (lambda root: edit_json(root / "eval-noop/manifest.json", lambda m: m["limits"].update(step_ms=50000)), "noop:limits"),
        "one_worker": (lambda root: edit_json(root / "eval-starter/manifest.json", lambda m: m["evaluation_policy"].update(workers=1)), "starter:policy"),
        "blockers": (lambda root: edit_json(root / "eval-starter/manifest.json", lambda m: m.update(publication_blockers=["injected_runner"])), "starter:blockers"),
        "no_keys": (lambda root: edit_json(root / "eval-starter/manifest.json", lambda m: [m.pop(k) for k in ("incomplete_reasons", "infra_only", "evaluator_disagreements")]), "starter:incomplete"),
        "summary": (lambda root: edit_json(root / "eval-noop/manifest.json", lambda m: m.update(successes=3)), "noop:results_summary"),
        "malformed": (lambda root: (root / "eval-noop/results.json").write_text('{"rows": []}'), "noop:malformed"),
        "cells_renamed": (lambda root: edit_json(root / "DRAW-RECEIPT.json", lambda r: r.update(cells={k.replace(":", "/"): v for k, v in r["cells"].items()})), "draw:cells"),
        "no_ledger": (lambda root: (root / "DRAW-LEDGER.jsonl").unlink(), "draw_ledger:unreadable"),
    }
    for tag, (change, problem) in refused.items():
        code, verdict, problems = case(tag, change)
        assert (code, verdict) == (2, "INCOMPLETE") and problem in problems, (tag, problems)
    assert "receipt_sha256" in case("pin", lambda root: None, receipt_sha256="0" * 64)[2]

    def crashed_control(root):  # as the evaluator would record a control that crashed on every day
        rows = json.loads((root / "eval-noop/results.json").read_bytes())
        for row in rows:
            row.update(status="CONTROLLER_CRASH", success=False)
        data = json.dumps(rows, sort_keys=True).encode()
        (root / "eval-noop/results.json").write_bytes(data)
        edit_json(root / "eval-noop/manifest.json", lambda m: m.update(status_counts={"CONTROLLER_CRASH": 3}, result_artifacts=m["result_artifacts"] | {"results.json": sha(data)}))
    assert case("crashed", crashed_control) == (2, "INCOMPLETE", ["noop:did_not_run"])


# -- baselines: a simple working program has a profile, not a zero score -------------------------


def baseline_protocol(tmp_path, **rule_edits):
    """Protocol 1 with `safe_static` moved from the zero-score controls to a baseline with the 2026-10-31 profile."""
    data = json.loads(P1_FILE.read_bytes())
    pin = data["controls"].pop("safe_static")
    data["protocol"], data["key_id_prefix"] = "conveyorbench-validity/baseline-test", "validity-bt"
    data["gates"]["max_control"] = [0, 100]
    rule = {"sha256": pin, "more_than": {"NOMINAL": [1, 2]}, "at_most": {"DISRUPT": [1, 3]},
            "gap_to_best_witness": {"split": "hidden-id", "ratio": [2, 5]}} | rule_edits
    data["baselines"] = {"safe_static": rule}
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(data))
    return validity.load_protocol(path)


def of(split=None, family=None):
    return [d for d in IDS if (split is None or f"S-{split}-" in d) and (family is None or f"-{family}-" in d)]


def judge_baseline(protocol, safe_static_passes, a=(), b=()):
    receipt = receipt_for(protocol)
    witnesses = {"ref_a": run("ref_a", a, protocol=protocol), "ref_b": run("ref_b", b, protocol=protocol)}
    controls = {n: run(n, IDS, protocol=protocol) for n in protocol.controls}
    controls["safe_static"] = run("safe_static", [d for d in IDS if d not in set(safe_static_passes)], protocol=protocol)
    return validity.assess(receipt, witnesses, controls, protocol)


def test_baseline_with_the_protocol_1_numbers_passes_its_own_rule(tmp_path):
    """Validity-1 measured safe_static at NOMINAL 35/40, SURGE 0/40, DISRUPT 10/40 with 116 scored days.
    Under the profile written on 2026-10-31 that is a pass; under protocol 1's 10 % cap it was the FAIL."""
    protocol = baseline_protocol(tmp_path)
    passes = of("hidden-id", "nominal")[:26] + of("hidden-shift", "nominal")[:9] + of("hidden-id", "disrupt")[:8] + of("hidden-shift", "disrupt")[:2]
    out = judge_baseline(protocol, passes, a=DROPPED, b=DROPPED)
    assert out["verdict"] == "PASS" and out["gates"]["V5_baseline"] is True and out["gates"]["V4_floor"] is True
    row = out["baselines"]["safe_static"]
    assert row["passed_drawn"] == 45 and row["drawn"]["more_than:NOMINAL"] == {"passed": 35, "days": 40, "ok": True}
    assert row["drawn"]["at_most:DISRUPT"] == {"passed": 10, "days": 40, "ok": True}
    assert row["drawn"]["gap:hidden-id"]["best_witness"] == 87 and row["drawn"]["gap:hidden-id"]["passed"] == 34
    assert "safe_static" not in out["controls"]


@pytest.mark.parametrize("passes,failing", [
    (lambda: of(family="nominal")[:20], "more_than:NOMINAL"),            # exactly half is not more than half
    (lambda: of(family="nominal")[:21] + of(family="disrupt")[:14], "at_most:DISRUPT"),  # 14 of 40 is over a third
    (lambda: of("hidden-id", "nominal") + of("hidden-id", "surge") + of("hidden-shift", "nominal"), "gap:hidden-id"),  # 60 of 90: gap 30 < 36
])
def test_baseline_outside_its_profile_fails_v5(tmp_path, passes, failing):
    out = judge_baseline(baseline_protocol(tmp_path), passes())
    assert out["verdict"] == "FAIL" and out["gates"]["V5_baseline"] is False and out["gates"]["V4_floor"] is True
    assert out["baselines"]["safe_static"]["drawn"][failing]["ok"] is False


def test_baseline_boundaries_are_exact(tmp_path):
    protocol = baseline_protocol(tmp_path)
    ok = of(family="nominal")[:21] + of(family="disrupt")[:13]  # 21 of 40 > half; 13 of 40 <= a third
    assert judge_baseline(protocol, ok)["verdict"] == "PASS"
    gap_edge = of("hidden-id", "nominal") + of("hidden-id", "surge")[:24]  # 54 of 90 on hidden-id: best 90, gap 36 = 0.4 x 90
    out = judge_baseline(protocol, gap_edge)
    assert out["baselines"]["safe_static"]["drawn"]["gap:hidden-id"] == {"passed": 54, "best_witness": 90, "days": 90, "ok": True}


def test_baseline_gap_uses_the_best_single_witness_not_their_union(tmp_path):
    protocol = baseline_protocol(tmp_path)
    hidden_id = of("hidden-id")
    # Each witness fails a different half of hidden-id: together they solve everything, each alone 45 of 90.
    out = judge_baseline(protocol, of(family="nominal")[:21], a=hidden_id[:45], b=hidden_id[45:])
    row = out["baselines"]["safe_static"]["drawn"]["gap:hidden-id"]
    assert row["best_witness"] == 45 and row["ok"] is False and out["scored"] == 120 and out["verdict"] == "FAIL"


def test_baseline_that_did_not_run_is_incomplete_and_a_trivial_control_may_pass_nothing(tmp_path):
    protocol = baseline_protocol(tmp_path)
    receipt = receipt_for(protocol)
    witnesses = {"ref_a": run("ref_a", protocol=protocol), "ref_b": run("ref_b", protocol=protocol)}
    controls = {n: run(n, IDS, protocol=protocol) for n in protocol.controls}
    controls["safe_static"] = run("safe_static", IDS, protocol=protocol, status="CONTROLLER_CRASH")
    out = validity.assess(receipt, witnesses, controls, protocol)
    assert out["verdict"] == "INCOMPLETE" and "safe_static:did_not_run" in out["problems"]
    controls["safe_static"] = run("safe_static", [d for d in IDS if d not in of(family="nominal")[:21]], protocol=protocol)
    controls["noop"] = run("noop", IDS[1:], protocol=protocol)  # one passed day: over the zero cap
    out = validity.assess(receipt, witnesses, controls, protocol)
    assert out["verdict"] == "FAIL" and out["gates"]["V4_floor"] is False and out["gates"]["V5_baseline"] is True
    del controls["safe_static"]
    assert "control_set" in validity.assess(receipt, witnesses, controls, protocol)["problems"]


@pytest.mark.parametrize("edit", [
    {"more_than": {"OTHER": [1, 2]}}, {"at_most": {"DISRUPT": [4, 3]}}, {"gap_to_best_witness": {"split": "dev", "ratio": [2, 5]}},
    {"more_than": {}, "at_most": {}}, {"sha256": "abc"}, {"extra": 1},
])
def test_malformed_baseline_definitions_are_refused(tmp_path, edit):
    with pytest.raises(ValueError):
        baseline_protocol(tmp_path, **edit)


def test_protocol_1_has_no_baselines_and_keeps_its_four_gates():
    assert P1.baselines == {} and set(judge()["gates"]) == {"generation", "V1_solvable", "V2_grading", "V4_floor"}
    assert "baselines" not in judge()


def test_protocol_2_definition_is_the_frozen_one():
    """docs/validation/validity-2/PROTOCOL.md, value by value."""
    p2 = validity.load_protocol(HERE / "protocols" / "validity-2.json")
    assert p2.sha256 == "bed1866bb6c4151694efa2766cf1d8933e398054768cd604d4b651c44710bde6"
    assert p2.id == "conveyorbench-validity/2" and p2.generator == "conveyorbench.scenarios/0.5" and p2.drawn == 120
    assert (p2.max_rejection, p2.min_scored, p2.min_scored_cell, p2.max_control) == ((1, 5), (95, 100), (90, 100), (0, 100))
    assert set(p2.witnesses) == {"ref_a", "ref_b"} and set(p2.baselines) == {"safe_static", "naive"}
    assert set(p2.controls) == {"noop", "trivial_all_stop", "trivial_nearest", "trivial_random", "trivial_recirculate"}
    assert p2.baselines["safe_static"] | {"sha256": ""} == {"sha256": "", "more_than": {"NOMINAL": (1, 2)}, "at_most": {"DISRUPT": (1, 3)},
                                                             "gap_to_best_witness": {"split": "hidden-id", "ratio": (2, 5)}}
    assert p2.baselines["naive"]["at_most"] == {f: (1, 10) for f in p2.families} and p2.baselines["naive"]["more_than"] == {}
    assert p2.limits == P1.limits and (p2.workers, p2.control_repeat, p2.submission_wall_ms) == (2, 24, 72_000_000)
    assert len(set(p2.pins.values())) == 9 and not set(p2.pins.values()) & set(P1.pins.values())


def test_baseline_rules_reject_the_day_next_to_each_boundary_on_drawn_and_on_scored_days(tmp_path):
    """Outside review of protocol 2: every threshold needs its rejecting neighbour, also on a non-round population."""
    protocol = baseline_protocol(tmp_path)
    nominal, disrupt, hidden_id = of(family="nominal"), of(family="disrupt"), of("hidden-id")
    gap35 = of("hidden-id", "nominal") + of("hidden-id", "surge")[:25]  # 55 of 90: gap 35, one day short
    assert judge_baseline(protocol, gap35)["baselines"]["safe_static"]["drawn"]["gap:hidden-id"]["ok"] is False
    # Scored population: both witnesses miss the same three hidden-id days, so 87 hidden-id days are scored. (They are DISRUPT days: ids sort by family.)
    missed = hidden_id[:3]
    out = judge_baseline(protocol, nominal[3:24] + disrupt[:13], a=missed, b=missed)  # 21 passes, none on a missed day
    row = out["baselines"]["safe_static"]
    assert out["scored"] == 117 and row["scored"]["more_than:NOMINAL"] == {"passed": 21, "days": 40, "ok": True}
    assert row["scored"]["gap:hidden-id"]["days"] == 87 and row["scored"]["gap:hidden-id"]["best_witness"] == 87
    # 87 scored hidden-id days need a gap of at least 34.8, so 35: a baseline with 52 passes there is in, with 53 out.
    base = [d for d in hidden_id if d not in missed]
    for passes, ok in ((52, True), (53, False)):
        got = judge_baseline(protocol, base[:passes], a=missed, b=missed)["baselines"]["safe_static"]["scored"]["gap:hidden-id"]
        assert (got["passed"], got["ok"]) == (passes, ok)
    # A third of 39 scored DISRUPT days is 13; 14 is over.
    miss_d = [disrupt[0]]
    for n, ok in ((13, True), (14, False)):
        got = judge_baseline(protocol, nominal[:21] + disrupt[1:1 + n], a=miss_d, b=miss_d)["baselines"]["safe_static"]["scored"]["at_most:DISRUPT"]
        assert (got["days"], got["passed"], got["ok"]) == (39, n, ok)


def test_verdict_discloses_passes_per_cell_for_every_program(tmp_path):
    protocol = baseline_protocol(tmp_path)
    out = judge_baseline(protocol, of("hidden-id", "surge")[:2] + of(family="nominal")[:21])
    assert out["passed_per_cell"]["safe_static"]["hidden-id:SURGE"] == 2 and out["passed_per_cell"]["ref_a"]["hidden-shift:DISRUPT"] == 10
    assert out["passed_per_cell"]["noop"] == {c: 0 for c in protocol.cells}


def test_protocol_3_is_protocol_2_with_generator_0_6():
    """docs/validation/validity-3/PROTOCOL.md: every rule, program and setting is protocol 2's."""
    raw2 = json.loads((HERE / "protocols" / "validity-2.json").read_bytes())
    raw3 = json.loads((HERE / "protocols" / "validity-3.json").read_bytes())
    changed = {k for k in raw2 if raw2[k] != raw3[k]}
    assert changed == {"protocol", "key_id_prefix", "generator"} and set(raw2) == set(raw3)
    p3 = validity.load_protocol(HERE / "protocols" / "validity-3.json")
    assert (p3.id, p3.key_id_prefix, p3.generator) == ("conveyorbench-validity/3", "validity-3", "conveyorbench.scenarios/0.6")
    assert p3.sha256 == "70e68c57e112e8cce1f2215bca5aa7ec0de12232dd5d5b8d5bc367a2ed33909f"
