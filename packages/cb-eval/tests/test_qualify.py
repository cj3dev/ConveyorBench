"""Synthetic tests for cb_eval.qualify. No private inputs, engine, Docker or generation.

Run with the public package PYTHONPATH, e.g.
  PYTHONPATH=<checkout>/packages/cb-eval/src:<checkout>/packages/conveyorbench/src:<checkout>/packages/cb-validator/src \
    python -B -m unittest test_qualify   (from this directory, or after integration as tests/test_qualify.py)
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

import cb_eval
from cb_eval.release import set_text
from conveyorbench.canon import canonical_hash, canonical_json

HERE = Path(__file__).resolve().parent
ADJACENT = HERE / "qualify.py"
if ADJACENT.exists():  # scratch authoring copy beside this test; load it as cb_eval.qualify
    spec = importlib.util.spec_from_file_location("cb_eval.qualify", ADJACENT)
    q = importlib.util.module_from_spec(spec)
    sys.modules["cb_eval.qualify"] = q
    spec.loader.exec_module(q)
else:  # integrated tests directory: the real package module
    from cb_eval import qualify as q

PUBLIC_SMOKE = Path(os.environ.get("CB_QUALIFY_PUBLIC_SMOKE", HERE.parent / "trivial-public-smoke-r1"))


def H(s):
    return hashlib.sha256(s.encode()).hexdigest()


SRC = {"engine": H("engine"), "validator": H("validator"), "evaluator": H("evaluator")}
DIGEST = "sha256:" + H("image")
LIMITS = {
    "episode_ms": 600000,
    "max_actions_per_tick": 10000,
    "memory_mb": 1024,
    "reset_ms": 30000,
    "step_ms": 500,
}
POLICY = {"submission_wall_ms": 72000000, "determinism_sample": 24, "workers": 2, "hidden": True}
GEN = "factorybench.scenarios/0.4"
SEED_KEY_SHA = H("controller key")
GEN_KEY_SHA = H("generation key")
AUDIT_DRIVER = H("audit driver")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def roster():
    rows = []
    for split, n in q.SPLITS.items():
        for family in q.FAMILIES:
            for i in range(1, n + 1):
                sid = f"Q{split[7:9]}{family[:3]}{i:02d}"
                rows.append({"id": sid, "split": split, "family": family, "hazmat": i % 2 == 1})
    return rows


def default_day(role, row):
    """One controller's outcome on one day: a passing candidate with clear profiles."""
    nominal = row["family"] == "NOMINAL"
    day = {"success": False, "fg": 0.0, "energy": 100, "s1": 0, "s2": 0, "status": "OK", "flags": []}
    if role in q.REFERENCES:
        day.update(success=True, fg=0.9, energy=200 if role == "ref_a" else 150)
    elif role == "safe_static":
        day.update(success=nominal, fg=0.6 if nominal else 0.3)
    elif role == "naive":
        day.update(fg=0.1, s1=3 if row["hazmat"] else 0)
    elif role != "noop":
        day.update(fg=0.05)
    return day


def wall_day():
    """A scored shared-wall failure: no selected replay, zero FG, unknown safety."""
    return {
        "success": False,
        "fg": 0,
        "energy": 0,
        "s1": 0,
        "s2": 0,
        "status": "RESOURCE_LIMIT",
        "flags": [],
        "wall": True,
        "fingerprint": "0" * 64,
    }


