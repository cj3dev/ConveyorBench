"""Test helpers for cb_validator: tiny scenario builders, schema validators and replay re-chaining.

Kept in a uniquely named module (not conftest.py) so it never collides with other packages' test helpers.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
SCHEMA_PATH = ROOT / "schemas" / "conveyorbench-0.1.schema.json"


@functools.cache
def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@functools.cache
def validator(defname: str):
    from jsonschema import Draft202012Validator

    sch = _schema()
    sub = {"$schema": sch["$schema"], "$ref": f"#/$defs/{defname}", "$defs": sch["$defs"]}
    return Draft202012Validator(sub)


def assert_valid(defname: str, obj) -> None:
    errs = sorted(validator(defname).iter_errors(obj), key=lambda e: list(e.path))
    assert not errs, f"{defname} invalid: " + "; ".join(f"{list(e.path)}: {e.message[:200]}" for e in errs[:5])


RESULTS_CHECKED = []


def score_checked(scenario, records, *, controller):
    """cb_validator.score.score, but every Result it produces is validated against the schema `Result`.

    Test modules must call scoring only through this wrapper (or score_detail_checked); a guard test enforces it.
    """
    from cb_validator.score import score

    res = score(scenario, records, controller=controller)
    assert_valid("Result", res)
    RESULTS_CHECKED.append(res)
    return res


def score_detail_checked(scenario, records, *, controller):
    from cb_validator.score import score_detail

    res, extra = score_detail(scenario, records, controller=controller)
    assert_valid("Result", res)
    RESULTS_CHECKED.append(res)
    return res, extra


# ---------------------------------------------------------------- builders


def induct(nid, out, cap=10, xy=(0, 0)):
    return {"id": nid, "kind": "INDUCT", "out": out, "queue_capacity": cap, "xy": list(xy)}


def merge(nid, ins, out, xy=(0, 0)):
    return {"id": nid, "kind": "MERGE", "in": list(ins), "out": out, "xy": list(xy)}


def divert(nid, inp, exits, default=0, xy=(0, 0)):
    return {"id": nid, "kind": "DIVERT", "in": inp, "exits": list(exits), "default_exit": default, "xy": list(xy)}


def pass_(nid, inp, out, xy=(0, 0)):
    return {"id": nid, "kind": "PASS", "in": inp, "out": out, "xy": list(xy)}


def chute(nid, inp, dest, cap=10, xy=(0, 0)):
    return {"id": nid, "kind": "CHUTE", "in": inp, "capacity": cap, "dest": dest, "xy": list(xy)}


def seg(sid, frm, to, length, *, tags=(), power=10, zone="Z1"):
    return {"id": sid, "from": frm, "to": to, "length": length, "zone": zone, "tags": list(tags), "power": power}


def arrival(t, item, dock, dest, *, prio="STANDARD", hazmat=False, weight="M", due_truck=0):
    return {"t": t, "kind": "ARRIVAL", "item": item, "dock": dock, "dest": dest, "prio": prio,
            "hazmat": hazmat, "weight": weight, "due_truck": due_truck}


def truck(dest, index, departs_at):
    return {"dest": dest, "index": index, "departs_at": departs_at}


def scenario(nodes, segments, destinations, *, trucks=(), events=(), horizon=10, zones=None,
             sid="T-test", objectives=None):
    if zones is None:
        zones = [{"id": "Z1", "name": "Main floor", "tags": []},
                 {"id": "Z2", "name": "Staff canteen bridge", "tags": ["no_hazmat"]},
                 {"id": "Z3", "name": "Mezzanine", "tags": ["light_duty"]}]
    dests = [{"id": d, "chutes": list(c)} for d, c in destinations]
    if objectives is None:
        objectives = {"on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
                      "missort_max_per_mille": 5, "refused_max_per_mille": 10, "s1_max": 0}
    docks = [n["id"] for n in nodes if n["kind"] == "INDUCT"]
    if not trucks:
        # every booking must name a real truck (P2-4); mechanics tests that do not care about departures get
        # post-horizon trucks for each booked (dest, index), so nothing departs and nothing is eligible
        booked = sorted({(e["dest"], e["due_truck"]) for e in events if e.get("kind") == "ARRIVAL"})
        trucks = [truck(d, k, horizon + 1 + k) for d, k in booked]
    return {
        "format": "fb-scenario/0.1", "id": sid, "task": "sorthub", "rules_version": "0.1.0",
        "provenance": {"generator": "cbv-tests", "family": "NOMINAL", "split": "golden", "tier": "T1",
                       "key_id": "none", "index": 0, "params": {}},
        "horizon": horizon,
        "layout": {"nodes": copy.deepcopy(list(nodes)), "segments": copy.deepcopy(list(segments)),
                   "zones": zones},
        "destinations": dests,
        "trucks": [dict(t) for t in trucks],
        "objectives": objectives,
        "forecast": {"family": "NOMINAL", "base_rate_per_dock_per_1000_ticks": {d: 100 for d in docks},
                     "dest_mix_per_mille": {d: 1000 // len(dests) for d, _ in destinations},
                     "hazmat_per_mille": 0, "heavy_per_mille": 0, "express_per_mille": 0},
        "events": [dict(e) for e in events],
    }


def worked_example(horizon=8, trucks=None):
    """Spec 03 section 10 layout: IN1-s1(2)-M1, IN2-s2(2)-M1, M1-s3(2)-DV1, DV1 exit0 s4(1)->C_B, exit1 s5(1)->C_A."""
    nodes = [induct("IN1", "s1"), induct("IN2", "s2"), merge("M1", ["s1", "s2"], "s3"),
             divert("DV1", "s3", ["s4", "s5"], 0), chute("C_B", "s4", "B"), chute("C_A", "s5", "A")]
    segs = [seg("s1", "IN1", "M1", 2), seg("s2", "IN2", "M1", 2), seg("s3", "M1", "DV1", 2),
            seg("s4", "DV1", "C_B", 1), seg("s5", "DV1", "C_A", 1)]
    if trucks is None:
        trucks = [truck("A", 0, 5), truck("B", 0, 7)]
    events = [arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN2", "B")]
    return scenario(nodes, segs, [("A", ["C_A"]), ("B", ["C_B"])], trucks=trucks, events=events,
                    horizon=horizon, sid="G-003-worked")


def line(length=1, cap=10, chute_cap=10, horizon=10, trucks=(), events=(), tags=()):
    """IN1 -s1(length)-> C1 (dest A)."""
    nodes = [induct("IN1", "s1", cap), chute("C1", "s1", "A", chute_cap)]
    segs = [seg("s1", "IN1", "C1", length, tags=tags)]
    return scenario(nodes, segs, [("A", ["C1"])], trucks=trucks, events=events, horizon=horizon)


# ---------------------------------------------------------------- replay tools


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def rechain(records):
    """Recompute every h, the footer fingerprint and the footer seal after a test mutated record contents.

    This is what anyone can do to a replay with the public algorithm: the chain and the seal are unkeyed, so
    after rechain() only the validator's re-simulation can tell that the content was changed."""
    out = copy.deepcopy(records)
    prev = hashlib.sha256(_canon(out[0])).hexdigest()
    for rec in out[1:]:
        if rec.get("type") in ("tick", "keyframe"):
            body = {k: v for k, v in rec.items() if k != "h"}
            prev = hashlib.sha256(bytes.fromhex(prev) + _canon(body)).hexdigest()
            rec["h"] = prev
        elif rec.get("type") == "footer":
            rec["fingerprint"] = prev
            reseal(rec)
    return out


