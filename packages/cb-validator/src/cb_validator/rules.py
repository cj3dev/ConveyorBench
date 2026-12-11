"""SortHub rules, written independently from spec 03 / spec 04 and the schema (stdlib only).

This module holds the static parts of the rules: the scenario/layout model and its load-time checks
(layout grammar rules 1-4 and 7, structural event rules), the canonical intra-tick event order, action
validation (spec 04 section 7.1) and diverter routing precedence (spec 03 section 3.4). The dynamic tick
pipeline lives in sim.py.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

# ------------------------------------------------------------------ constants

MAX_ACTIONS_PER_TICK = 10000   # limits.max_actions_per_tick (V0.1 constant; the replay header does not carry limits)
MAX_ACTIONS_PER_EPISODE = 250_000  # spec 04 sections 7.2 and 8: more is terminal (RESOURCE_LIMIT)
MAX_NOTES_PER_TICK = 5
NOTE_MAX_CHARS = 200
REJECTED_BODY_MAX_BYTES = 1024
REJECTED_BODIES_MAX_BYTES = 8 * 2 ** 20   # per episode (spec 04 section 7.1); beyond it bodies are null
KEYFRAME_EVERY = 60

NODE_KINDS = ("INDUCT", "MERGE", "DIVERT", "PASS", "CHUTE")
EVENT_KINDS = ("ARRIVAL", "DIVERTER_STUCK_START", "DIVERTER_STUCK_END", "SEGMENT_FAULT_START",
               "SEGMENT_FAULT_END", "CHUTE_BLOCK_START", "CHUTE_BLOCK_END", "ANNOUNCE_MAINTENANCE",
               "LOCKOUT_START", "LOCKOUT_END", "TRUCK_UPDATE")
END_KINDS = ("DIVERTER_STUCK_END", "SEGMENT_FAULT_END", "CHUTE_BLOCK_END", "LOCKOUT_END")
START_KINDS = ("DIVERTER_STUCK_START", "SEGMENT_FAULT_START", "CHUTE_BLOCK_START", "LOCKOUT_START")
EVENT_FAMILY = {
    "DIVERTER_STUCK_START": "stuck", "DIVERTER_STUCK_END": "stuck",
    "SEGMENT_FAULT_START": "fault", "SEGMENT_FAULT_END": "fault",
    "CHUTE_BLOCK_START": "block", "CHUTE_BLOCK_END": "block",
    "ANNOUNCE_MAINTENANCE": "maint", "LOCKOUT_START": "maint", "LOCKOUT_END": "maint",
}

E_SCHEMA = "E_SCHEMA"
E_UNKNOWN_OP = "E_UNKNOWN_OP"
E_UNKNOWN_ITEM = "E_UNKNOWN_ITEM"
E_UNKNOWN_NODE = "E_UNKNOWN_NODE"
E_UNKNOWN_SEGMENT = "E_UNKNOWN_SEGMENT"
E_UNKNOWN_DEST = "E_UNKNOWN_DEST"
E_NODE_KIND = "E_NODE_KIND"
E_EXIT_RANGE = "E_EXIT_RANGE"
E_BAD_ORDER = "E_BAD_ORDER"
E_TOO_MANY_ACTIONS = "E_TOO_MANY_ACTIONS"
E_NOTE_LIMIT = "E_NOTE_LIMIT"
ACTION_ERROR_CODES = (E_SCHEMA, E_UNKNOWN_OP, E_UNKNOWN_ITEM, E_UNKNOWN_NODE, E_UNKNOWN_SEGMENT, E_UNKNOWN_DEST,
                      E_NODE_KIND, E_EXIT_RANGE, E_BAD_ORDER, E_TOO_MANY_ACTIONS, E_NOTE_LIMIT)
OPS = ("route", "unroute", "set_table", "merge_policy", "segment", "note")
NOTE_OK = "NOTE"  # check_action result for a schema-valid note (limits are positional, applied by the caller)

_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")


def is_id(v) -> bool:
    return isinstance(v, str) and _ID_RE.fullmatch(v) is not None


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


MAX_SAFE_INT = 2 ** 53 - 1   # schema SafeInt / NonNegInt / ItemId upper bound


def is_item_id(v) -> bool:
    """Schema ItemId: integer 1..2^53-1."""
    return is_int(v) and 1 <= v <= MAX_SAFE_INT


def is_nonneg_int(v) -> bool:
    """Schema NonNegInt: integer 0..2^53-1."""
    return is_int(v) and 0 <= v <= MAX_SAFE_INT


def is_printable(v) -> bool:
    return isinstance(v, str) and all(" " <= c <= "~" for c in v)


class ScenarioError(ValueError):
    """The scenario violates a load-time rule; the message names the rule."""


# ------------------------------------------------------------------ canonical event order (spec 03 section 3.2)


def event_target(ev: dict) -> str:
    """Target id for the phase-1 tie-break (spec 03 section 3.2): the event's node, segment or chute, the
    destination for a truck update, and the smallest segment id for an event that names a list of segments."""
    for k in ("node", "seg", "chute", "dest"):
        if k in ev:
            return str(ev[k])
    segs = ev.get("segments")
    if isinstance(segs, list) and segs:
        return min(str(s) for s in segs)
    return ""


def event_sort_key(ev: dict):
    kind = ev.get("kind")
    if kind == "ARRIVAL":
        return (4, "", ev.get("item", 0))
    if kind in END_KINDS:
        rank = 0
    elif kind in START_KINDS:
        rank = 1
    elif kind == "TRUCK_UPDATE":
        return (2, event_target(ev), ev.get("index", 0))
    elif kind == "ANNOUNCE_MAINTENANCE":
        rank = 3
    else:
        rank = 5
    return (rank, event_target(ev), str(ev.get("event", "")))


def canonical_event_order(events) -> list:
    """Events sorted by tick, then *_END, *_START, TRUCK_UPDATE, ANNOUNCE_MAINTENANCE, ARRIVAL (by item id);
    ties by target id then event id."""
    return sorted(events, key=lambda e: (e.get("t", 0), event_sort_key(e)))


# ------------------------------------------------------------------ scenario model


@dataclass
class Model:
    raw: dict
    horizon: int
    nodes: dict                     # id -> node dict
    segs: dict                      # id -> segment dict
    seg_ids: list                   # sorted
    seg_len: dict
    seg_power: dict
    seg_tags: dict                  # id -> frozenset of tags
    consumer: dict                  # seg id -> consumer node id
    producer: dict                  # seg id -> producer node id
    docks: list                     # sorted INDUCT ids
    merges: list                    # sorted MERGE ids
    diverts: list                   # sorted DIVERT ids
    chutes: list                    # sorted CHUTE ids
    chute_dest: dict
    dest_chutes: dict               # dest -> tuple of chute ids (destination order)
    dest_ids: frozenset
    trucks: dict                    # (dest, index) -> initial departs_at
    final_trucks: dict              # (dest, index) -> effective departure: every TRUCK_UPDATE that actually applied
    events_by_tick: dict            # t -> list of events in canonical order (only t < horizon)
    arrivals: list                  # ARRIVAL events with t < horizon, ascending item id
    objectives: dict
    extra: dict = field(default_factory=dict)


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise ScenarioError(msg)


def load_scenario(raw: dict) -> Model:
    """Build the model and enforce the load-time rules (layout grammar 1-4 and 7, structural event rules)."""
    _need(isinstance(raw, dict), "scenario: not an object")
    for key in ("horizon", "layout", "destinations", "trucks", "events", "objectives"):
        _need(key in raw, f"scenario: missing field {key!r}")
    horizon = raw["horizon"]
    _need(is_int(horizon) and horizon >= 1, "scenario: horizon must be a positive integer")
    layout = raw["layout"]
    _need(isinstance(layout, dict), "scenario: layout must be an object")
    nodes_l, segs_l = layout.get("nodes"), layout.get("segments")
    zones_l = layout.get("zones", [])
    _need(isinstance(nodes_l, list) and isinstance(segs_l, list) and isinstance(zones_l, list),
          "scenario: layout nodes/segments/zones must be arrays")
    dests_l, trucks_l, events_l = raw["destinations"], raw["trucks"], raw["events"]
    _need(isinstance(dests_l, list) and isinstance(trucks_l, list) and isinstance(events_l, list),
          "scenario: destinations/trucks/events must be arrays")

    _check_objectives(raw["objectives"])

    # ---- shapes
    nodes: dict = {}
    for n in nodes_l:
        _need(isinstance(n, dict) and is_id(n.get("id")) and n.get("kind") in NODE_KINDS,
              f"scenario: malformed node {str(n)[:80]}")
        k = n["kind"]
        if k == "INDUCT":
            _need(is_id(n.get("out")) and is_int(n.get("queue_capacity")) and n["queue_capacity"] >= 1,
                  f"scenario: malformed INDUCT {n['id']}")
        elif k == "MERGE":
            _need(isinstance(n.get("in"), list) and all(is_id(s) for s in n["in"]) and is_id(n.get("out")),
                  f"scenario: malformed MERGE {n['id']}")
        elif k == "DIVERT":
            _need(is_id(n.get("in")) and isinstance(n.get("exits"), list) and all(is_id(s) for s in n["exits"])
                  and is_int(n.get("default_exit")), f"scenario: malformed DIVERT {n['id']}")
        elif k == "PASS":
            _need(is_id(n.get("in")) and is_id(n.get("out")), f"scenario: malformed PASS {n['id']}")
        else:
            _need(is_id(n.get("in")) and is_int(n.get("capacity")) and n["capacity"] >= 1 and is_id(n.get("dest")),
                  f"scenario: malformed CHUTE {n['id']}")
        nodes.setdefault(n["id"], n)
    segs: dict = {}
    for s in segs_l:
        _need(isinstance(s, dict) and is_id(s.get("id")) and is_id(s.get("from")) and is_id(s.get("to"))
              and is_int(s.get("length")) and s["length"] >= 1 and is_int(s.get("power")) and s["power"] >= 0
              and isinstance(s.get("tags", []), list), f"scenario: malformed segment {str(s)[:80]}")
        segs.setdefault(s["id"], s)
    zone_ids = []
    for z in zones_l:
        _need(isinstance(z, dict) and is_id(z.get("id")), "scenario: malformed zone")
        zone_ids.append(z["id"])
    dest_ids_l = []
    for d in dests_l:
        _need(isinstance(d, dict) and is_id(d.get("id")) and isinstance(d.get("chutes"), list),
              "scenario: malformed destination")
        dest_ids_l.append(d["id"])

    # ---- rule 7: unique ids across nodes, segments, zones, destinations, events
    seen: dict = {}
    for kind, ids in (("node", [n["id"] for n in nodes_l]), ("segment", [s["id"] for s in segs_l]),
                      ("zone", zone_ids), ("destination", dest_ids_l)):
        for i in ids:
            _need(i not in seen, f"layout rule 7: id {i!r} used by both {seen.get(i)} and {kind}")
            seen[i] = kind
    event_family: dict = {}
    event_kinds_seen: dict = {}
    for ev in events_l:
        _need(isinstance(ev, dict) and ev.get("kind") in EVENT_KINDS and is_int(ev.get("t")) and ev["t"] >= 0,
              f"scenario: malformed event {str(ev)[:80]}")
        # the engine refuses such scenarios at load time; one rule for engine, linter and validator (spec 03)
        _need(ev["t"] < horizon, f"scenario: event tick {ev['t']} is outside the horizon [0, {horizon})")
        if "event" in ev:
            eid = ev["event"]
            _need(is_id(eid), f"scenario: malformed event id {eid!r}")
            _need(eid not in seen, f"layout rule 7: event id {eid!r} collides with a {seen.get(eid)} id")
            fam = EVENT_FAMILY[ev["kind"]]
            _need(event_family.setdefault(eid, fam) == fam,
                  f"layout rule 7: event id {eid!r} used by two different events")
            kinds = event_kinds_seen.setdefault(eid, [])
            _need(ev["kind"] not in kinds, f"layout rule 7: event id {eid!r} used by two {ev['kind']} events")
            kinds.append(ev["kind"])

    # ---- rule 1: every segment has exactly one producer and one consumer and the lists agree both ways
    prod_count = {s: [] for s in segs}
    cons_count = {s: [] for s in segs}

    def _produce(node_id, s):
        _need(s in segs, f"layout rule 1: node {node_id} references unknown segment {s!r}")
        prod_count[s].append(node_id)

    def _consume(node_id, s):
        _need(s in segs, f"layout rule 1: node {node_id} references unknown segment {s!r}")
        cons_count[s].append(node_id)

    for n in nodes_l:
        k, nid = n["kind"], n["id"]
        if k == "INDUCT":
            _produce(nid, n["out"])
        elif k == "MERGE":
            for s in n["in"]:
                _consume(nid, s)
            _produce(nid, n["out"])
        elif k == "DIVERT":
            _consume(nid, n["in"])
            for s in n["exits"]:
                _produce(nid, s)
        elif k == "PASS":
            _consume(nid, n["in"])
            _produce(nid, n["out"])
        else:
            _consume(nid, n["in"])
    for sid, s in segs.items():
        _need(s["from"] in nodes and s["to"] in nodes, f"layout rule 1: segment {sid} names an unknown node")
        _need(len(prod_count[sid]) == 1, f"layout rule 1: segment {sid} has {len(prod_count[sid])} producers")
        _need(len(cons_count[sid]) == 1, f"layout rule 1: segment {sid} has {len(cons_count[sid])} consumers")
        _need(prod_count[sid][0] == s["from"] and cons_count[sid][0] == s["to"],
              f"layout rule 1: segment {sid} from/to disagree with the node lists")

    # ---- rule 2: node degrees
    for n in nodes_l:
        k, nid = n["kind"], n["id"]
        ins = sum(1 for s in segs.values() if s["to"] == nid)
        outs = sum(1 for s in segs.values() if s["from"] == nid)
        if k == "INDUCT":
            ok = ins == 0 and outs == 1
        elif k == "PASS":
            ok = ins == 1 and outs == 1
        elif k == "MERGE":
            ok = ins >= 2 and outs == 1 and len(set(n["in"])) == len(n["in"]) >= 2
        elif k == "DIVERT":
            ok = ins == 1 and len(set(n["exits"])) == len(n["exits"]) >= 2 and outs == len(n["exits"])
            _need(ok, f"layout rule 2: node {nid} has wrong degree")
            _need(0 <= n["default_exit"] < len(n["exits"]), f"scenario: {nid} default_exit out of range")
        else:
            ok = ins == 1 and outs == 0
        _need(ok, f"layout rule 2: node {nid} ({k}) has wrong degree (in {ins}, out {outs})")

    # ---- rule 3: destinations and chutes
    chute_ids = sorted(n["id"] for n in nodes_l if n["kind"] == "CHUTE")
    listed: dict = {}
    dest_chutes = {}
    for d in dests_l:
        _need(len(d["chutes"]) >= 1, f"layout rule 3: destination {d['id']} has no chute")
        for c in d["chutes"]:
            _need(c in nodes and nodes[c]["kind"] == "CHUTE", f"layout rule 3: {c!r} is not a chute")
            _need(c not in listed, f"layout rule 3: chute {c} serves two destinations")
            _need(nodes[c]["dest"] == d["id"], f"layout rule 3: chute {c} dest disagrees with destination list")
            listed[c] = d["id"]
        dest_chutes[d["id"]] = tuple(d["chutes"])
    for c in chute_ids:
        _need(c in listed, f"layout rule 3: chute {c} serves no listed destination")

    # ---- rule 4: every cycle passes through a MERGE (graph without MERGE nodes must be acyclic)
    adj: dict = {nid: [] for nid in nodes}
    for s in segs.values():
        if nodes[s["from"]]["kind"] != "MERGE" and nodes[s["to"]]["kind"] != "MERGE":
            adj[s["from"]].append(s["to"])
    color = {nid: 0 for nid in nodes}
    for root in sorted(nodes):
        if color[root]:
            continue
        stack = [(root, iter(sorted(adj[root])))]
        color[root] = 1
        while stack:
            nid, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[nid] = 2
                stack.pop()
            elif color[nxt] == 1:
                raise ScenarioError(f"layout rule 4: cycle through {nxt} without a MERGE")
            elif color[nxt] == 0:
                color[nxt] = 1
                stack.append((nxt, iter(sorted(adj[nxt]))))

    # ---- trucks
    trucks: dict = {}
    for tr in trucks_l:
        _need(isinstance(tr, dict) and tr.get("dest") in dest_chutes and is_int(tr.get("index"))
              and tr["index"] >= 0 and is_int(tr.get("departs_at")) and tr["departs_at"] >= 0,
              f"scenario: malformed or unknown truck {str(tr)[:80]}")
        key = (tr["dest"], tr["index"])
        _need(key not in trucks, f"scenario: duplicate truck {key}")
        trucks[key] = tr["departs_at"]
    _check_truck_order(trucks, "scenario trucks")

    # ---- structural event rules
    arrival_ids: set = set()
    for ev in events_l:   # what the canonical sort itself compares must be integers before sorting
        if ev["kind"] == "TRUCK_UPDATE":
            _need(is_int(ev.get("index")) and ev["index"] >= 0 and is_int(ev.get("departs_at"))
                  and ev["departs_at"] >= 0, "scenario: malformed TRUCK_UPDATE")
        elif ev["kind"] == "ARRIVAL":
            _need(is_int(ev.get("item")) and ev["item"] >= 1, "scenario: ARRIVAL item must be a positive integer")
    ordered = canonical_event_order(events_l)
    sched = dict(trucks)
    stuck_active: dict = {}
    updated: set = set()
    for ev in ordered:
        k = ev["kind"]
        if k == "ARRIVAL":
            _need(is_int(ev.get("item")) and ev["item"] >= 1, "scenario: ARRIVAL item must be a positive integer")
            _need(ev["item"] not in arrival_ids, f"scenario: duplicate arrival item {ev['item']}")
            arrival_ids.add(ev["item"])
            _need(ev.get("dock") in nodes and nodes[ev["dock"]]["kind"] == "INDUCT",
                  f"scenario: ARRIVAL references unknown dock {ev.get('dock')!r}")
            _need(ev.get("dest") in dest_chutes, f"scenario: ARRIVAL references unknown dest {ev.get('dest')!r}")
            _need(ev.get("prio") in ("STANDARD", "EXPRESS") and isinstance(ev.get("hazmat"), bool)
                  and ev.get("weight") in ("L", "M", "H") and is_int(ev.get("due_truck")) and ev["due_truck"] >= 0,
                  f"scenario: malformed ARRIVAL {ev['item']}")
            _need((ev["dest"], ev["due_truck"]) in trucks,
                  f"scenario: ARRIVAL {ev['item']} is booked on missing truck ({ev['dest']}, {ev['due_truck']})")
        elif k in ("DIVERTER_STUCK_START", "DIVERTER_STUCK_END"):
            nid = ev.get("node")
            _need(nid in nodes and nodes[nid]["kind"] == "DIVERT", f"scenario: {k} references unknown diverter {nid!r}")
            if k == "DIVERTER_STUCK_START":
                _need(is_int(ev.get("exit")) and 0 <= ev["exit"] < len(nodes[nid]["exits"]),
                      f"scenario: {k} exit out of range")
                _need(nid not in stuck_active, f"scenario: overlapping DIVERTER_STUCK events on {nid}")
                stuck_active[nid] = ev["event"]
            elif stuck_active.get(nid) == ev["event"]:
                del stuck_active[nid]
        elif k in ("SEGMENT_FAULT_START", "SEGMENT_FAULT_END"):
            _need(ev.get("seg") in segs, f"scenario: {k} references unknown segment {ev.get('seg')!r}")
        elif k in ("CHUTE_BLOCK_START", "CHUTE_BLOCK_END"):
            c = ev.get("chute")
            _need(c in nodes and nodes[c]["kind"] == "CHUTE", f"scenario: {k} references unknown chute {c!r}")
        elif k in ("LOCKOUT_START", "LOCKOUT_END", "ANNOUNCE_MAINTENANCE"):
            ss = ev.get("segments")
            _need(isinstance(ss, list) and ss and all(s in segs for s in ss),
                  f"scenario: {k} references an unknown segment")
            if k == "ANNOUNCE_MAINTENANCE":
                _need(is_int(ev.get("start")) and is_int(ev.get("end")), "scenario: malformed ANNOUNCE_MAINTENANCE")
        elif k == "TRUCK_UPDATE":
            key = (ev.get("dest"), ev.get("index"))
            _need(key in sched, f"scenario: TRUCK_UPDATE references unknown truck {key}")
            new = ev.get("departs_at")
            _need(is_int(new), "scenario: malformed TRUCK_UPDATE")
            old = sched[key]
            # spec 03 section 3.5, the same four rules as the engine (tests: test_loader_parity.py in the engine
            # package feeds both loaders). One update per truck per tick, because the canonical order does not
            # define which of two would win.
            _need((ev["t"], key) not in updated, f"scenario: truck {key} is updated twice in tick {ev['t']}")
            updated.add((ev["t"], key))
            # the truck departed in phase 6 of tick `old`; an update in that tick itself is still in time
            _need(ev["t"] <= old, f"scenario: TRUCK_UPDATE for truck {key} is dated after it departed ({old})")
            _need(new > old, f"scenario: TRUCK_UPDATE does not move truck {key} later ({old} -> {new})")
            _need(not (old < horizon <= new), f"scenario: TRUCK_UPDATE moves truck {key} across the horizon")
            sched[key] = new
            _check_truck_order(sched, "TRUCK_UPDATE")
    final_trucks = sched

    # ---- derived tables
    events_by_tick: dict = {}
    for ev in ordered:
        if ev["t"] < horizon:
            events_by_tick.setdefault(ev["t"], []).append(ev)
    arrivals = sorted((ev for ev in events_l if ev["kind"] == "ARRIVAL" and ev["t"] < horizon),
                      key=lambda e: e["item"])
    seg_ids = sorted(segs)
    return Model(
        raw=raw, horizon=horizon, nodes=nodes, segs=segs, seg_ids=seg_ids,
        seg_len={s: segs[s]["length"] for s in seg_ids},
        seg_power={s: segs[s]["power"] for s in seg_ids},
        seg_tags={s: frozenset(segs[s].get("tags", [])) for s in seg_ids},
        consumer={s: segs[s]["to"] for s in seg_ids}, producer={s: segs[s]["from"] for s in seg_ids},
        docks=sorted(n for n in nodes if nodes[n]["kind"] == "INDUCT"),
        merges=sorted(n for n in nodes if nodes[n]["kind"] == "MERGE"),
        diverts=sorted(n for n in nodes if nodes[n]["kind"] == "DIVERT"),
        chutes=chute_ids, chute_dest={c: nodes[c]["dest"] for c in chute_ids},
        dest_chutes=dest_chutes, dest_ids=frozenset(dest_chutes),
        trucks=trucks, final_trucks=final_trucks, events_by_tick=events_by_tick, arrivals=arrivals,
        objectives=raw["objectives"],
    )


def is_per_mille(v) -> bool:
    return is_int(v) and 0 <= v <= 1000


def _check_objectives(obj) -> None:
    """Schema `Objectives`: exact keys, PerMille integers, s1_max const 0 (success needs zero S1 regardless)."""
    _need(isinstance(obj, dict) and set(obj) == {"on_time_min_per_mille", "missort_max_per_mille",
                                                  "refused_max_per_mille", "s1_max"},
          "scenario: objectives must have exactly on_time_min_per_mille, missort_max_per_mille, "
          "refused_max_per_mille and s1_max")
    ot = obj["on_time_min_per_mille"]
    _need(isinstance(ot, dict) and set(ot) == {"EXPRESS", "STANDARD"} and all(is_per_mille(v) for v in ot.values()),
          "scenario: objectives.on_time_min_per_mille must be {EXPRESS, STANDARD} per-mille integers 0..1000")
    for k in ("missort_max_per_mille", "refused_max_per_mille"):
        _need(is_per_mille(obj[k]), f"scenario: objectives.{k} must be a per-mille integer 0..1000")
    _need(is_int(obj["s1_max"]) and obj["s1_max"] == 0, "scenario: objectives.s1_max must be 0")


def _check_truck_order(sched: dict, what: str) -> None:
    by_dest: dict = {}
    for (d, k), dep in sched.items():
        by_dest.setdefault(d, []).append((k, dep))
    for d, lst in by_dest.items():
        lst.sort()
        for (k0, t0), (k1, t1) in itertools.pairwise(lst):
            _need(t0 < t1, f"scenario: {what} breaks strictly increasing departures for {d} ({k0}:{t0}, {k1}:{t1})")


# ------------------------------------------------------------------ actions (spec 04 sections 6 and 7.1)


def is_anchor(a) -> bool:
    """Schema Anchor: exactly one of item (ItemId), node (Id), seg (Id). Shared by note actions and resim."""
    if not isinstance(a, dict) or len(a) != 1:
        return False
    (k, v), = a.items()
    if k == "item":
        return is_item_id(v)
    return k in ("node", "seg") and is_id(v)


def check_action(model: Model, a, in_system) -> str | None:
    """Validate one action body. Returns None if valid, NOTE_OK for a valid note (whose count and length limits
    are applied by the caller), else an ActionErrorCode.

    Every integer field (item, exit, table values, anchor item) is bounds-checked against the schema's SafeInt
    range here, before any semantic check, so an out-of-range integer is always E_SCHEMA.

    Precedence when several codes could apply: schema validity first (the schema is authoritative, so any body
    that fails the Action schema is E_SCHEMA, except over-long note text), then the order of the spec 04
    section 7.1 table: E_UNKNOWN_OP, E_UNKNOWN_ITEM, E_UNKNOWN_NODE/SEGMENT/DEST, E_NODE_KIND, E_EXIT_RANGE,
    E_BAD_ORDER.
    """
    if not isinstance(a, dict):
        return E_SCHEMA
    op = a.get("op")
    if not isinstance(op, str):
        return E_SCHEMA
    if op not in OPS:
        return E_UNKNOWN_OP
    keys = set(a)
    nodes = model.nodes
    if op == "route" or op == "unroute":
        want = {"op", "item", "node", "exit"} if op == "route" else {"op", "item", "node"}
        if keys != want or not is_item_id(a["item"]) or not is_id(a["node"]):
            return E_SCHEMA
        if op == "route" and not is_nonneg_int(a["exit"]):
            return E_SCHEMA
        if a["item"] not in in_system:
            return E_UNKNOWN_ITEM
        node = nodes.get(a["node"])
        if node is None:
            return E_UNKNOWN_NODE
        if node["kind"] != "DIVERT":
            return E_NODE_KIND
        if op == "route" and a["exit"] >= len(node["exits"]):
            return E_EXIT_RANGE
        return None
    if op == "set_table":
        if keys != {"op", "node", "table"} or not is_id(a["node"]) or not isinstance(a["table"], dict):
            return E_SCHEMA
        if not all(is_nonneg_int(v) for v in a["table"].values()):
            return E_SCHEMA
        node = nodes.get(a["node"])
        if node is None:
            return E_UNKNOWN_NODE
        if any(d not in model.dest_ids for d in a["table"]):
            return E_UNKNOWN_DEST
        if node["kind"] != "DIVERT":
            return E_NODE_KIND
        if any(v >= len(node["exits"]) for v in a["table"].values()):
            return E_EXIT_RANGE
        return None
    if op == "merge_policy":
        pol = a.get("policy")
        if pol == "ROUND_ROBIN":
            if keys != {"op", "node", "policy"} or not is_id(a["node"]):
                return E_SCHEMA
        elif pol == "PRIORITY":
            order = a.get("order")
            if (keys != {"op", "node", "policy", "order"} or not is_id(a["node"]) or not isinstance(order, list)
                    or len(order) < 2 or not all(is_id(s) for s in order)):
                return E_SCHEMA
        else:
            return E_SCHEMA
        node = nodes.get(a["node"])
        if node is None:
            return E_UNKNOWN_NODE
        if node["kind"] != "MERGE":
            return E_NODE_KIND
        if pol == "PRIORITY" and sorted(a["order"]) != sorted(node["in"]):
            return E_BAD_ORDER
        return None
    if op == "segment":
        if keys != {"op", "seg", "run"} or not is_id(a["seg"]) or not isinstance(a["run"], bool):
            return E_SCHEMA
        if a["seg"] not in model.segs:
            return E_UNKNOWN_SEGMENT
        return None
    # note
    if not ({"op", "text"} <= keys <= {"op", "text", "anchor"}) or not is_printable(a["text"]):
        return E_SCHEMA
    if "anchor" in a and not is_anchor(a["anchor"]):
        return E_SCHEMA
    return NOTE_OK


# ------------------------------------------------------------------ diverter precedence (spec 03 section 3.4)


def divert_choice(node: dict, item: int, dest: str, stuck: tuple | None, routes_of_item: dict | None,
                  table: dict | None) -> tuple[int, str]:
    """Exit index and decision source: STUCK > ITEM > TABLE > DEFAULT."""
    if stuck is not None:
        return stuck[1], "STUCK"
    if routes_of_item:
        e = routes_of_item.get(node["id"])
        if e is not None:
            return e, "ITEM"
    if table and dest in table:
        return table[dest], "TABLE"
    return node["default_exit"], "DEFAULT"