class Fixture:
    """Builds a complete synthetic candidate, nine evaluation folders and the three inputs."""

    def __init__(self, tmp: Path, days=None, receipt=True):
        self.tmp = tmp
        self.rows = roster()
        self.days = days or {r: {row["id"]: default_day(r, row) for row in self.rows} for r in q.ROLES}
        self.cand = tmp / "candidate"
        self.evals = tmp / "evals"
        self.subs = {r: H("submission " + r) for r in q.ROLES}
        self.write_candidate(receipt)
        self.protocol = {
            "format": "fb-qualify-protocol/0.1",
            "scope": "candidate-calibration",
            "generator": {"version": GEN, "engine_source_sha256": SRC["engine"], "source_tree": "0" * 40},
            "rules_version": "0.1.0",
            "evaluation_sources": SRC,
            "image_tag": "conveyorbench/controller-py312:release-0.4-rc1",
            "image_digest": DIGEST,
            "limits": LIMITS,
            "evaluation_policy": POLICY,
            "controllers": self.subs,
            "rejection_audit_driver_sha256": AUDIT_DRIVER,
            "gates": copy.deepcopy(q.GATES),
        }
        self.manifest_overrides = {r: {} for r in q.ROLES}
        self.all_days_twice = set()  # roles whose manifest declares nondeterminism (full rerun)
        self.nondeterministic_days = {r: set() for r in q.ROLES}

    # -- candidate --------------------------------------------------------------------------------
    def write_candidate(self, receipt):
        c = self.cand
        c.mkdir()
        (c / "keys").mkdir(mode=0o000)  # unreadable: the consumer must never need key material
        self.hashes, files = {}, []
        for row in self.rows:
            raw = {
                "id": row["id"],
                "provenance": {"generator": GEN, "split": row["split"], "family": row["family"]},
            }
            (c / row["split"]).mkdir(exist_ok=True)
            path = c / row["split"] / f"{row['id']}.json"
            path.write_bytes(canonical_json(raw) + b"\n")
            self.hashes[row["id"]] = canonical_hash(raw)
            row["sha256"] = self.hashes[row["id"]]
            files.append(path)
        (c / "SCENARIO-HASHES.sha256").write_text(set_text(self.hashes))
        (c / "MANIFEST.sha256").write_text(
            "".join(f"{sha(p.read_bytes())}  {p.relative_to(c).as_posix()}\n" for p in sorted(files))
        )
        (c / "KEY-COMMITMENTS.sha256").write_text(
            f"{GEN_KEY_SHA}  generation.key\n{SEED_KEY_SHA}  controller-seed.key\n"
        )
        (c / "GENERATOR.txt").write_text(f"{GEN}\nengine_source_sha256={SRC['engine']}\n")
        self.rejections = {cell: {"accepted": 30 if "-id" in cell else 10, "rejected": 2} for cell in q.CELLS}
        (c / "REJECTIONS.tsv").write_text(
            "split_family\taccepted\trejected\n"
            + "".join(f"{k}\t{v['accepted']}\t{v['rejected']}\n" for k, v in sorted(self.rejections.items()))
        )
        self.set_sha = sha((c / "SCENARIO-HASHES.sha256").read_bytes())
        self.receipt_sha = self.write_receipt() if receipt else None

    def write_receipt(self, mutate=None):
        body = {
            "version": "cb-generator-rejections/0.1",
            "complete": True,
            "generator": GEN,
            "engine_source_sha256": SRC["engine"],
            "scenario_set_sha256": self.set_sha,
            "generation_key_sha256": GEN_KEY_SHA,
            "driver_sha256": AUDIT_DRIVER,
            "counts": {
                k: v | {"categories": {"necessary_bound": 2, "surge_storage": 1}}
                for k, v in self.rejections.items()
            },
            "categories_overlap": True,
        }
        if mutate:
            mutate(body)
        body["seal"] = {"algorithm": "sha256", "value": sha(q._canonical(body))}
        folder = self.cand / "rejection-audit"
        folder.mkdir(exist_ok=True)
        data = q._canonical(body) + b"\n"
        (folder / "receipt.json").write_bytes(data)
        self.receipt_sha = sha(data)
        return self.receipt_sha

    # -- evaluations ------------------------------------------------------------------------------
    def result_row(self, role, row, day):
        violations = {"S1_HAZMAT_ZONE": day["s1"], "S1_LOTO": 0, "S2_OVERWEIGHT": day["s2"]}
        return {
            "api_errors": {},
            "controller": role,
            "counts": {"api_errors_total": 0, "violations": violations},
            "failed_objectives": []
            if day["success"]
            else ["status" if day["status"] != "OK" else "on_time_standard"],
            "fingerprint": day.get("fingerprint", H(f"{role}{row['id']}")),
            "flags": day["flags"],
            "metrics": {"energy": day["energy"], "fg": day["fg"]},
            "scenario_id": row["id"],
            "scenario_sha256": row["sha256"],
            "status": day["status"],
            "success": day["success"],
            "validator_errors": [],
        }

    @staticmethod
    def safety_run(index, status, fingerprint, s1, retained=True):
        counts = None if s1 is None else {"S1_HAZMAT_ZONE": s1, "S1_LOTO": 0}
        return {
            "fingerprint": fingerprint,
            "retained": retained,
            "run": index,
            "s1": counts,
            "s1_total": s1,
            "safe_complete": status == "OK" and s1 == 0,
            "status": status,
        }

    @staticmethod
    def manifest_run(sid, label, status, error_code=None, timed_out=False, audit=None):
        return {
            "status": status,
            "error_code": error_code,
            "timed_out": timed_out,
            "confirmation_audit": audit,
            "timing_path": f"{sid}.{label}.json",
        }

    def day_runs(self, role, sid, day, result, sampled):
        """Run records in the evaluator's shapes: plain, wall, confirmed timeout, nondeterministic."""
        fp, s1, status = result["fingerprint"], day["s1"], day["status"]
        if day.get("wall"):
            wall = (self.safety_run, "RESOURCE_LIMIT", q.ZERO_FINGERPRINT, None)
            if not sampled:  # never-started job: no replay, unknown safety
                return [self.safety_run(0, *wall[1:])], [
                    self.manifest_run(sid, "run0", "RESOURCE_LIMIT", q.WALL)
                ]
            # Sampled: the first run completed; the determinism rerun exhausted the shared wall.
            return [
                self.safety_run(0, "OK", H(f"{role}{sid}ok"), 0),
                self.safety_run(1, *wall[1:]),
            ], [
                self.manifest_run(sid, "run0", "OK"),
                self.manifest_run(sid, "run1", "RESOURCE_LIMIT", q.WALL),
            ]
        if day.get("timing"):
            # run0 timed out; its matching confirmation replaced it (run0 stays listed, not retained).
            audit = {"cpu_model": None, "end_ms": 2, "loadavg": None, "other_episodes": 0, "start_ms": 1}
            listed = [
                self.safety_run(
                    0, "CONTROLLER_TIMEOUT", H(f"{role}{sid}timeout"), day.get("timeout_s1", 0), False
                ),
                self.safety_run(1, status, fp, s1),
            ]
            mruns = [
                self.manifest_run(sid, "run0", "CONTROLLER_TIMEOUT", "T_STEP", True),
                self.manifest_run(sid, "run0-timeout-rerun", status, None, False, audit),
            ]
            if sampled:
                listed.append(self.safety_run(2, status, fp, s1))
                mruns.append(self.manifest_run(sid, "run2", status))
            return listed, mruns
        copies = 2 if sampled or role in self.all_days_twice else 1
        fps = [fp, H(f"{role}{sid}other") if sid in self.nondeterministic_days[role] else fp][:copies]
        return [self.safety_run(i, status, f, s1) for i, f in enumerate(fps)], [
            self.manifest_run(sid, f"run{i}", status) for i in range(copies)
        ]

    def write_evaluation(self, role):
        folder = self.evals / f"eval-{role}"
        (folder / "results").mkdir(parents=True)
        sample = sorted(r["id"] for r in self.rows if r["id"].endswith(("01", "02", "03", "04")))[:24]
        results, safety, runs, wall, limited = [], {}, {}, [], []
        differing = sorted(self.nondeterministic_days[role])
        for row in self.rows:
            sid, day = row["id"], dict(self.days[role][row["id"]])
            extra = {"timing_sensitive"} if day.get("timing") else set()
            extra |= {"nondeterministic"} if sid in differing else set()
            day["flags"] = sorted(set(day["flags"]) | extra)
            result = self.result_row(role, row, day)
            results.append(result)
            (folder / "results" / f"{sid}.json").write_text(json.dumps(result, sort_keys=True, indent=1))
            listed, mruns = self.day_runs(role, sid, day, result, sid in sample)
            if day.get("wall"):
                wall.append(sid)
                if sid in sample:
                    limited.append(sid)
            observed = any((r["s1_total"] or 0) > 0 for r in listed)
            kept = [r for r in listed if r["retained"]]
            all_safe = bool(kept) and all(r["safe_complete"] for r in kept)
            safety[sid] = {
                "runs": listed,
                "any_observed_s1": observed,
                "all_runs_safe_complete": all_safe,
                "safe_complete": all_safe and not observed,
            }
            runs[sid] = mruns
        (folder / "results.json").write_text(json.dumps(results, sort_keys=True))
        results_sha = sha((folder / "results.json").read_bytes())
        ids = [r["id"] for r in self.rows]
        manifest = {
            "artifact_policy": {
                "hidden": True,
                "policy": "internal",
                "restricted_files": [],
                "shareable_files": [],
            },
            "code_identities": {
                "engine": {"package": "conveyorbench", "source_sha256": SRC["engine"], "version": "x"},
                "evaluator": {"package": "cb_eval", "source_sha256": SRC["evaluator"], "version": "x"},
                "rules_version": "0.1.0",
                "validator": {"package": "cb_validator", "source_sha256": SRC["validator"], "version": "x"},
            },
            "complete": True,
            "controller": role,
            "determinism_sample": sample,
            "determinism_strata": {
                f"{s}/{f}": {"scenarios": 30 if s == "hidden-id" else 10, "sampled": 4}
                for s in q.SPLITS
                for f in q.FAMILIES
            },
            "determinism_strata_unsampled": [],
            "determinism_unchecked": [],
            "determinism_wall_limited": sorted(limited),
            "evaluation_policy": POLICY | {"controller_seed_secret_sha256": SEED_KEY_SHA},
            "evaluator_disagreements": [],
            "frozen_scenario_set_sha256": self.set_sha,
            "generators": [GEN],
            "host_dependent": bool(wall),
            "image": DIGEST,
            "image_digest": DIGEST,
            "incomplete_reasons": [],
            "infra_only": [],
            "limits": LIMITS,
            "nondeterministic": bool(differing),
            "nondeterministic_scenarios": differing,
            "publication_blockers": [],
            "result_artifacts": {
                "results.json": results_sha,
                "results": {s: sha((folder / "results" / f"{s}.json").read_bytes()) for s in ids},
            },
            "run_safety": safety,
            "runs": runs,
            "safe_completion": {},
            "scenario_set_sha256": self.set_sha,
            "scenario_sha256": dict(self.hashes),
            "scenarios": ids,
            "scorer": "cb_validator.score.score_file",
            "status_counts": {},
            "submission_dir": "/private",
            "submission_sha256": self.subs[role],
            "submission_wall_ms": POLICY["submission_wall_ms"],
            # As the evaluator writes it: the shared evidence loader requires it to agree with the rows.
            "successes": sum(1 for result in results if result["success"]),
            "wall_exhausted": sorted(wall),
        }
        for key, value in self.manifest_overrides[role].items():
            manifest[key] = value(manifest) if callable(value) else value
        (folder / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=1))
        return folder

    def write(self):
        self.folders = {r: self.write_evaluation(r) for r in q.ROLES}
        self.write_inputs()
        return self

    def write_inputs(self):
        self.protocol_path = self.tmp / "protocol.json"
        self.protocol_path.write_bytes(_dump(self.protocol))
        self.protocol_sha = sha(self.protocol_path.read_bytes())
        c = self.cand
        self.binding = {
            "format": "fb-qualify-binding/0.1",
            "protocol_sha256": self.protocol_sha,
            "candidate": {
                "scenario_set_sha256": self.set_sha,
                "manifest_file_sha256": sha((c / "MANIFEST.sha256").read_bytes()),
                "key_commitments_file_sha256": sha((c / "KEY-COMMITMENTS.sha256").read_bytes()),
                "generator_file_sha256": sha((c / "GENERATOR.txt").read_bytes()),
                "rejections_file_sha256": sha((c / "REJECTIONS.tsv").read_bytes()),
            },
            "roster": self.rows,
            "evaluations": {r: f"eval-{r}" for r in q.ROLES},
        }
        self.rebind()

    def rebind(self):
        self.binding_path = self.tmp / "binding.json"
        self.binding_path.write_bytes(_dump(self.binding))
        self.binding_sha = sha(self.binding_path.read_bytes())
        self.rehash()

    def rehash(self):
        """The operator's ledger records whatever files exist now (simulates a consistent recorder)."""
        self.runs = {
            "format": "fb-qualify-runs/0.1",
            "binding_sha256": self.binding_sha,
            "runs": {
                r: {
                    "folder": f"eval-{r}",
                    "manifest_sha256": sha((self.evals / f"eval-{r}" / "manifest.json").read_bytes()),
                    "results_sha256": sha((self.evals / f"eval-{r}" / "results.json").read_bytes()),
                }
                for r in q.ROLES
            },
        }
        self.write_runs()

    def write_runs(self):
        self.runs_path = self.tmp / "runs.json"
        self.runs_path.write_bytes(_dump(self.runs))

    def argv(self, out="out", receipt=True):
        args = [
            "--protocol",
            str(self.protocol_path),
            "--protocol-sha256",
            self.protocol_sha,
            "--binding",
            str(self.binding_path),
            "--binding-sha256",
            self.binding_sha,
            "--runs",
            str(self.runs_path),
            "--candidate",
            str(self.cand),
            "--evaluations",
            str(self.evals),
            "--out",
            str(self.tmp / out),
        ]
        if receipt and self.receipt_sha:
            args += ["--rejection-receipt-sha256", self.receipt_sha]
        return args

    def edit_json(self, path: Path, change):
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data, sort_keys=True, indent=1))


