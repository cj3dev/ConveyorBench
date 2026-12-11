"""Pure tests for verdict.assess. Synthetic evidence in the producer's actual shapes, plus a public shape control."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "diagnostics/verdict.py"
spec = importlib.util.spec_from_file_location("validation_verdict", MODULE_PATH)
verdict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verdict)
assert Path(verdict.__file__).resolve() == MODULE_PATH


def H(n):
    return f"{n:064x}"


FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")
HEAD = "c" * 40
CONTROL = Path(os.environ["CB_Q2_PUBLIC_CONTROL"]) if os.environ.get("CB_Q2_PUBLIC_CONTROL") else None


def plan():
    return {
        "generation": {
            "key_id": "k1",
            "diagnostic_key_sha256": H(1),
            "cohorts": [
                {"split": "dev", "first_index": 2000, "per_family": 30},
                {"split": "hidden-shift", "first_index": 3000, "per_family": 10},
            ],
        },
        "frozen_source": {
            "head": HEAD,
            "generator": "g/0.4",
            "source_tree_packages_conveyorbench_src": "d" * 40,
        },
    }


def days_of(p):
    return verdict.roster(p)


def commitments():
    c = {k: H(10 + i) for i, k in enumerate(sorted(verdict.COMMIT_KEYS - {"archive_sha256", "head"}))}
    return c | {"head": HEAD, "archive_sha256": {"ref_a": H(50), "ref_b": H(51)}}


def expected():
    return {
        "commitments": commitments(),
        "roles": {
            "ref_a": {"manifest_sha256": H(60), "results_sha256": H(61)},
            "ref_b": {"manifest_sha256": H(62), "results_sha256": H(63)},
        },
    }


def journal(p, e, rejected=None):
    """122 rows; `rejected` maps 'split:family' to rejected attempts placed on that cell's first day."""
    rejected, c = rejected or {}, e["commitments"]
    rows = [
        {
            "kind": "start",
            "plan_sha256": c["plan_sha256"],
            "script_sha256": c["generation_script_sha256"],
            "head": HEAD,
            "generator": "g/0.4",
            "source_tree": "d" * 40,
            "python": "3.12.13",
            "key_id": "k1",
            "key_sha256": H(1),
            "controller_secret_sha256": c["controller_secret_sha256"],
            "declared_days": 120,
            "public_replays_supplied": 13,
        }
    ]
    cells, seen = {}, set()
    for seq, (split, family, index, sid) in enumerate(days_of(p)):
        key = f"{split}:{family}"
        n = rejected.get(key, 0) if key not in seen else 0
        seen.add(key)
        att = [{"a": i, "c": ["necessary_bound"], "o": "rejected", "t": "ValueError"} for i in range(n)] + [
            {"a": n, "c": [], "o": "accepted"}
        ]
        cell = cells.setdefault(key, {"accepted": 0, "rejected": 0})
        cell["accepted"] += 1
        cell["rejected"] += n
        rows.append(
            {
                "kind": "day",
                "seq": seq,
                "split": split,
                "family": family,
                "index": index,
                "id": sid,
                "status": "accepted",
                "attempts": att,
                "generation_attempt": n,
                "rejected": n,
                "canonical_sha256": H(1000 + seq),
                "file_sha256": H(2000 + seq),
                "bytes": 100,
                "file": f"{split}/{sid}.json",
            }
        )
    total = sum(v["rejected"] for v in cells.values())
    rows.append(
        {
            "kind": "terminal",
            "status": "COMPLETE",
            "accepted": 120,
            "cells": cells,
            "observed_only": False,
            "rejected_total": total,
            "attempted_total": 120 + total,
            "manifest_sha256": H(70),
            "rejections_tsv_sha256": H(71),
            "scenario_set_sha256": c["scenario_set_sha256"],
            "overlap_checked_replays": 23,
        }
    )
    return rows


def projection(ok=True, status="OK", objectives=()):
    return {"success": ok, "status": status, "failed_objectives": list(objectives), "flags": []}


