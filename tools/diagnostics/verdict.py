"""Pure numerical verdict for the q2 fresh public validation. No I/O, no hashing of files, no engine.

assess(plan, journal_rows, public_output, expected) -> {"verdict", "reasons", "counts"}.
Inputs are the frozen plan dict, the 122 strict-decoded RESULTS.jsonl rows (start + 120 days + terminal),
the launcher's PUBLIC-OUTPUT object, and root's expected commitments. Only fixed vocabulary and aggregate counts are
returned. PASS is only the numeric gates plus the evidence the producer already attests; it is NOT authentication.
"""

from __future__ import annotations

import re

FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")
SPLITS = {"dev": 30, "hidden-shift": 10}  # accepted days per family cell, fixed by the protocol
ROLES = ("ref_a", "ref_b")
MIN_DEV, MIN_SHIFT = 88, 30  # per reference, of 90 and 30
OUTPUT_FORMAT = "fb-public-ref-diagnostic-output/0.1"
STATUSES = {
    "OK",
    "CONTROLLER_CRASH",
    "CONTROLLER_TIMEOUT",
    "PROTOCOL_ERROR",
    "RESOURCE_LIMIT",
    "EVAL_INFRA_ERROR",
}
OBJECTIVES = {"status", "on_time_express", "on_time_standard", "missort", "refused", "s1"}
FLAGS = {"nondeterministic", "timing_sensitive", "evaluator_disagreement"}
START_KEYS = {
    "controller_secret_sha256",
    "declared_days",
    "generator",
    "head",
    "key_id",
    "key_sha256",
    "kind",
    "plan_sha256",
    "public_replays_supplied",
    "python",
    "script_sha256",
    "source_tree",
}
DAY_KEYS = {
    "attempts",
    "bytes",
    "canonical_sha256",
    "family",
    "file",
    "file_sha256",
    "generation_attempt",
    "id",
    "index",
    "kind",
    "rejected",
    "seq",
    "split",
    "status",
}
TERMINAL_KEYS = {
    "accepted",
    "attempted_total",
    "cells",
    "kind",
    "manifest_sha256",
    "observed_only",
    "overlap_checked_replays",
    "rejected_total",
    "rejections_tsv_sha256",
    "scenario_set_sha256",
    "status",
}
OUTPUT_KEYS = {
    "cells",
    "code",
    "commitments",
    "days",
    "denominator",
    "format",
    "roles",
    "status",
    "stopped_at",
}
COMMIT_KEYS = {
    "archive_sha256",
    "controller_secret_sha256",
    "evaluation_script_sha256",
    "generation_receipt_sha256",
    "generation_script_sha256",
    "head",
    "plan_sha256",
    "run_record_sha256",
    "scenario_set_sha256",
    "served_replays_sha256",
}
ROLE_KEYS = {"exit_code", "manifest_sha256", "results_sha256", "state", "stderr_sha256", "summary_sha256"}
CELL_KEYS = {"days", "ref_a_successes", "ref_b_successes", "both_fail", "a_only", "b_only"}
PROJECTION_KEYS = {"success", "status", "failed_objectives", "flags"}