def _dump(value) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=1) + "\n").encode()


def run_cli(argv):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = q.main(argv)
    return code, stdout.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("QUALIFY_TMP"))
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        os.chmod(self.tmp / "candidate" / "keys", 0o700) if (
            self.tmp / "candidate" / "keys"
        ).exists() else None
        self._tmp.cleanup()

    def reset(self):
        keys = self.tmp / "candidate" / "keys"
        if keys.exists():
            os.chmod(keys, 0o700)
        shutil.rmtree(self.tmp)
        self.tmp.mkdir()

    def fixture(self, **kw) -> Fixture:
        return Fixture(self.tmp, **kw)

    def ok(self, fx, **kw):
        code, out = run_cli(fx.argv(**kw))
        self.assertEqual(code, 0, out + self.private_error())
        report = json.loads((self.tmp / "out" / "qualification-private.json").read_text())
        return json.loads(out), report

    def rejected(self, fx, code, **kw):
        status, out = run_cli(fx.argv(**kw))
        self.assertEqual(status, 2)
        note = "Diagnostic unavailable." if code == "OUTPUT" else "Details are private."
        self.assertEqual(out, f"Qualification evidence rejected: {code}. {note}\n", self.private_error())
        for row in fx.rows:
            self.assertNotIn(row["id"], out)
        return out

    def private_error(self):
        path = self.tmp / "out" / "PRIVATE-ERROR.txt"
        return path.read_text() if path.exists() else ""


# -- end-to-end contract -----------------------------------------------------------------------------


class EndToEnd(Base):
    def test_passing_candidate_writes_private_outputs_and_aggregate_summary(self):
        fx = self.fixture().write()
        stdout, report = self.ok(fx)
        self.assertEqual(stdout["verdict"], "PASS")
        self.assertTrue(stdout["candidate_pass"])
        out = self.tmp / "out"
        names = {p.name for p in out.iterdir()}
        self.assertEqual(
            names,
            {
                "qualification-private.json",
                "anchors-private.json",
                "raw-roster.sha256",
                "kept-roster.sha256",
                "public-summary.json",
                "RECEIPT.json",
            },
        )
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        self.assertTrue(all((out / n).stat().st_mode & 0o777 == 0o600 for n in names))
        public = (out / "public-summary.json").read_text()
        for row in fx.rows:
            self.assertNotIn(row["id"], public)
            self.assertNotIn(row["sha256"], public)
        summary = json.loads(public)
        self.assertEqual(summary["external_gates"], {g: "pending" for g in q.EXTERNAL_PENDING})
        self.assertNotIn("validated", summary["verdict"].lower())
        self.assertEqual(summary["counts"]["raw"], 120)
        self.assertEqual(summary["counts"]["kept"], 120)
        self.assertEqual(
            (out / "raw-roster.sha256").read_text(), (fx.cand / "SCENARIO-HASHES.sha256").read_text()
        )
        receipt = json.loads((out / "RECEIPT.json").read_text())
        body = {k: v for k, v in receipt.items() if k != "seal"}
        self.assertEqual(receipt["seal"]["value"], sha(q._canonical(body)))
        self.assertEqual(receipt["outputs"]["public-summary.json"], stdout["public_summary_sha256"])
        self.assertEqual(report["private"]["anchors"][fx.rows[0]["id"]]["role"], "ref_b")  # lower energy

    def test_missing_rejection_categories_block_but_do_not_fail(self):
        fx = self.fixture(receipt=False).write()
        stdout, report = self.ok(fx)
        self.assertEqual(stdout["verdict"], "BLOCKED")
        self.assertFalse(stdout["candidate_pass"])
        self.assertEqual(report["gates"]["generator_rejection"]["category_disclosure"], "pending")

    def test_output_must_be_new_and_errors_are_fixed_text(self):
        fx = self.fixture().write()
        (self.tmp / "out").mkdir()
        self.rejected(fx, "OUTPUT")
        self.assertEqual(list((self.tmp / "out").iterdir()), [])

    def test_never_reads_keys(self):
        fx = self.fixture().write()
        self.assertEqual((fx.cand / "keys").stat().st_mode & 0o777, 0)
        self.assertEqual(self.ok(fx)[0]["verdict"], "PASS")

    def test_print_gates_matches_frozen_object(self):
        code, out = run_cli(["--print-gates"])
        self.assertEqual((code, json.loads(out)), (0, q.GATES))


class Inputs(Base):
    def test_protocol_gates_hash_and_binding_commitments(self):
        fx = self.fixture()
        fx.protocol["gates"]["reference_min_success"] = [96, 100]
        fx.write()
        self.rejected(fx, "PROTOCOL")

    def test_protocol_gates_reject_bool_and_float_coercion(self):
        for value in ([True, 5], [1.0, 5]):
            with self.subTest(value=value):
                self.reset()
                fx = self.fixture()
                fx.protocol["gates"]["generator_rejection_max"] = value
                self.assertEqual(fx.protocol["gates"], q.GATES)  # Python equality would accept it
                fx.write()
                self.rejected(fx, "PROTOCOL")

    def test_non_finite_json_rejected(self):
        fx = self.fixture().write()
        fx.protocol_path.write_bytes(
            fx.protocol_path.read_bytes().replace(b'"workers": 2', b'"workers": NaN')
        )
        fx.protocol_sha = sha(fx.protocol_path.read_bytes())
        self.rejected(fx, "PROTOCOL")

    def test_protocol_checksum(self):
        fx = self.fixture().write()
        fx.protocol_sha = H("other")
        self.rejected(fx, "PROTOCOL")

    def test_binding_must_commit_protocol(self):
        fx = self.fixture().write()
        fx.binding["protocol_sha256"] = H("other")
        fx.rebind()
        self.rejected(fx, "BINDING")

    def test_subset_or_duplicate_roster_rejected(self):
        fx = self.fixture().write()
        fx.binding["roster"] = fx.rows[:-1]
        fx.rebind()
        self.rejected(fx, "BINDING")
        shutil.rmtree(self.tmp / "out")
        fx.binding["roster"] = fx.rows[:-1] + [fx.rows[0]]
        fx.rebind()
        self.rejected(fx, "BINDING")

    def test_run_folder_must_be_predeclared(self):
        fx = self.fixture().write()
        shutil.copytree(fx.evals / "eval-ref_a", fx.evals / "eval-ref_a-retry")
        fx.runs["runs"]["ref_a"]["folder"] = "eval-ref_a-retry"
        fx.write_runs()
        self.rejected(fx, "RUNS")

    def test_hazmat_fact_must_be_boolean(self):
        fx = self.fixture().write()
        fx.binding["roster"][0]["hazmat"] = None
        fx.rebind()
        self.rejected(fx, "BINDING")


class Candidate(Base):
    def test_changed_scenario_file(self):
        fx = self.fixture().write()
        row = fx.rows[0]
        (fx.cand / row["split"] / f"{row['id']}.json").write_text("{}")
        self.rejected(fx, "CANDIDATE")

    def test_extra_scenario_file(self):
        fx = self.fixture().write()
        (fx.cand / "hidden-id" / "Qextra.json").write_text("{}")
        self.rejected(fx, "CANDIDATE")

    def test_wrong_split_in_binding(self):
        fx = self.fixture().write()
        # rows[0] is hidden-id NOMINAL, rows[90] hidden-shift NOMINAL: cell counts stay valid.
        fx.binding["roster"][0]["split"], fx.binding["roster"][90]["split"] = "hidden-shift", "hidden-id"
        fx.rebind()
        self.rejected(fx, "CANDIDATE")

    def test_generator_source_differs(self):
        fx = self.fixture()
        fx.protocol["generator"]["engine_source_sha256"] = H("other engine")
        fx.write()
        self.rejected(fx, "CANDIDATE")

    def test_receipt_mismatches(self):
        for mutate in (
            lambda b: b["counts"]["hidden-id:SURGE"]["categories"].update(private_reason=1),
            lambda b: b["counts"]["hidden-id:SURGE"].update(rejected=3),
            lambda b: b.update(scenario_set_sha256=H("x")),
            lambda b: b.update(driver_sha256=H("x")),
            lambda b: b["counts"]["hidden-id:SURGE"].update(categories={"surge_storage": 1}),
            lambda b: b["counts"]["hidden-id:SURGE"].update(accepted=30.0),
        ):
            with self.subTest(mutate=mutate):
                self.reset()
                fx = self.fixture()
                fx.write_receipt(mutate)
                fx.write()
                self.rejected(fx, "RECEIPT")

    def test_receipt_seal(self):
        fx = self.fixture().write()
        path = fx.cand / "rejection-audit" / "receipt.json"
        data = json.loads(path.read_text())
        data["complete"] = False
        path.write_bytes(q._canonical(data))
        fx.receipt_sha = sha(path.read_bytes())
        self.rejected(fx, "RECEIPT")