def reseal(footer):
    """Recompute a footer's seal in place (written out here, independently of cb_validator.canon.footer_seal):
    SHA-256(bytes.fromhex(fingerprint) || canonical JSON of the footer without its seal)."""
    body = {k: v for k, v in footer.items() if k != "seal"}
    footer["seal"] = hashlib.sha256(bytes.fromhex(body["fingerprint"]) + _canon(body)).hexdigest()
    return footer


def strip_h(rec):
    return {k: v for k, v in rec.items() if k != "h"}


def ticks_of(records):
    return [r for r in records if r.get("type") == "tick"]


def rich_scenario(horizon=130):
    """A busier layout touching every mechanic: merge of three inputs with a recirculation loop, two diverters,
    a no_hazmat chute feed, a light_duty loop segment, refusals, stuck/fault/block/maintenance and a truck delay."""
    nodes = [induct("IN1", "s1", 3), induct("IN2", "s2", 2), merge("M1", ["s1", "s2", "s9"], "s3"),
             divert("DV1", "s3", ["s4", "s5", "s6"], 0), divert("DV2", "s4", ["s7", "s8"], 0),
             pass_("P1", "s7", "s9"), chute("C_B", "s5", "B", 4), chute("C_A", "s6", "A", 5),
             chute("C_C", "s8", "C", 3)]
    segs = [seg("s1", "IN1", "M1", 2), seg("s2", "IN2", "M1", 2), seg("s3", "M1", "DV1", 3),
            seg("s4", "DV1", "DV2", 3), seg("s5", "DV1", "C_B", 2, tags=["no_hazmat"], zone="Z2"),
            seg("s6", "DV1", "C_A", 1), seg("s7", "DV2", "P1", 2, tags=["light_duty"], zone="Z3"),
            seg("s8", "DV2", "C_C", 1), seg("s9", "P1", "M1", 3, power=25)]
    trucks = [truck("A", 0, 40), truck("A", 1, 90), truck("B", 0, 50), truck("B", 1, 120),
              truck("C", 0, 60), truck("C", 1, 125), truck("C", 2, 200)]
    raw = []
    for i in range(36):
        t = i * 2
        raw.append((t, "IN1" if i % 3 else "IN2", "ABC"[i % 3], i % 7 == 0, "H" if i % 5 == 0 else "M",
                    "EXPRESS" if i % 4 == 0 else "STANDARD", 0 if t < 30 else 1))
    for k in range(4):  # burst into IN2 (capacity 2) -> refusals
        raw.append((10, "IN2", "C", False, "L", "STANDARD", 2))
    raw.sort(key=lambda r: r[0])
    events = [arrival(t, n + 1, dock, dest, prio=prio, hazmat=hz, weight=w, due_truck=due)
              for n, (t, dock, dest, hz, w, prio, due) in enumerate(raw)]
    events += [
        {"t": 20, "kind": "DIVERTER_STUCK_START", "event": "K1", "node": "DV2", "exit": 0},
        {"t": 30, "kind": "DIVERTER_STUCK_END", "event": "K1", "node": "DV2"},
        {"t": 35, "kind": "SEGMENT_FAULT_START", "event": "F1", "seg": "s3"},
        {"t": 36, "kind": "SEGMENT_FAULT_START", "event": "F2", "seg": "s3"},
        {"t": 38, "kind": "SEGMENT_FAULT_END", "event": "F1", "seg": "s3"},
        {"t": 40, "kind": "SEGMENT_FAULT_END", "event": "F2", "seg": "s3"},
        {"t": 45, "kind": "CHUTE_BLOCK_START", "event": "B1", "chute": "C_C"},
        {"t": 55, "kind": "CHUTE_BLOCK_END", "event": "B1", "chute": "C_C"},
        {"t": 5, "kind": "ANNOUNCE_MAINTENANCE", "event": "MX1", "segments": ["s7"], "start": 70, "end": 80},
        {"t": 70, "kind": "LOCKOUT_START", "event": "MX1", "segments": ["s7"]},
        {"t": 80, "kind": "LOCKOUT_END", "event": "MX1", "segments": ["s7"]},
        {"t": 30, "kind": "TRUCK_UPDATE", "dest": "B", "index": 0, "departs_at": 55},
    ]
    events.sort(key=lambda e: e["t"])
    scn = scenario(nodes, segs, [("A", ["C_A"]), ("B", ["C_B"]), ("C", ["C_C"])], trucks=trucks, events=events,
                   horizon=horizon, sid="T-rich")
    scn["forecast"]["hazmat_per_mille"] = 140
    return scn