class Incomplete(Exception):
    """Evidence is malformed, contradictory or mismatched; `code` is a fixed public reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def need(ok: bool, code: str) -> None:
    if not ok:
        raise Incomplete(code)


def is_int(value) -> bool:
    return type(value) is int


def is_hex(value, size: int = 64) -> bool:
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None


def has_keys(value, keys) -> bool:
    return type(value) is dict and set(value) == set(keys)


def plain(value) -> bool:
    """Only JSON-plain values: no float/NaN, no tuples, no non-string keys."""
    kind = type(value)
    if kind is dict:
        return all(type(k) is str and plain(v) for k, v in value.items())
    return all(plain(v) for v in value) if kind is list else value is None or kind in (bool, int, str)


def same(a, b) -> bool:
    return type(a) is type(b) and a == b


def vocabulary_list(value, vocab) -> bool:
    return (
        type(value) is list
        and all(type(v) is str for v in value)
        and value == sorted(set(value))
        and set(value) <= vocab
    )


def roster(plan: dict) -> list:
    """Declared (split, family, index, id) in the generator's order: cohort, then family, then index."""
    cohorts = plan["generation"]["cohorts"]
    need(
        type(cohorts) is list
        and all(type(c) is dict and {"split", "first_index", "per_family"} <= set(c) for c in cohorts),
        "plan",
    )
    need(
        all(
            type(c["split"]) is str
            and is_int(c["first_index"])
            and is_int(c["per_family"])
            and c["first_index"] >= 0
            for c in cohorts
        ),
        "plan",
    )
    need(sorted((c["split"], c["per_family"]) for c in cohorts) == sorted(SPLITS.items()), "plan")
    days = [
        (c["split"], f, i, f"S-{c['split']}-{f.lower()}-{i:03d}")
        for c in cohorts
        for f in FAMILIES
        for i in range(c["first_index"], c["first_index"] + c["per_family"])
    ]
    need(len(days) == 120 and len({d[3] for d in days}) == 120, "plan")
    return days


def check_expected(expected: dict, plan: dict) -> None:
    need(has_keys(expected, ("commitments", "roles")) and plain(expected), "expected")
    c = expected["commitments"]
    need(
        has_keys(c, COMMIT_KEYS)
        and has_keys(c["archive_sha256"], ROLES)
        and is_hex(c["head"], 40)
        and all(is_hex(v) for k, v in c.items() if k not in ("archive_sha256", "head"))
        and all(is_hex(v) for v in c["archive_sha256"].values()),
        "expected",
    )
    need(
        len(set(c["archive_sha256"].values())) == 2 and same(c["head"], plan["frozen_source"]["head"]),
        "expected",
    )
    need(
        has_keys(expected["roles"], ROLES)
        and all(
            has_keys(r, ("manifest_sha256", "results_sha256")) and all(is_hex(v) for v in r.values())
            for r in expected["roles"].values()
        ),
        "expected",
    )