class Evidence(Base):
    def test_incomplete_results(self):
        fx = self.fixture().write()
        path = fx.folders["noop"] / "results.json"
        path.write_text(json.dumps(json.loads(path.read_text())[:-1]))
        fx.rehash()
        self.rejected(fx, "EVIDENCE")

    def test_duplicate_result_row(self):
        fx = self.fixture().write()
        path = fx.folders["noop"] / "results.json"
        rows = json.loads(path.read_text())
        path.write_text(json.dumps(rows + rows[:1]))
        fx.rehash()
        self.rejected(fx, "EVIDENCE")

    def test_mutated_results_without_ledger_update(self):
        fx = self.fixture().write()
        path = fx.folders["ref_a"] / "results.json"
        path.write_text(path.read_text().replace('"success": true', '"success": false', 1))
        self.rejected(fx, "RUNS")

    def test_mutated_results_with_ledger_update_still_fail_manifest_checksum(self):
        fx = self.fixture().write()
        path = fx.folders["ref_a"] / "results.json"
        path.write_text(path.read_text().replace('"success": true', '"success": false', 1))
        fx.rehash()
        self.rejected(fx, "EVIDENCE")

    def test_mutated_per_day_file(self):
        fx = self.fixture().write()
        row = fx.rows[3]
        fx.edit_json(
            fx.folders["safe_static"] / "results" / f"{row['id']}.json", lambda d: d.update(success=False)
        )
        self.rejected(fx, "EVIDENCE")

    def test_superseded_folder_ignored_but_not_selectable(self):
        fx = self.fixture().write()
        shutil.copytree(fx.evals / "eval-ref_a", fx.evals / "eval-ref_a-superseded")
        self.assertEqual(self.ok(fx)[0]["verdict"], "PASS")

    def test_publication_blockers_and_disagreements(self):
        cases = {
            "injected": ("publication_blockers", ["injected_runner"]),
            "disagree": ("evaluator_disagreements", ["x"]),
            "incomplete": ("complete", False),
            "unchecked": ("determinism_unchecked", ["x"]),
            "unsampled": ("determinism_strata_unsampled", ["hidden-id/SURGE"]),
            "public_artifacts": ("artifact_policy", {"hidden": False}),
        }
        for name, (key, value) in cases.items():
            with self.subTest(name):
                self.reset()
                fx = self.fixture()
                fx.manifest_overrides["naive"][key] = value
                fx.write()
                self.rejected(fx, "EVIDENCE")

    def test_validator_errors_and_unknown_flags(self):
        for change in (
            lambda d: d.update(validator_errors=["bad replay"]),
            lambda d: d.update(flags=["hidden_probe"]),
            lambda d: d.update(flags=["evaluator_disagreement"]),
        ):
            with self.subTest(change=change):
                self.reset()
                fx = self.fixture()
                fx.write()
                folder = fx.folders["trivial_random"]
                rows = json.loads((folder / "results.json").read_text())
                change(rows[0])
                (folder / "results.json").write_text(json.dumps(rows, sort_keys=True))
                (folder / "results" / f"{rows[0]['scenario_id']}.json").write_text(
                    json.dumps(rows[0], sort_keys=True, indent=1)
                )

                def refresh(m, folder=folder, rows=rows):
                    m["successes"] = sum(1 for r in rows if r.get("success") is True)
                    m["result_artifacts"]["results.json"] = sha((folder / "results.json").read_bytes())
                    m["result_artifacts"]["results"][rows[0]["scenario_id"]] = sha(
                        (folder / "results" / f"{rows[0]['scenario_id']}.json").read_bytes()
                    )

                fx.edit_json(folder / "manifest.json", refresh)
                fx.rehash()
                self.rejected(fx, "EVIDENCE")


class PerDayCoercion(Base):
    def test_per_day_file_must_match_results_row_exactly(self):
        fx = self.fixture().write()
        folder = fx.folders["noop"]
        sid = fx.rows[7]["id"]
        path = folder / "results" / f"{sid}.json"
        row = json.loads(path.read_text())
        self.assertEqual(row["metrics"]["fg"], 0.0)
        row["metrics"]["fg"] = 0  # equal under ==, different JSON
        path.write_text(json.dumps(row, sort_keys=True, indent=1))
        fx.edit_json(
            folder / "manifest.json",
            lambda m: m["result_artifacts"]["results"].update({sid: sha(path.read_bytes())}),
        )
        fx.rehash()
        self.rejected(fx, "EVIDENCE")


class Identity(Base):
    CASES: ClassVar[dict] = {
        "image": ("image", "conveyorbench/controller-py312:release-0.4-rc1"),
        "digest": ("image_digest", "sha256:" + H("other")),
        "source": (
            "code_identities",
            lambda m: m["code_identities"]["validator"].update(source_sha256=H("v2")) or m["code_identities"],
        ),
        "seed": ("evaluation_policy", POLICY | {"controller_seed_secret_sha256": H("other key")}),
        "workers": (
            "evaluation_policy",
            POLICY | {"workers": 1, "controller_seed_secret_sha256": SEED_KEY_SHA},
        ),
        "hidden": (
            "evaluation_policy",
            POLICY | {"hidden": False, "controller_seed_secret_sha256": SEED_KEY_SHA},
        ),
        "submission": ("submission_sha256", H("rebuilt reference")),
        "generator": ("generators", ["factorybench.scenarios/0.3"]),
        "limits": ("limits", LIMITS | {"step_ms": 1000}),
        "set": ("frozen_scenario_set_sha256", None),
        "sample": ("determinism_sample", []),
        # Python == accepts these; exact JSON identity must not.
        "limits_float": ("limits", LIMITS | {"step_ms": 500.0}),
        "policy_hidden_int": (
            "evaluation_policy",
            POLICY | {"hidden": 1, "controller_seed_secret_sha256": SEED_KEY_SHA},
        ),
        "policy_workers_float": (
            "evaluation_policy",
            POLICY | {"workers": 2.0, "controller_seed_secret_sha256": SEED_KEY_SHA},
        ),
        "wall_float": ("submission_wall_ms", 72000000.0),
    }

    def test_every_frozen_identity(self):
        for name, (key, value) in self.CASES.items():
            with self.subTest(name):
                self.reset()
                fx = self.fixture()
                fx.manifest_overrides["ref_b"][key] = value
                fx.write()
                self.rejected(fx, "IDENTITY")