def output(p, e, fails=None):
    """`fails` maps (role, split) -> count of scored failures taken from the first days of that split (any family order)."""
    fails, left = fails or {}, {}
    ids = sorted(days_of(p), key=lambda d: d[3])
    days = []
    for split, family, index, sid in ids:
        d = {"scenario_id": sid}
        for role in verdict.ROLES:
            left.setdefault((role, split), fails.get((role, split), 0))
            bad = left[(role, split)] > 0 and family == "SURGE"
            left[(role, split)] -= bad
            d[role] = projection(False, "OK", ["refused"]) if bad else projection()
        days.append(d)
    cells = {f"{s}:{f}": dict.fromkeys(verdict.CELL_KEYS, 0) for s, f, _, _ in days_of(p)}
    where = {sid: (s, f) for s, f, _, sid in days_of(p)}
    for d in days:
        c = cells[":".join(where[d["scenario_id"]])]
        a, b = d["ref_a"]["success"], d["ref_b"]["success"]
        c["days"] += 1
        c["ref_a_successes"] += a
        c["ref_b_successes"] += b
        c["both_fail"] += not (a or b)
        c["a_only"] += a and not b
        c["b_only"] += b and not a

    def role(i, name):
        return {
            "exit_code": 0,
            "state": "COMPLETE",
            "stderr_sha256": H(i),
            "summary_sha256": H(i + 1),
            **e["roles"][name],
        }

    return {
        "format": verdict.OUTPUT_FORMAT,
        "status": "COMPLETE",
        "code": "COMPLETE",
        "stopped_at": None,
        "commitments": copy.deepcopy(e["commitments"]),
        "roles": {"ref_a": role(1, "ref_a"), "ref_b": role(3, "ref_b")},
        "denominator": {"total": 120, "dev": 90, "hidden-shift": 30},
        "cells": cells,
        "days": days,
    }


def run(mutate=None, fails=None, rejected=None):
    p, e = plan(), expected()
    j, o = journal(p, e, rejected), output(p, e, fails)
    if mutate:
        mutate(p, e, j, o)
    return verdict.assess(p, j, o, e)