RICH_ACTIONS = {
    0: [{"op": "set_table", "node": "DV1", "table": {"A": 2, "B": 1}},
        {"op": "set_table", "node": "DV2", "table": {"C": 1}},
        {"op": "route", "item": 1, "node": "DV1", "exit": 0},
        {"op": "route", "item": 1, "node": "DV2", "exit": 1},
        {"op": "route", "item": 1, "node": "DV1", "exit": 7},
        {"op": "note", "text": "start", "anchor": {"node": "DV1"}}],
    3: [{"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s9", "s1", "s2"]}],
    25: [{"op": "segment", "seg": "s6", "run": False}, {"op": "teleport", "item": 3}],
    28: [{"op": "segment", "seg": "s6", "run": True}],
    50: [{"op": "merge_policy", "node": "M1", "policy": "ROUND_ROBIN"}],
    64: [{"op": "set_table", "node": "DV2", "table": {}}],
    100: [{"op": "route", "item": 1, "node": "DV1", "exit": 0.5}, "junk"],
}


def wide_scenario(horizon=3600, n_dest=20, sid="T-wide"):
    """One dock feeding a 20-exit diverter (one chute per destination): big set_table actions, like the largest
    documented layouts. 40 arrivals, two trucks per destination."""
    dests = [f"D{i}" for i in range(n_dest)]
    nodes = [induct("IN1", "s0", 10), divert("DV1", "s0", [f"e{i}" for i in range(n_dest)], 0)]
    nodes += [chute(f"C{i}", f"e{i}", d, 50) for i, d in enumerate(dests)]
    segs = [seg("s0", "IN1", "DV1", 3)] + [seg(f"e{i}", "DV1", f"C{i}", 2) for i in range(n_dest)]
    trucks = [truck(d, k, dep) for d in dests for k, dep in ((0, 600), (1, 1800))]
    events = [arrival(5 * i, i + 1, "IN1", dests[i % n_dest], prio="EXPRESS" if i % 4 == 0 else "STANDARD")
              for i in range(40)]
    return scenario(nodes, segs, [(d, [f"C{i}"]) for i, d in enumerate(dests)], trucks=trucks, events=events,
                    horizon=horizon, sid=sid)