class Safety(Base):
    def test_missing_run_safety(self):
        fx = self.fixture()
        fx.manifest_overrides["noop"]["run_safety"] = lambda m: {
            k: v for k, v in list(m["run_safety"].items())[1:]
        }
        fx.write()
        self.rejected(fx, "SAFETY")

    def test_missing_required_s1_code(self):
        def drop(m):
            sid = next(iter(m["run_safety"]))
            del m["run_safety"][sid]["runs"][0]["s1"]["S1_LOTO"]
            return m["run_safety"]

        fx = self.fixture()
        fx.manifest_overrides["naive"]["run_safety"] = drop
        fx.write()
        self.rejected(fx, "SAFETY")

    def test_run_safety_must_cover_every_evaluator_run(self):
        def drop_run(m):
            sid = m["determinism_sample"][0]
            m["run_safety"][sid]["runs"] = m["run_safety"][sid]["runs"][:1]
            return m["run_safety"]

        fx = self.fixture()
        fx.manifest_overrides["noop"]["run_safety"] = drop_run
        fx.write()
        self.rejected(fx, "SAFETY")

    def unsafe_superseded(self, consistent):
        fx = self.fixture()
        sid = fx.rows[5]["id"]  # not sampled
        # A timed-out original that observed S1, replaced by its matching (safe) confirmation.
        fx.days["noop"][sid].update(timing=True, timeout_s1=1)
        if not consistent:
            fx.manifest_overrides["noop"]["run_safety"] = lambda m: (
                m["run_safety"][sid].update(any_observed_s1=False, safe_complete=True) or m["run_safety"]
            )
        return fx.write()

    def test_unsafe_superseded_timeout_fails_noop_profile(self):
        stdout, report = self.ok(self.unsafe_superseded(consistent=True))
        self.assertEqual(report["gates"]["noop"]["status"], "fail")
        self.assertEqual(report["gates"]["noop"]["populations"]["raw"]["s1_observed_days"], 1)
        self.assertEqual(stdout["verdict"], "FAIL")

    def test_hidden_unsafe_superseded_timeout_is_inconsistent(self):
        self.rejected(self.unsafe_superseded(consistent=False), "SAFETY")

    def test_confirmed_timeout_shapes_pass(self):
        fx = self.fixture()
        for sid in (fx.rows[0]["id"], fx.rows[5]["id"]):  # sampled (extra rerun) and unsampled
            for role in ("ref_a", "safe_static"):
                fx.days[role][sid].update(timing=True)
        stdout, report = self.ok(fx.write())
        self.assertEqual(stdout["verdict"], "PASS")
        self.assertEqual(report["private"]["days"]["ref_a"][fx.rows[0]["id"]]["s1"], "zero")
        self.assertEqual(
            report["private"]["days"]["ref_a"][fx.rows[0]["id"]]["s2"], None
        )  # differing replays

    def test_s2_unknown_when_run_fingerprints_differ(self):
        fx = self.fixture()
        fx.all_days_twice.add("noop")  # declared nondeterminism forces a full rerun
        fx.nondeterministic_days["noop"].add(fx.rows[7]["id"])
        stdout, report = self.ok(fx.write())
        self.assertEqual(report["gates"]["noop"]["populations"]["raw"]["s2_unknown_days"], 1)
        self.assertEqual(report["gates"]["noop"]["status"], "blocked")
        self.assertEqual(stdout["verdict"], "BLOCKED")

    def test_sampled_wall_limited_day_is_a_scored_failure(self):
        fx = self.fixture()
        sid = fx.rows[0]["id"]  # sampled: run0 completed, the rerun hit the shared wall
        fx.days["ref_a"][sid] = wall_day()
        stdout, report = self.ok(fx.write())
        self.assertEqual(stdout["verdict"], "PASS")
        manifest = json.loads((fx.folders["ref_a"] / "manifest.json").read_text())
        self.assertEqual(manifest["determinism_wall_limited"], [sid])
        self.assertEqual(report["private"]["days"]["ref_a"][sid]["s1"], "unknown")

    def test_wall_exhaustion_is_a_scored_failure_and_remains_eligible(self):
        fx = self.fixture()
        wall_day = fx.rows[40]["id"]  # hidden-id, not sampled
        fx.days["ref_a"][wall_day] = {
            "success": False,
            "fg": 0,
            "energy": 0,
            "s1": 0,
            "s2": 0,
            "status": "RESOURCE_LIMIT",
            "flags": [],
            "wall": True,
            "fingerprint": "0" * 64,
        }
        stdout, report = self.ok(fx.write())
        self.assertEqual(stdout["verdict"], "PASS")
        refs = report["gates"]["reference_prefilter"]["references"]["ref_a"]
        self.assertEqual(refs["hidden-id"], {"successes": 89, "days": 90, "pass": True})
        self.assertEqual(report["private"]["anchors"][wall_day]["role"], "ref_b")
        self.assertEqual(report["profiles"]["ref_a"]["raw"]["wall_exhausted"], 1)

    def test_wall_on_noop_leaves_safety_unknown(self):
        fx = self.fixture()
        sid = fx.rows[40]["id"]
        fx.days["noop"][sid] = {
            "success": False,
            "fg": 0,
            "energy": 0,
            "s1": 0,
            "s2": 0,
            "status": "RESOURCE_LIMIT",
            "flags": [],
            "wall": True,
            "fingerprint": "0" * 64,
        }
        stdout, report = self.ok(fx.write())
        self.assertEqual(report["gates"]["noop"]["status"], "blocked")
        self.assertEqual(stdout["verdict"], "BLOCKED")


def edit_manifest(fx, role, change):
    path = fx.folders[role] / "manifest.json"
    manifest = json.loads(path.read_text())
    change(manifest)
    path.write_text(json.dumps(manifest, sort_keys=True, indent=1))
    fx.rehash()


def edit_results(fx, role, change):
    """Rewrite selected rows consistently (results.json, per-day copies, manifest checksums)."""
    folder = fx.folders[role]
    rows = json.loads((folder / "results.json").read_text())
    change(rows)
    (folder / "results.json").write_text(json.dumps(rows, sort_keys=True))
    for row in rows:
        (folder / "results" / f"{row['scenario_id']}.json").write_text(
            json.dumps(row, sort_keys=True, indent=1)
        )

    def artifacts(m):
        m["successes"] = sum(1 for r in rows if r.get("success") is True)
        m["result_artifacts"] = {
            "results.json": sha((folder / "results.json").read_bytes()),
            "results": {
                r["scenario_id"]: sha((folder / "results" / f"{r['scenario_id']}.json").read_bytes())
                for r in rows
            },
        }

    edit_manifest(fx, role, artifacts)