class Verdict(unittest.TestCase):
    def incomplete(self, mutate, code=None, **kw):
        result = run(mutate, **kw)
        self.assertEqual(result["verdict"], "INCOMPLETE", result)
        self.assertEqual((result["counts"], len(result["reasons"])), ({}, 1))
        if code:
            self.assertEqual(result["reasons"], [code])

    def test_pass_and_result_shape(self):
        result = run()
        self.assertEqual((result["verdict"], result["reasons"]), ("PASS", []))
        self.assertEqual(
            result["counts"]["references"]["ref_a"],
            {
                "dev_successes": 90,
                "dev_days": 90,
                "shift_successes": 30,
                "shift_days": 30,
                "scored_failures": 0,
            },
        )
        self.assertEqual(result["counts"]["attempted_total"], 120)
        self.assertNotIn("S-dev", json.dumps(result))  # no scenario ids or paths leave

    def test_boundary_88_of_90_passes_and_87_fails(self):
        self.assertEqual(run(fails={("ref_a", "dev"): 2, ("ref_b", "dev"): 2})["verdict"], "PASS")
        result = run(fails={("ref_a", "dev"): 3})
        self.assertEqual((result["verdict"], result["reasons"]), ("FAIL", ["ref_a_dev_below_88"]))
        self.assertEqual(result["counts"]["references"]["ref_a"]["scored_failures"], 3)

    def test_shift_29_of_30_fails_and_each_reference_is_separate(self):
        result = run(fails={("ref_b", "hidden-shift"): 1})
        self.assertEqual((result["verdict"], result["reasons"]), ("FAIL", ["ref_b_shift_below_30"]))
        # Disjoint failures: the union passes every day, but each reference has only 86/90.
        p, e = plan(), expected()
        o = output(p, e, fails={("ref_a", "dev"): 4})
        ds = [d for d in o["days"] if d["scenario_id"].startswith("S-dev-surge-")]
        for d in ds[4:8]:
            d["ref_b"] = projection(False, "OK", ["refused"])
        c = o["cells"]["dev:SURGE"]
        c.update(ref_b_successes=26, a_only=4)
        self.assertEqual(sum(d["ref_a"]["success"] or d["ref_b"]["success"] for d in ds), 30)
        both = verdict.assess(p, journal(p, e), o, e)
        self.assertEqual(both["reasons"], ["ref_a_dev_below_88", "ref_b_dev_below_88"])

    def test_generation_cell_threshold(self):
        self.assertEqual(run(rejected={"dev:NOMINAL": 7})["verdict"], "PASS")  # 5*7 = 35 <= 30+7
        self.assertEqual(
            run(rejected={"dev:NOMINAL": 8})["reasons"], ["generation_rejection_rate"]
        )  # 40 > 38
        self.assertEqual(run(rejected={"hidden-shift:SURGE": 2})["verdict"], "PASS")  # 10 <= 12
        self.assertEqual(
            run(rejected={"hidden-shift:SURGE": 3})["reasons"], ["generation_rejection_rate"]
        )  # 15 > 13

    def test_scored_wall_failure_stays_in_denominator(self):
        def wall(_p, _e, _j, o):
            d = next(x for x in o["days"] if "dev-nominal" in x["scenario_id"])
            d["ref_a"] = projection(False, "CONTROLLER_TIMEOUT", ["status"])
            cell = o["cells"]["dev:NOMINAL"]
            cell["ref_a_successes"] -= 1
            cell["b_only"] += 1

        result = run(wall)
        self.assertEqual(result["verdict"], "PASS")  # 89/90 is still a pass, but the failure is counted
        self.assertEqual(result["counts"]["references"]["ref_a"]["scored_failures"], 1)
        self.assertEqual(result["counts"]["references"]["ref_a"]["dev_days"], 90)

    def test_infra_error_status_is_incomplete_not_a_failure(self):
        def infra(_p, _e, _j, o):
            o["days"][0]["ref_a"] = projection(False, "EVAL_INFRA_ERROR", ["status"])

        self.incomplete(infra, "projection")

    def test_complete_is_not_pass_when_a_gate_fails(self):
        result = run(fails={("ref_a", "dev"): 3})
        self.assertEqual(result["verdict"], "FAIL")  # producer status is COMPLETE yet the verdict is FAIL

    def test_producer_not_complete(self):
        for edit in (
            lambda o: o.update(status="INCOMPLETE"),
            lambda o: o.update(code="EXIT"),
            lambda o: o.update(stopped_at="ref_b"),
            lambda o: o["roles"]["ref_b"].update(state="INCOMPLETE"),
            lambda o: o["roles"]["ref_a"].update(exit_code=3),
            lambda o: o["roles"]["ref_a"].update(exit_code=False),
            lambda o: o.update(format="other"),
        ):
            self.incomplete(lambda _p, _e, _j, o, edit=edit: edit(o), "producer")

    def test_swapped_or_wrong_commitments(self):
        def swap_archives(_p, _e, _j, o):
            a = o["commitments"]["archive_sha256"]
            a["ref_a"], a["ref_b"] = a["ref_b"], a["ref_a"]

        def swap_roles(_p, _e, _j, o):
            o["roles"]["ref_a"]["manifest_sha256"], o["roles"]["ref_b"]["manifest_sha256"] = (
                o["roles"]["ref_b"]["manifest_sha256"],
                o["roles"]["ref_a"]["manifest_sha256"],
            )

        self.incomplete(swap_archives, "binding")
        self.incomplete(swap_roles, "binding")
        self.incomplete(lambda _p, _e, _j, o: o["commitments"].update(plan_sha256=H(999)), "binding")
        self.incomplete(
            lambda _p, e, _j, _o: e["commitments"].update(scenario_set_sha256=H(998)), "binding"
        )  # journal and output disagree with root
        self.incomplete(lambda _p, e, _j, _o: e["roles"].update(ref_a=e["roles"]["ref_b"]), "binding")
        self.incomplete(
            lambda _p, e, _j, _o: e["commitments"]["archive_sha256"].update(ref_b=H(50)), "expected"
        )  # two references must differ

    def test_inconsistent_journal_and_terminal(self):
        def attempts_vs_rejected(_p, _e, j, _o):
            j[1]["rejected"] = 1

        def terminal_cells(_p, _e, j, _o):
            j[-1]["cells"]["dev:SURGE"]["rejected"] = 1

        def terminal_total(_p, _e, j, _o):
            j[-1]["attempted_total"] = 121

        def observed_only(_p, _e, j, _o):
            j[-1]["observed_only"] = True

        for edit in (
            attempts_vs_rejected,
            terminal_cells,
            terminal_total,
            observed_only,
            lambda _p, _e, j, _o: j[-1].update(status="INVALID_INCOMPLETE"),
        ):
            self.incomplete(edit, "journal")

    def test_duplicate_missing_and_reordered_rows(self):
        self.incomplete(
            lambda _p, _e, j, _o: j.__setitem__(2, copy.deepcopy(j[1])), "journal"
        )  # duplicate day
        self.incomplete(lambda _p, _e, j, _o: j.pop(5), "journal")  # missing day
        self.incomplete(lambda _p, _e, j, _o: j.insert(1, j[2]), "journal")  # 123 rows
        self.incomplete(
            lambda _p, _e, j, _o: j.__setitem__(slice(1, 3), [j[2], j[1]]), "journal"
        )  # declared order violated
        self.incomplete(
            lambda _p, _e, j, _o: j[4].update(canonical_sha256=j[3]["canonical_sha256"]), "journal"
        )  # duplicate scenario hash
        self.incomplete(lambda _p, _e, _j, o: o["days"].append(o["days"][0]), "projection")
        self.incomplete(lambda _p, _e, _j, o: o["days"].pop(), "projection")
        self.incomplete(
            lambda _p, _e, _j, o: o["days"][3].update(scenario_id="S-dev-nominal-9999"), "projection"
        )

    def test_ignored_construction_error_and_bad_attempts(self):
        self.incomplete(
            lambda _p, _e, j, _o: j[1]["attempts"].insert(
                0, {"a": 0, "c": [], "o": "error", "t": "KeyError"}
            ),
            "construction",
        )
        self.incomplete(
            lambda _p, _e, j, _o: j[1]["attempts"][0].update(o="rejected"), "construction"
        )  # last attempt must be the accept
        self.incomplete(lambda _p, _e, j, _o: j[1]["attempts"][0].update(a=True), "construction")

    def test_boolean_and_float_counts(self):
        self.incomplete(lambda _p, _e, j, _o: j[-1].update(accepted=True if False else 120.0), "journal")
        self.incomplete(lambda _p, _e, j, _o: j[1].update(bytes=100.0), "journal")
        self.incomplete(lambda _p, _e, j, _o: j[-1]["cells"]["dev:SURGE"].update(accepted=30.0), "journal")
        self.incomplete(lambda _p, _e, j, _o: j[0].update(declared_days=120.0), "journal")
        self.incomplete(lambda _p, _e, _j, o: o["cells"]["dev:SURGE"].update(days=30.0), "producer")
        self.incomplete(lambda _p, _e, _j, o: o["cells"]["dev:SURGE"].update(days=True), "summary")
        self.incomplete(lambda _p, _e, _j, o: o["denominator"].update(total=120.0), "producer")
        self.incomplete(lambda _p, _e, _j, o: o["roles"]["ref_a"].update(exit_code=0.0), "producer")
        self.incomplete(lambda _p, _e, _j, o: o["cells"]["dev:SURGE"].update(days=float("nan")), "producer")

    def test_malformed_success(self):
        for bad in (1, 0, "true", None):
            self.incomplete(
                lambda _p, _e, _j, o, bad=bad: o["days"][0]["ref_a"].update(success=bad), "projection"
            )
        self.incomplete(lambda _p, _e, _j, o: o["days"][0]["ref_a"].update(status="BOGUS"), "projection")
        self.incomplete(
            lambda _p, _e, _j, o: o["days"][0]["ref_a"].update(success=False), "projection"
        )  # failure with nothing failed
        self.incomplete(
            lambda _p, _e, _j, o: o["days"][0]["ref_a"].update(failed_objectives=["refused"]), "projection"
        )  # success with a failure
        self.incomplete(
            lambda _p, _e, _j, o: o["days"][0]["ref_b"].update(flags=["evaluator_disagreement"]), "projection"
        )
        self.incomplete(lambda _p, _e, _j, o: o["days"][0]["ref_b"].pop("flags"), "projection")

    def test_summary_must_reconcile_with_day_projection(self):
        self.incomplete(lambda _p, _e, _j, o: o["cells"]["dev:SURGE"].update(ref_a_successes=29), "summary")
        self.incomplete(lambda _p, _e, _j, o: o["cells"]["dev:SURGE"].update(both_fail=1), "summary")
        self.incomplete(lambda _p, _e, _j, o: o["denominator"].update(dev=89), "summary")
        self.incomplete(lambda _p, _e, _j, o: o["cells"].pop("dev:SURGE"), "summary")

    def test_plan_and_expected_shapes(self):
        self.incomplete(lambda p, _e, _j, _o: p["generation"]["cohorts"][0].update(per_family=29), "plan")
        self.incomplete(lambda p, _e, _j, _o: p["generation"]["cohorts"].pop(), "plan")
        self.incomplete(lambda p, _e, j, o: p["frozen_source"].update(head="e" * 40), "expected")
        self.incomplete(lambda _p, e, _j, _o: e["commitments"].update(plan_sha256="XYZ"), "expected")
        self.incomplete(lambda _p, e, _j, _o: e.pop("roles"), "expected")
        self.assertEqual(verdict.assess({}, [], {}, {})["verdict"], "INCOMPLETE")
        self.assertEqual(verdict.assess(None, None, None, None)["verdict"], "INCOMPLETE")

    def test_no_mutation_of_inputs(self):
        p, e = plan(), expected()
        j, o = journal(p, e), output(p, e)
        before = copy.deepcopy((p, e, j, o))
        verdict.assess(p, j, o, e)
        self.assertEqual((p, e, j, o), before)