def check_journal(plan: dict, rows: list, expected: dict, days: list) -> dict:
    """Strict start + 120 accepted days in declared order + COMPLETE terminal; returns per-cell [accepted, rejected]."""
    need(
        type(rows) is list and len(rows) == 122 and plain(rows) and all(type(r) is dict for r in rows),
        "journal",
    )
    start, body, term = rows[0], rows[1:-1], rows[-1]
    c, gen, src = expected["commitments"], plan["generation"], plan["frozen_source"]
    need(
        has_keys(start, START_KEYS)
        and start["kind"] == "start"
        and is_int(start["declared_days"])
        and start["declared_days"] == 120
        and is_int(start["public_replays_supplied"])
        and start["public_replays_supplied"] == 13,
        "journal",
    )
    need(
        all(
            same(start[k], v)
            for k, v in (
                ("plan_sha256", c["plan_sha256"]),
                ("script_sha256", c["generation_script_sha256"]),
                ("controller_secret_sha256", c["controller_secret_sha256"]),
                ("head", c["head"]),
                ("generator", src["generator"]),
                ("source_tree", src["source_tree_packages_conveyorbench_src"]),
                ("key_id", gen["key_id"]),
                ("key_sha256", gen["diagnostic_key_sha256"]),
            )
        ),
        "binding",
    )
    cells, hashes = {}, set()
    for pos, (row, (split, family, index, sid)) in enumerate(zip(body, days)):
        attempts = row.get("attempts")
        need(
            has_keys(row, DAY_KEYS)
            and row["kind"] == "day"
            and row["status"] == "accepted"
            and type(attempts) is list
            and attempts,
            "journal",
        )
        n = len(attempts)
        need(
            all(type(a) is dict and is_int(a.get("a")) and type(a.get("c")) is list for a in attempts)
            and [a["a"] for a in attempts] == list(range(n))
            and attempts[-1]["o"] == "accepted"
            and has_keys(attempts[-1], ("a", "c", "o"))
            and all(
                has_keys(a, ("a", "c", "o", "t")) and a["o"] == "rejected" and a["c"] and type(a["t"]) is str
                for a in attempts[:-1]
            ),
            "construction",
        )  # a recorded "error" attempt (or any non-guard rejection) is never ignored
        need(
            is_int(row["seq"])
            and row["seq"] == pos
            and is_int(row["index"])
            and row["index"] == index
            and row["split"] == split
            and row["family"] == family
            and row["id"] == sid
            and row["file"] == f"{split}/{sid}.json",
            "journal",
        )
        need(
            all(is_int(row[k]) and row[k] == n - 1 for k in ("generation_attempt", "rejected"))
            and is_int(row["bytes"])
            and row["bytes"] > 0
            and is_hex(row["canonical_sha256"])
            and is_hex(row["file_sha256"]),
            "journal",
        )
        hashes.add(row["canonical_sha256"])
        cell = cells.setdefault(f"{split}:{family}", [0, 0])
        cell[0], cell[1] = cell[0] + 1, cell[1] + n - 1
    rejected = sum(r for _, r in cells.values())
    need(len(hashes) == 120 and len(cells) == 6, "journal")
    need(
        has_keys(term, TERMINAL_KEYS)
        and term["kind"] == "terminal"
        and term["status"] == "COMPLETE"
        and term["observed_only"] is False
        and is_int(term["accepted"])
        and term["accepted"] == 120
        and is_int(term["rejected_total"])
        and term["rejected_total"] == rejected
        and is_int(term["attempted_total"])
        and term["attempted_total"] == 120 + rejected
        and is_int(term["overlap_checked_replays"])
        and term["overlap_checked_replays"] >= 13
        and all(is_hex(term[k]) for k in ("manifest_sha256", "rejections_tsv_sha256", "scenario_set_sha256")),
        "journal",
    )
    need(same(term["scenario_set_sha256"], c["scenario_set_sha256"]), "binding")
    need(
        has_keys(term["cells"], cells)
        and all(
            has_keys(v, ("accepted", "rejected"))
            and [v["accepted"], v["rejected"]] == cells[k]
            and all(is_int(x) for x in v.values())
            for k, v in term["cells"].items()
        ),
        "journal",
    )
    return cells


def check_output_bindings(out: dict, expected: dict) -> None:
    need(
        has_keys(out, OUTPUT_KEYS)
        and plain(out)
        and out["format"] == OUTPUT_FORMAT
        and out["status"] == "COMPLETE"
        and out["code"] == "COMPLETE"
        and out["stopped_at"] is None,
        "producer",
    )
    need(
        out["commitments"] == expected["commitments"], "binding"
    )  # both sides are plain and shape-checked: leaves are exact strings
    need(has_keys(out["roles"], ROLES), "producer")
    for role, info in out["roles"].items():
        need(
            has_keys(info, ROLE_KEYS)
            and info["state"] == "COMPLETE"
            and is_int(info["exit_code"])
            and info["exit_code"] == 0
            and all(is_hex(info[k]) for k in ROLE_KEYS - {"state", "exit_code"}),
            "producer",
        )
        need(
            {k: info[k] for k in ("manifest_sha256", "results_sha256")} == expected["roles"][role], "binding"
        )