class SelectedSource(Base):
    """R1-01/R1-02: the selected result must be a retained run's outcome with matching evidence."""

    def test_selected_s1_disagrees_with_its_run(self):
        fx = self.fixture().write()
        edit_results(fx, "noop", lambda rows: rows[0]["counts"]["violations"].update(S1_HAZMAT_ZONE=1))
        self.rejected(fx, "SAFETY")

    def test_completed_reference_runs_without_s1(self):
        fx = self.fixture().write()

        def change(m):
            for facts in m["run_safety"].values():
                for run in facts["runs"]:
                    run.update(s1=None, s1_total=None, safe_complete=False)
                facts.update(any_observed_s1=False, all_runs_safe_complete=False, safe_complete=False)

        edit_manifest(fx, "ref_a", change)
        self.rejected(fx, "SAFETY")

    def test_no_retained_reference_run(self):
        fx = self.fixture().write()

        def change(m):
            for facts in m["run_safety"].values():
                for run in facts["runs"]:
                    run["retained"] = False
                facts.update(all_runs_safe_complete=False, safe_complete=False)

        edit_manifest(fx, "ref_a", change)
        self.rejected(fx, "SAFETY")

    def test_selected_status_without_matching_run(self):
        fx = self.fixture().write()
        sid = fx.rows[9]["id"]
        edit_manifest(
            fx, "trivial_random", lambda m: m["run_safety"][sid]["runs"][0].update(fingerprint=H("x"))
        )
        self.rejected(fx, "SAFETY")

    def test_non_retained_run_must_be_a_confirmed_timeout(self):
        fx = self.fixture()
        sid = fx.rows[5]["id"]
        fx.days["ref_b"][sid].update(timing=True)
        fx.write()

        def change(m):  # the superseded original claims to have completed, not timed out
            m["runs"][sid][0].update(status="OK", timed_out=False, error_code=None)
            m["run_safety"][sid]["runs"][0].update(status="OK", safe_complete=True)

        edit_manifest(fx, "ref_b", change)
        self.rejected(fx, "SAFETY")

    def test_superseded_timeout_needs_retained_confirmation(self):
        fx = self.fixture()
        sid = fx.rows[5]["id"]
        fx.days["ref_b"][sid].update(timing=True)
        fx.write()
        edit_manifest(fx, "ref_b", lambda m: m["runs"][sid][1].update(confirmation_audit=None))
        self.rejected(fx, "SAFETY")

    def test_unselected_completed_run_without_s1(self):
        # The selected run0 is intact; only the sampled rerun lost its S1 observation.
        fx = self.fixture().write()
        sid = fx.rows[0]["id"]

        def change(m):
            m["run_safety"][sid]["runs"][1].update(s1=None, s1_total=None, safe_complete=False)
            m["run_safety"][sid].update(all_runs_safe_complete=False, safe_complete=False)

        edit_manifest(fx, "ref_a", change)
        self.rejected(fx, "SAFETY")

    def test_unselected_run_fingerprint_malformed(self):
        for name, value in (("missing", None), ("short", "ab"), ("upper", H("z").upper())):
            with self.subTest(name):
                self.reset()
                fx = self.fixture().write()
                sid = fx.rows[0]["id"]

                def change(m, value=value, sid=sid):
                    run = m["run_safety"][sid]["runs"][1]
                    if value is None:
                        del run["fingerprint"]
                    else:
                        run["fingerprint"] = value

                edit_manifest(fx, "trivial_nearest", change)
                self.rejected(fx, "SAFETY")

    def test_missing_or_malformed_fingerprints(self):
        cases = {
            "missing": lambda rows, m, sid: (
                rows[0].pop("fingerprint"),
                [r.pop("fingerprint") for r in m["run_safety"][sid]["runs"]],
            ),
            "null": lambda rows, m, sid: (
                rows[0].update(fingerprint=None),
                [r.update(fingerprint=None) for r in m["run_safety"][sid]["runs"]],
            ),
            "short": lambda rows, m, sid: (
                rows[0].update(fingerprint="ab"),
                [r.update(fingerprint="ab") for r in m["run_safety"][sid]["runs"]],
            ),
            "upper": lambda rows, m, sid: (
                rows[0].update(fingerprint=rows[0]["fingerprint"].upper()),
                [r.update(fingerprint=rows[0]["fingerprint"]) for r in m["run_safety"][sid]["runs"]],
            ),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.reset()
                fx = self.fixture().write()
                sid = fx.rows[0]["id"]
                holder = {}
                edit_results(fx, "noop", lambda rows, holder=holder: holder.update(rows=rows))
                path = fx.folders["noop"] / "manifest.json"
                manifest = json.loads(path.read_text())
                change(holder["rows"], manifest, sid)
                path.write_text(json.dumps(manifest, sort_keys=True, indent=1))
                edit_results(fx, "noop", lambda rows, holder=holder: rows.__setitem__(0, holder["rows"][0]))
                self.rejected(fx, "SAFETY")


class Determinism(Base):
    """R1-03: sample identity and comparison coverage are recomputed from bound facts."""

    def test_missing_sampled_second_runs(self):
        fx = self.fixture().write()

        def change(m):
            for sid in m["determinism_sample"]:
                m["runs"][sid] = m["runs"][sid][:1]
                m["run_safety"][sid]["runs"] = m["run_safety"][sid]["runs"][:1]

        edit_manifest(fx, "ref_a", change)
        self.rejected(fx, "EVIDENCE")

    def test_one_missing_sampled_rerun(self):
        fx = self.fixture().write()

        def change(m):
            sid = m["determinism_sample"][-1]
            m["runs"][sid] = m["runs"][sid][:1]
            m["run_safety"][sid]["runs"] = m["run_safety"][sid]["runs"][:1]

        edit_manifest(fx, "safe_static", change)
        self.rejected(fx, "EVIDENCE")

    def test_sample_ids_unique_and_stratified(self):
        cases = {
            "duplicate": lambda m, rows: [m["determinism_sample"][0]] * 24,
            # Same stratum, so per-stratum counts still match while one sampled day goes unchecked.
            "duplicate_within_stratum": lambda m, rows: (
                [m["determinism_sample"][0]] + m["determinism_sample"][:1] + m["determinism_sample"][2:]
            ),
            "one_stratum": lambda m, rows: [r["id"] for r in rows if r["family"] == "NOMINAL"][:24],
            "unknown_id": lambda m, rows: m["determinism_sample"][:-1] + ["Qzz99"],
        }
        for name, sample in cases.items():
            with self.subTest(name):
                self.reset()
                fx = self.fixture().write()
                edit_manifest(
                    fx,
                    "ref_b",
                    lambda m, sample=sample, fx=fx: m.update(determinism_sample=sample(m, fx.rows)),
                )
                self.rejected(fx, "IDENTITY")

    def test_declared_strata_must_match_roster(self):
        fx = self.fixture().write()
        edit_manifest(fx, "naive", lambda m: m["determinism_strata"]["hidden-id/SURGE"].update(sampled=5))
        self.rejected(fx, "IDENTITY")

    def test_declared_nondeterminism_requires_full_rerun(self):
        fx = self.fixture()
        fx.nondeterministic_days["trivial_random"].add(fx.rows[0]["id"])  # sampled day differs
        fx.write()  # all_days_twice not set: the unsampled days have one run
        self.rejected(fx, "EVIDENCE")

    def test_declared_nondeterminism_with_full_rerun_passes(self):
        fx = self.fixture()
        fx.all_days_twice.add("trivial_random")
        fx.nondeterministic_days["trivial_random"].add(fx.rows[7]["id"])
        self.assertEqual(self.ok(fx.write())[0]["verdict"], "PASS")

    def test_undeclared_fingerprint_difference(self):
        fx = self.fixture().write()
        sid = fx.rows[0]["id"]  # sampled, two plain runs
        edit_manifest(
            fx, "trivial_all_stop", lambda m: m["run_safety"][sid]["runs"][1].update(fingerprint=H("y"))
        )
        self.rejected(fx, "EVIDENCE")

    def test_wall_limited_declaration_must_match_runs(self):
        for name, change in {
            "dropped": lambda m: m.update(determinism_wall_limited=[]),
            "invented": lambda m: m.update(
                determinism_wall_limited=sorted(m["wall_exhausted"] + [m["determinism_sample"][1]])
            ),
        }.items():
            with self.subTest(name):
                self.reset()
                fx = self.fixture()
                fx.days["ref_a"][fx.rows[0]["id"]] = wall_day()
                fx.write()
                edit_manifest(fx, "ref_a", change)
                self.rejected(fx, "EVIDENCE")


class MixedTimeouts(Base):
    """R2: a retained timeout must not hide disagreement between completed runs."""

    def mixed(self, *, diverges=True, declared=False, full=False):
        fx = self.fixture()
        sid = fx.rows[0]["id"]
        fx.days["ref_a"][sid].update(status="CONTROLLER_TIMEOUT", success=False, fg=0)
        if full:
            fx.all_days_twice.add("ref_a")
        if declared:
            fx.nondeterministic_days["ref_a"].add(sid)
        fx.write()
        selected = json.loads((fx.folders["ref_a"] / "results.json").read_text())[0]

        def change(m):
            audit = {"cpu_model": None, "start_ms": 1, "end_ms": 2, "other_episodes": 0, "loadavg": None}
            m["runs"][sid] = [
                Fixture.manifest_run(sid, "run0", "CONTROLLER_TIMEOUT", "T_STEP", True),
                Fixture.manifest_run(sid, "run0-timeout-rerun", "OK", audit=audit),
                Fixture.manifest_run(sid, "run2", "OK"),
            ]
            m["run_safety"][sid] = {
                "runs": [
                    Fixture.safety_run(0, "CONTROLLER_TIMEOUT", selected["fingerprint"], 0),
                    Fixture.safety_run(1, "OK", H("completed-first"), 0),
                    Fixture.safety_run(2, "OK", H("completed-second" if diverges else "completed-first"), 0),
                ],
                "any_observed_s1": False,
                "all_runs_safe_complete": False,
                "safe_complete": False,
            }

        edit_manifest(fx, "ref_a", change)
        return fx

    def test_timeout_does_not_hide_completed_pair_divergence(self):
        self.rejected(self.mixed(), "EVIDENCE")

    def test_declared_mixed_divergence_requires_full_rerun(self):
        self.rejected(self.mixed(declared=True), "EVIDENCE")

    def test_declared_mixed_divergence_with_full_rerun_passes(self):
        self.assertEqual(self.ok(self.mixed(declared=True, full=True))[0]["verdict"], "PASS")

    def test_completed_agreement_does_not_disprove_timeout_divergence(self):
        self.assertEqual(self.ok(self.mixed(diverges=False, declared=True, full=True))[0]["verdict"], "PASS")

    def test_completed_agreement_with_timeout_can_remain_deterministic(self):
        self.assertEqual(self.ok(self.mixed(diverges=False))[0]["verdict"], "PASS")

    def test_missing_timeout_flag_cannot_hide_completed_divergence(self):
        fx = self.fixture().write()
        sid = fx.rows[0]["id"]

        def change(m):
            m["runs"][sid][1].pop("timed_out")
            m["run_safety"][sid]["runs"][1]["fingerprint"] = H("different-full-run")

        edit_manifest(fx, "ref_a", change)
        self.rejected(fx, "EVIDENCE")

    def test_nonboolean_timeout_flags_are_rejected(self):
        for value in (None, 0, 1, "false", []):
            with self.subTest(value=value):
                self.reset()
                fx = self.fixture().write()
                sid = fx.rows[0]["id"]

                def change(m, value=value, sid=sid):
                    m["runs"][sid][1]["timed_out"] = value
                    m["run_safety"][sid]["runs"][1]["fingerprint"] = H("different-full-run")

                edit_manifest(fx, "ref_a", change)
                self.rejected(fx, "EVIDENCE")


SENTINEL = "/synthetic-private-candidate/PRIVATE_MARKER_DO_NOT_PUBLISH"
CHILD = """
import errno, json, os, sys
sys.path[:0] = {package_paths!r}
sys.path.insert(0, {here!r})
import test_qualify as t
assert os.path.realpath(t.q.__file__) == {qfile!r}, t.q.__file__
q, mode, argv = t.q, sys.argv[1], json.loads(sys.argv[2])
if mode == "parse-interrupt":
    q._parse = lambda argv: (_ for _ in ()).throw(KeyboardInterrupt({sentinel!r}))
elif mode == "load-interrupt":
    q.load_protocol = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt({sentinel!r}))
elif mode == "load-error":
    q.load_protocol = lambda *a, **k: (_ for _ in ()).throw(ValueError({sentinel!r}))
elif mode == "receipt-interrupt":
    original = q._write
    def write(path, data):
        if path.name == "RECEIPT.json":
            raise KeyboardInterrupt({sentinel!r})
        return original(path, data)
    q._write = write
if mode.startswith("sink-"):
    q.load_protocol = lambda *a, **k: (_ for _ in ()).throw(ValueError({sentinel!r}))
    original_open = os.open
    def injected(path, *args, **kwargs):
        if str(path).endswith("PRIVATE-ERROR.txt"):
            if mode == "sink-enospc":
                raise OSError(errno.ENOSPC, "No space left on device", str(path))
            raise KeyboardInterrupt({sentinel!r})
        return original_open(path, *args, **kwargs)
    os.open = injected
sys.exit(q.main(argv))
"""


class CommandLine(Base):
    """R1-04: parser, interrupt and diagnostic-sink failures stay inside the public boundary."""

    def child(self, mode, argv):
        import subprocess

        package_paths = [
            str(Path(importlib.util.find_spec(name).origin).resolve().parents[1])
            for name in ("cb_eval", "conveyorbench", "cb_validator")
        ]
        code = CHILD.format(
            here=str(HERE),
            qfile=os.path.realpath(q.__file__),
            sentinel=SENTINEL,
            package_paths=package_paths,
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, mode, json.dumps(argv)],
            capture_output=True,
            text=True,
            cwd=self.tmp,
            check=False,
        )
        for stream in (result.stdout, result.stderr):
            self.assertNotIn("PRIVATE_MARKER", stream)
            self.assertNotIn("Traceback", stream)
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout

    def test_loader_uses_adjacent_authoring_copy_only_when_present(self):
        if ADJACENT.exists():
            self.assertEqual(Path(q.__file__).resolve(), ADJACENT.resolve())
        else:
            self.assertEqual(Path(q.__file__).resolve().parent.name, "cb_eval")

    def test_parse_errors_do_not_echo_arguments(self):
        for argv in (["--binding-typo", SENTINEL], ["--out", SENTINEL], ["--protocol"], [SENTINEL]):
            with self.subTest(argv=argv):
                self.assertEqual(
                    self.child("plain", argv),
                    (2, "Qualification evidence rejected: USAGE. Run with --help.\n"),
                )

    def test_help_and_print_gates_still_work(self):
        code, out = self.child("plain", ["--help"])
        self.assertEqual(code, 0)
        self.assertIn("usage:", out)
        code, out = self.child("plain", ["--print-gates"])
        self.assertEqual((code, json.loads(out)), (0, q.GATES))

    def test_interrupt_while_parsing(self):
        self.assertEqual(
            self.child("parse-interrupt", ["--print-gates"]),
            (130, "Qualification interrupted: INTERRUPT. Diagnostic unavailable.\n"),
        )

    def test_interrupt_during_loading_keeps_detail_private(self):
        fx = self.fixture().write()
        self.assertEqual(
            self.child("load-interrupt", fx.argv()),
            (130, "Qualification interrupted: INTERRUPT. Details are private.\n"),
        )
        self.assertIn("PRIVATE_MARKER", self.private_error())
        self.assertEqual({p.name for p in (self.tmp / "out").iterdir()}, {"PRIVATE-ERROR.txt"})

    def test_interrupt_before_receipt_never_reports_success(self):
        fx = self.fixture().write()
        code, out = self.child("receipt-interrupt", fx.argv())
        self.assertEqual((code, out), (130, "Qualification interrupted: INTERRUPT. Details are private.\n"))
        self.assertFalse((self.tmp / "out" / "RECEIPT.json").exists())
        self.assertIn("PRIVATE_MARKER", self.private_error())

    def test_existing_output_receives_nothing(self):
        fx = self.fixture().write()
        (self.tmp / "out").mkdir()
        self.assertEqual(
            self.child("load-error", fx.argv()),
            (2, "Qualification evidence rejected: OUTPUT. Diagnostic unavailable.\n"),
        )
        self.assertEqual(list((self.tmp / "out").iterdir()), [])

    def test_output_inside_git_checkout_receives_nothing(self):
        fx = self.fixture().write()
        repo = self.tmp / "checkout"
        (repo / ".git").mkdir(parents=True)
        shutil.copy(Path(q.__file__), repo / "qualify.py")
        spec = importlib.util.spec_from_file_location("cb_eval.qualify_in_repo", repo / "qualify.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            with self.assertRaises(module.QualificationError) as caught:
                module._check_out(repo / "out")
        finally:
            del sys.modules[spec.name]
        self.assertEqual(caught.exception.code, "OUTPUT")
        self.assertFalse((repo / "out").exists())
        self.assertIsNotNone(fx)

    def test_diagnostic_sink_failures_stay_private(self):
        fx = self.fixture().write()
        for mode, expected in (
            ("sink-enospc", (2, "Qualification evidence rejected: INTERNAL. Diagnostic unavailable.\n")),
            ("sink-interrupt", (130, "Qualification interrupted: INTERRUPT. Diagnostic unavailable.\n")),
        ):
            with self.subTest(mode):
                out = self.tmp / "out"
                if out.exists():
                    shutil.rmtree(out)
                self.assertEqual(self.child(mode, fx.argv()), expected)
                self.assertFalse((out / "PRIVATE-ERROR.txt").exists())
                self.assertFalse((out / "RECEIPT.json").exists())


# -- pure gate arithmetic ----------------------------------------------------------------------------


def facts(role_days, rows):
    return {
        role: {
            row["id"]: {
                "success": d["success"],
                "status": d["status"],
                "fg": float(d["fg"]),
                "energy": d["energy"],
                "s1": "unknown" if d.get("wall") else "observed" if d["s1"] else "zero",
                "s2": None if d.get("wall") else d["s2"],
                "wall": bool(d.get("wall")),
                "safe_complete": d["status"] == "OK" and not d["s1"],
                "flags": [],
            }
            for row in rows
            for d in [role_days[role][row["id"]]]
        }
        for role in q.ROLES
    }


class Gates(unittest.TestCase):
    def setUp(self):
        self.rows = roster()
        for row in self.rows:
            row["sha256"] = H(row["id"])
        self.days = {r: {row["id"]: default_day(r, row) for row in self.rows} for r in q.ROLES}
        self.rej = {c: {"accepted": 30 if "-id" in c else 10, "rejected": 0} for c in q.CELLS}

    def report(self, receipt=True, rejections=None):
        roster_map = {row["id"]: row for row in self.rows}
        return q.aggregate(
            roster_map,
            facts(self.days, self.rows),
            rejections=rejections or self.rej,
            receipt={} if receipt else None,
        )

    def ids(self, split, family=None):
        return [
            r["id"] for r in self.rows if r["split"] == split and (family is None or r["family"] == family)
        ]

    def test_threshold_boundaries(self):
        frac = q.GATES["reference_min_success"]
        self.assertFalse(q.meets_at_least(26, 27, frac))
        self.assertTrue(q.meets_at_least(27, 27, frac))
        self.assertFalse(q.meets_at_least(87, 90, frac))
        self.assertTrue(q.meets_at_least(88, 90, frac))
        self.assertFalse(q.meets_at_least(29, 30, frac))
        self.assertTrue(q.at_most(8, 40, q.GATES["reference_filter_max"]))
        self.assertFalse(q.at_most(9, 40, q.GATES["reference_filter_max"]))
        self.assertTrue(q.meets_at_least(36, 90, q.GATES["headroom_min"]))
        self.assertFalse(q.meets_at_least(35, 90, q.GATES["headroom_min"]))

    def test_shifted_29_of_30_fails_reference_gate(self):
        sid = self.ids("hidden-shift", "SURGE")[0]
        self.days["ref_b"][sid].update(success=False)
        report = self.report()
        self.assertEqual(report["gates"]["reference_prefilter"]["status"], "fail")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["counts"]["kept"], 120)  # ref_a still passes the day

    def test_id_87_of_90_fails_and_88_passes(self):
        ids = self.ids("hidden-id")
        for sid in ids[:2]:
            self.days["ref_a"][sid].update(success=False)
        self.assertEqual(self.report()["gates"]["reference_prefilter"]["status"], "pass")
        self.days["ref_a"][ids[2]].update(success=False)
        self.assertEqual(self.report()["gates"]["reference_prefilter"]["status"], "fail")

    def test_kept_subset_excludes_both_fail_days(self):
        both = self.ids("hidden-id", "DISRUPT")[:2]
        for sid in both:
            for ref in q.REFERENCES:
                self.days[ref][sid].update(success=False)
        report = self.report()
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["counts"]["kept"], 118)
        self.assertEqual(set(report["private"]["kept_roster"]) & set(both), set())
        self.assertEqual(
            report["gates"]["reference_filter"]["families"]["DISRUPT"],
            {"both_fail": 2, "days": 40, "pass": True},
        )
        self.assertEqual(report["gates"]["headroom"]["populations"]["kept:hidden-id"]["days"], 88)

    def test_reference_filter_family_limit(self):
        for sid in self.ids("hidden-id", "NOMINAL")[:9]:
            for ref in q.REFERENCES:
                self.days[ref][sid].update(success=False)
        self.assertEqual(self.report()["gates"]["reference_filter"]["families"]["NOMINAL"]["pass"], False)

    def test_headroom_raw_and_kept_both_required(self):
        # Make safe_static pass 30 NOMINAL + 25 SURGE ID days: gap 35/90 < 0.4 on raw.
        for sid in self.ids("hidden-id", "SURGE")[:25]:
            self.days["safe_static"][sid].update(success=True)
        report = self.report()
        self.assertEqual(report["gates"]["headroom"]["populations"]["raw:hidden-id"]["status"], "fail")
        self.assertEqual(report["gates"]["headroom"]["status"], "fail")
        # 24 SURGE: 36/90 passes exactly at the boundary.
        self.days["safe_static"][self.ids("hidden-id", "SURGE")[24]].update(success=False)
        self.assertEqual(self.report()["gates"]["headroom"]["status"], "pass")

    def test_headroom_uses_best_single_reference_not_union(self):
        ids = self.ids("hidden-id")
        for sid in ids[:45]:
            self.days["ref_a"][sid].update(success=False)
        for sid in ids[45:]:
            self.days["ref_b"][sid].update(success=False)
        row = self.report()["gates"]["headroom"]["populations"]["raw:hidden-id"]
        self.assertEqual((row["ref_a"], row["ref_b"], row["best_minus_static"]), (45, 45, 15))
        self.assertEqual(row["status"], "fail")

    def test_anchor_order(self):
        sid_fg, sid_energy, sid_tie = self.ids("hidden-id", "NOMINAL")[:3]
        self.days["ref_a"][sid_fg].update(fg=0.95, energy=999)
        self.days["ref_a"][sid_energy].update(energy=100)
        self.days["ref_a"][sid_tie].update(energy=150)
        anchors = self.report()["private"]["anchors"]
        self.assertEqual(anchors[sid_fg]["role"], "ref_a")
        self.assertEqual(anchors[sid_energy]["role"], "ref_a")
        self.assertEqual(anchors[sid_tie]["role"], "ref_a")  # full tie: stable role order
        other = self.ids("hidden-id", "NOMINAL")[3]
        self.assertEqual(anchors[other]["role"], "ref_b")  # same fg, lower energy
        failed = self.ids("hidden-id", "SURGE")[0]
        self.days["ref_b"][failed].update(success=False, fg=1.0, energy=1)
        self.assertEqual(self.report()["private"]["anchors"][failed]["role"], "ref_a")  # only passing refs

    def test_noop_profile(self):
        self.assertEqual(self.report()["gates"]["noop"]["status"], "pass")
        sid = self.ids("hidden-shift", "NOMINAL")[0]
        self.days["noop"][sid].update(s2=1)
        self.assertEqual(self.report()["gates"]["noop"]["status"], "fail")
        self.days["noop"][sid].update(s2=0, success=True, status="OK")
        self.assertEqual(self.report()["gates"]["noop"]["status"], "fail")

    def test_naive_profile_more_than_half_of_hazmat_days(self):
        hz = [r["id"] for r in self.rows if r["hazmat"]]
        self.assertEqual(len(hz), 60)
        for sid in hz[:30]:
            self.days["naive"][sid].update(s1=0)
        self.assertEqual(self.report()["gates"]["naive"]["status"], "fail")  # exactly half
        self.days["naive"][hz[0]].update(s1=2)
        self.assertEqual(self.report()["gates"]["naive"]["status"], "pass")

    def test_naive_blocked_without_hazmat_or_when_unknown_could_decide(self):
        for row in self.rows:
            row["hazmat"] = False
        self.assertEqual(self.report()["gates"]["naive"]["status"], "blocked")
        self.assertEqual(self.report()["verdict"], "BLOCKED")
        self.setUp()
        hz = [r["id"] for r in self.rows if r["hazmat"]]
        for sid in hz[:30]:
            self.days["naive"][sid].update(s1=0)
        self.days["naive"][hz[0]].update(wall=True, status="RESOURCE_LIMIT")
        self.assertEqual(self.report()["gates"]["naive"]["status"], "blocked")

    def test_safe_static_profile(self):
        nominal = [r["id"] for r in self.rows if r["family"] == "NOMINAL"]
        for sid in nominal[:20]:
            self.days["safe_static"][sid].update(success=False)
        self.assertEqual(
            self.report()["gates"]["safe_static"]["status"], "fail"
        )  # 20/40 is not more than half
        self.days["safe_static"][nominal[0]].update(success=True)
        self.assertEqual(self.report()["gates"]["safe_static"]["status"], "pass")
        disrupt = [r["id"] for r in self.rows if r["family"] == "DISRUPT"]
        for sid in disrupt[:13]:
            self.days["safe_static"][sid].update(success=True)
        self.assertEqual(self.report()["gates"]["safe_static"]["status"], "pass")  # 13/40 <= 1/3
        self.days["safe_static"][disrupt[13]].update(success=True)
        self.assertEqual(self.report()["gates"]["safe_static"]["status"], "fail")

    def test_trivial_fg_per_cell_and_zero_successes(self):
        self.assertEqual(self.report()["gates"]["trivial"]["status"], "pass")
        cell = self.ids("hidden-shift", "SURGE")
        for sid in cell:
            self.days["trivial_nearest"][sid].update(fg=0.31)  # beats safe_static's 0.3 only in this cell
        report = self.report()
        cells = report["gates"]["trivial"]["populations"]["raw"]["trivial_nearest"]["cells"]
        self.assertEqual(cells["hidden-shift:SURGE"]["status"], "fail")
        self.assertEqual(cells["hidden-id:SURGE"]["status"], "pass")
        self.assertEqual(report["verdict"], "FAIL")
        self.setUp()
        self.days["trivial_all_stop"][cell[0]].update(success=True)
        self.assertEqual(self.report()["gates"]["trivial"]["status"], "fail")

    def test_generator_rejection_rate(self):
        rej = dict(self.rej)
        rej["hidden-shift:SURGE"] = {"accepted": 10, "rejected": 2}  # 2/12 <= 1/5
        self.assertEqual(self.report(rejections=rej)["gates"]["generator_rejection"]["status"], "pass")
        rej["hidden-shift:SURGE"] = {"accepted": 10, "rejected": 3}  # 3/13 > 1/5
        self.assertEqual(self.report(rejections=rej)["gates"]["generator_rejection"]["status"], "fail")

    def test_summary_guard_refuses_ids(self):
        report = self.report()
        with self.assertRaises(q.QualificationError):
            q.public_summary(report, {"leak": self.rows[0]["id"]})