@unittest.skipUnless(
    CONTROL is not None and (CONTROL / "verified-public-output.json").is_file(),
    "optional public control fixture absent",
)
class PublicShapeControl(unittest.TestCase):
    """The old PUBLIC diagnostic projection in the producer's real shape. It proves shape compatibility only, not a fresh validation."""

    def load(self):
        out = json.loads((CONTROL / "verified-public-output.json").read_text())
        rows = [json.loads(line) for line in (CONTROL / "days/RESULTS.jsonl").read_text().splitlines()]
        start = rows[0]
        p = {
            "generation": {
                "key_id": start["key_id"],
                "diagnostic_key_sha256": start["key_sha256"],
                "cohorts": [
                    {"split": "dev", "first_index": 1000, "per_family": 30},
                    {"split": "hidden-shift", "first_index": 1000, "per_family": 10},
                ],
            },
            "frozen_source": {
                "head": start["head"],
                "generator": start["generator"],
                "source_tree_packages_conveyorbench_src": start["source_tree"],
            },
        }
        e = {
            "commitments": copy.deepcopy(out["commitments"]),
            "roles": {
                r: {k: out["roles"][r][k] for k in ("manifest_sha256", "results_sha256")}
                for r in verdict.ROLES
            },
        }
        return p, rows, out, e

    def test_real_shape_is_accepted_and_counts_match_the_published_summary(self):
        p, rows, out, e = self.load()
        result = verdict.assess(p, rows, out, e)
        self.assertEqual(
            result["verdict"], "PASS", result
        )  # 88/90 and 30/30 for each of the two references in that old diagnostic
        self.assertEqual(result["counts"]["references"]["ref_a"]["dev_successes"], 88)
        self.assertEqual(result["counts"]["generation_cells"]["dev:NOMINAL"], {"accepted": 30, "rejected": 1})
        self.assertEqual(result["counts"]["attempted_total"], 121)

    def test_real_shape_negative_control(self):
        p, rows, out, e = self.load()
        day = next(d for d in out["days"] if d["ref_a"]["success"])
        day["ref_a"].update(success=False, failed_objectives=["refused"])
        sid = day["scenario_id"]
        cell = next(
            k
            for k in out["cells"]
            if k.replace(":", "-")
            .replace("DISRUPT", "disrupt")
            .replace("NOMINAL", "nominal")
            .replace("SURGE", "surge")
            in sid
        )
        out["cells"][cell]["ref_a_successes"] -= 1
        out["cells"][cell]["b_only"] += 1
        result = verdict.assess(p, rows, out, e)
        self.assertTrue(
            result["verdict"] == "FAIL" and result["reasons"][0].startswith("ref_a_"), result
        )  # one failure more than the old diagnostic
        out["cells"][cell]["b_only"] -= 1  # the summary no longer reconciles
        self.assertEqual(verdict.assess(p, rows, out, e)["verdict"], "INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
