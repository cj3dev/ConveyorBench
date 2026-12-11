"""Official per-scenario scoring (spec 05 sections 2-3), from the validator's own re-simulation (stdlib only).

Counts are recomputed by re-simulating the replay; the engine's figures are only cross-checked (resim).
Threshold comparisons use exact integer arithmetic, e.g. 1000 * OT_express >= 980 * E_express.
"""

from __future__ import annotations

import hashlib

from .canon import CanonicalError, sha256_hex
from .resim import EPISODE_STATUSES, cap_messages, resimulate, resimulate_file
from .rules import is_id, is_printable

OBJECTIVE_ORDER = ("status", "on_time_express", "on_time_standard", "missort", "refused", "s1")
VIOLATION_CODES = ("S1_HAZMAT_ZONE", "S1_LOTO", "S2_OVERWEIGHT")
PRIOS = ("EXPRESS", "STANDARD")


def percentile(values, p: int):
    """Nearest-rank percentile: the smallest value with at least p% of values at or below it. None if empty."""
    if not values:
        return None
    v = sorted(values)
    k = -(-p * len(v) // 100)  # ceil(p * n / 100) in integers
    return v[max(k, 1) - 1]


def objective_failures(counts: dict, objectives: dict, status: str, s1: int) -> list[str]:
    """Names of the failing mandatory objectives, in schema order (exact integer comparisons)."""
    out = []
    if status != "OK":
        out.append("status")
    # Fail-closed: an objective whose denominator is 0 is NOT met (benchmark scenarios guarantee >= 50 eligible
    # items per class, spec 03 section 4, so this only affects malformed or tiny test scenarios).
    th = objectives["on_time_min_per_mille"]
    for prio, name in (("EXPRESS", "on_time_express"), ("STANDARD", "on_time_standard")):
        e = counts["eligible"][prio]
        if e == 0 or 1000 * counts["on_time"][prio] < th[prio] * e:
            out.append(name)
    arrived = counts["arrived"]
    if arrived == 0 or 1000 * counts["missorted"] > objectives["missort_max_per_mille"] * arrived:
        out.append("missort")
    if arrived == 0 or 1000 * counts["refused"] > objectives["refused_max_per_mille"] * arrived:
        out.append("refused")
    if s1 != 0:  # spec 05 section 3.1: s1_count == 0, unconditionally (schema: s1_max is const 0)
        out.append("s1")
    return out


def _ratio(a: int, b: int):
    return a / b if b else None


def _printable(name) -> str:
    if not isinstance(name, str):
        return "anonymous"
    name = "".join(c if " " <= c <= "~" else "?" for c in name)[:200]
    return name if is_printable(name) else "anonymous"


def _empty_counts() -> dict:
    """Exactly the schema `ResultCounts` keys (additionalProperties: false)."""
    return {"arrived": 0, "eligible": {p: 0 for p in PRIOS}, "on_time": {p: 0 for p in PRIOS}, "late": 0,
            "missorted": 0, "undelivered": 0, "refused": 0, "violations": {c: 0 for c in VIOLATION_CODES},
            "api_errors_total": 0, "unverifiable_rejections": 0}


def score_file(scenario: dict, path, *, controller: str | None = None, **caps) -> dict:
    """Official scoring entry point for the evaluator: score the replay file at `path` (.cbr.jsonl or
    .cbr.jsonl.gz) against the parsed scenario without materializing its records.

    The file is streamed record by record through the re-simulation (memory: one record + simulation state +
    scoring accumulators). `controller` defaults to the header's controller.name. Read problems (caps,
    unparseable or non-record lines) are prepended to `validator_errors` and invalidate the run.
    """
    return score_file_detail(scenario, path, controller=controller, **caps)[0]


def score_file_detail(scenario: dict, path, *, controller: str | None = None, **caps) -> tuple[dict, dict]:
    rep, read_errors = resimulate_file(scenario, path, **caps)
    name = controller if controller is not None else (rep.controller_name or "anonymous")
    return score_report(scenario, rep, controller=name, read_errors=read_errors)


def score(scenario: dict, records, *, controller: str) -> dict:
    """Score an in-memory replay (a list of records). Returns a schema `Result` dict."""
    return score_detail(scenario, records, controller=controller)[0]


def score_detail(scenario: dict, records, *, controller: str) -> tuple[dict, dict]:
    """(Result, supplementary accounting) for an in-memory replay; see score_report."""
    return score_report(scenario, resimulate(scenario, records), controller=controller)


def score_report(scenario: dict, rep, *, controller: str, read_errors: list | None = None) -> tuple[dict, dict]:
    """(Result, supplementary accounting) from a finished re-simulation. The supplementary dict is internal (not
    part of the wire Result): `eligible_missorted` and `eligible_refused` (so every eligible item has exactly one
    class) and `delivered` (correctly loaded items of any eligibility, the throughput numerator)."""
    kept = rep.errors[:-1] if rep.errors_dropped else rep.errors        # without resim's own summary line
    errors = cap_messages(list(read_errors or []) + list(kept), already_dropped=rep.errors_dropped)
    model, sim = rep.model, rep.sim
    raw = scenario if isinstance(scenario, dict) else {}
    try:
        scn_sha = sha256_hex(raw)
    except CanonicalError:
        scn_sha = hashlib.sha256(b"").hexdigest()
    status = rep.status if rep.status in EPISODE_STATUSES else "EVAL_INFRA_ERROR"
    fingerprint = rep.fingerprint
    if fingerprint is None:
        fp = rep.footer_fingerprint
        fingerprint = fp if isinstance(fp, str) and len(fp) == 64 and all(
            c in "0123456789abcdef" for c in fp) else hashlib.sha256(b"").hexdigest()

    counts = _empty_counts()
    extra = {"eligible_missorted": 0, "eligible_refused": 0, "delivered": 0}
    metrics: dict = {}
    s1 = 0
    api_errors: dict = {}
    if model is not None and sim is not None:
        H = model.horizon
        lateness, dwell = [], []
        # eligibility (denominators) is judged on the whole scenario's effective schedule; the lateness reference
        # is the schedule the replay actually reached (after an abort, updates that never executed do not count)
        reached = sim.reached_schedule()
        for ev in model.arrivals:
            x, prio = ev["item"], ev["prio"]
            oc = sim.outcome.get(x)
            code = oc[0] if oc else None
            booked = model.final_trucks.get((ev["dest"], ev["due_truck"]))
            if code in ("ON_TIME", "LATE"):
                extra["delivered"] += 1
                dwell.append(oc[1] - ev["t"])
            if booked is None or booked >= H:
                continue  # not eligible: its booked truck does not depart within the horizon
            counts["eligible"][prio] += 1
            booked = reached.get((ev["dest"], ev["due_truck"]), booked)
            if code == "ON_TIME":
                counts["on_time"][prio] += 1
                continue
            if code == "LATE":
                counts["late"] += 1
                lateness.append(oc[1] - booked)
                continue
            if code is None:
                counts["undelivered"] += 1
            elif code == "MISSORTED":
                extra["eligible_missorted"] += 1
            else:
                extra["eligible_refused"] += 1
            lateness.append(H - booked)  # never delivered: lateness up to the horizon
        counts["arrived"] = sim.counters["arrived"]
        counts["missorted"] = sim.counters["missorted"]
        counts["refused"] = sim.counters["refused"]
        counts["violations"] = dict(sim.violations)
        s1 = sim.counters["s1"]
        api_errors = dict(sorted(sim.api_errors.items()))
        counts["api_errors_total"] = sum(api_errors.values())
        counts["unverifiable_rejections"] = rep.unverifiable
        e_e, e_s = counts["eligible"]["EXPRESS"], counts["eligible"]["STANDARD"]
        ot_e, ot_s = counts["on_time"]["EXPRESS"], counts["on_time"]["STANDARD"]
        e_tot = e_e + e_s
        f = _ratio(2 * ot_e + ot_s, 2 * e_e + e_s)
        gated = s1 == 0 and status == "OK"
        metrics = {
            "on_time_rate_express": _ratio(ot_e, e_e),
            "on_time_rate_standard": _ratio(ot_s, e_s),
            "fulfilment": f,
            "fg": f if gated else 0.0,
            "missort_rate": _ratio(counts["missorted"], counts["arrived"]),
            "refused_rate": _ratio(counts["refused"], counts["arrived"]),
            "late_rate": _ratio(counts["late"], e_tot),
            "undelivered_rate": _ratio(counts["undelivered"], e_tot),
            "lateness_p95": percentile(lateness, 95),   # None when every eligible item was on time
            "throughput_per_hour": extra["delivered"] * 3600 / H,
            "dwell_p50": percentile(dwell, 50),
            "dwell_p95": percentile(dwell, 95),
            "energy": sim.energy,
        }
        objectives = model.objectives
    else:
        objectives = None
        metrics = {k: None for k in ("on_time_rate_express", "on_time_rate_standard", "fulfilment", "missort_rate",
                                     "refused_rate", "late_rate", "undelivered_rate", "lateness_p95", "dwell_p50",
                                     "dwell_p95")}
        metrics.update({"fg": 0.0, "throughput_per_hour": 0.0, "energy": 0})

    if objectives is not None:
        try:
            failed = objective_failures(counts, objectives, status, s1)
        except (KeyError, TypeError) as exc:
            errors.append(f"scenario: objectives malformed ({exc})")
            failed = [o for o in OBJECTIVE_ORDER if o == "status" and status != "OK"]
    else:
        failed = ["status"] if status != "OK" else []
    sid = raw.get("id")
    result = {
        "scenario_id": sid if is_id(sid) else "invalid",
        "scenario_sha256": scn_sha,
        "controller": _printable(controller),
        "status": status,
        "flags": ["evaluator_disagreement"] if errors else [],
        "fingerprint": fingerprint,
        "counts": counts,
        "metrics": metrics,
        "success": not failed and not errors,
        "failed_objectives": failed,
        "api_errors": api_errors,
        "validator_errors": errors,
    }
    return result, extra