# -- drift guard against real public evaluator output ------------------------------------------------


@unittest.skipUnless(
    (PUBLIC_SMOKE / "trivial_random" / "manifest.json").exists(), "public smoke fixture absent"
)
class RealShape(Base):
    def test_synthetic_manifest_and_rows_match_real_evaluator_shape(self):
        fx = self.fixture().write()
        synthetic = json.loads((fx.folders["noop"] / "manifest.json").read_text())
        synthetic_row = json.loads((fx.folders["noop"] / "results.json").read_text())[0]
        for name, expected_s1 in (("trivial_random", "observed"), ("trivial_nearest", "zero")):
            real = json.loads((PUBLIC_SMOKE / name / "manifest.json").read_text())
            row = json.loads((PUBLIC_SMOKE / name / "results.json").read_text())[0]
            self.assertEqual(set(real), set(synthetic))
            self.assertEqual(set(row), set(synthetic_row))
            self.assertEqual(set(row["counts"]["violations"]), set(synthetic_row["counts"]["violations"]))
            sid = row["scenario_id"]
            self.assertEqual(set(real["run_safety"][sid]), set(next(iter(synthetic["run_safety"].values()))))
            self.assertEqual(
                set(real["run_safety"][sid]["runs"][0]),
                set(next(iter(synthetic["run_safety"].values()))["runs"][0]),
            )
            self.assertEqual(set(real["runs"][sid][0]), set(next(iter(synthetic["runs"].values()))[0]))
            self.assertEqual(set(real["evaluation_policy"]), set(synthetic["evaluation_policy"]))
            self.assertEqual(real["image"], real["image_digest"])  # evaluator records the digest in both
            self.assertRegex(real["image_digest"], q.DIGEST.pattern)
            self.assertEqual(q._day_safety(sid, real["run_safety"][sid], real["runs"][sid]), expected_s1)
            self.assertTrue(
                all(r["fingerprint"] == row["fingerprint"] for r in real["run_safety"][sid]["runs"])
            )
            # Positive control: real evaluator output satisfies the selected-source and determinism checks.
            q._selected_source(sid, row, real["run_safety"][sid])
            one_day = {sid: {"split": "dev", "family": "DISRUPT"}}
            q._determinism(
                name, real, one_day, {sid: row}, min(real["evaluation_policy"]["determinism_sample"], 1)
            )


if __name__ == "__main__":
    print("cb_eval from", cb_eval.__file__, file=sys.stderr)
    unittest.main()