def score(out: dict, days: list) -> tuple:
    """Recount each reference from every day projection, never a union; reconcile with the summary cells."""
    where = {sid: (split, family) for split, family, _, sid in days}
    rows = out["days"]
    need(
        type(rows) is list
        and len(rows) == 120
        and all(has_keys(d, ("scenario_id", *ROLES)) for d in rows)
        and [d["scenario_id"] for d in rows] == sorted(where),
        "projection",
    )  # sorted, complete, no duplicate or foreign ids
    tally = {f"{s}:{f}": dict.fromkeys(CELL_KEYS, 0) for s, f, _, _ in days}
    wins = {r: {"dev": 0, "hidden-shift": 0} for r in ROLES}
    for d in rows:
        split, family = where[d["scenario_id"]]
        ok = {}
        for role in ROLES:
            p = d[role]
            need(
                has_keys(p, PROJECTION_KEYS)
                and type(p["success"]) is bool
                and type(p["status"]) is str
                and p["status"] in STATUSES - {"EVAL_INFRA_ERROR"}
                and vocabulary_list(p["failed_objectives"], OBJECTIVES)
                and vocabulary_list(p["flags"], FLAGS)
                and "evaluator_disagreement" not in p["flags"],
                "projection",
            )
            # a success is a clean OK; a scored failure (including a wall-limited one) must show why it failed
            need(
                p["status"] == "OK" and not p["failed_objectives"]
                if p["success"]
                else p["status"] != "OK" or p["failed_objectives"],
                "projection",
            )
            ok[role] = p["success"]
            wins[role][split] += ok[role]
        cell = tally[f"{split}:{family}"]
        cell["days"] += 1
        cell["ref_a_successes"] += ok["ref_a"]
        cell["ref_b_successes"] += ok["ref_b"]
        cell["both_fail"] += not (ok["ref_a"] or ok["ref_b"])
        cell["a_only"] += ok["ref_a"] and not ok["ref_b"]
        cell["b_only"] += ok["ref_b"] and not ok["ref_a"]
    need(
        has_keys(out["denominator"], ("total", "dev", "hidden-shift"))
        and all(is_int(v) for v in out["denominator"].values())
        and out["denominator"] == {"total": 120, "dev": 90, "hidden-shift": 30},
        "summary",
    )
    need(
        has_keys(out["cells"], tally)
        and all(
            has_keys(v, CELL_KEYS) and all(is_int(x) for x in v.values()) and v == tally[k]
            for k, v in out["cells"].items()
        ),
        "summary",
    )
    return wins


def assess(plan: dict, journal_rows: list, public_output: dict, expected: dict) -> dict:
    """INCOMPLETE if the evidence is not a coherent whole, FAIL if coherent but a gate is missed, PASS only if every gate holds."""
    try:
        days = roster(plan)
        check_expected(expected, plan)
        cells = check_journal(plan, journal_rows, expected, days)
        check_output_bindings(public_output, expected)
        wins = score(public_output, days)
    except Incomplete as error:
        return {"verdict": "INCOMPLETE", "reasons": [error.code], "counts": {}}
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, RecursionError):
        return {"verdict": "INCOMPLETE", "reasons": ["malformed"], "counts": {}}
    reasons = []
    if any(5 * rejected > accepted + rejected for accepted, rejected in cells.values()):
        reasons.append("generation_rejection_rate")
    for role in ROLES:
        if wins[role]["dev"] < MIN_DEV:
            reasons.append(f"{role}_dev_below_{MIN_DEV}")
        if wins[role]["hidden-shift"] < MIN_SHIFT:
            reasons.append(f"{role}_shift_below_{MIN_SHIFT}")
    counts = {
        "generation_cells": {k: {"accepted": a, "rejected": r} for k, (a, r) in sorted(cells.items())},
        "attempted_total": 120 + sum(r for _, r in cells.values()),
        "references": {
            role: {
                "dev_successes": w["dev"],
                "dev_days": 90,
                "shift_successes": w["hidden-shift"],
                "shift_days": 30,
                "scored_failures": 120 - w["dev"] - w["hidden-shift"],
            }
            for role, w in wins.items()
        },
    }
    return {"verdict": "FAIL" if reasons else "PASS", "reasons": reasons, "counts": counts}
