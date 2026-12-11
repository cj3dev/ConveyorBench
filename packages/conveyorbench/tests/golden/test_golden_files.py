"""Schema validity and self-consistency of the golden micro-scenarios.

These tests do not simulate anything. They check that every golden scenario is
schema-valid, that its layout satisfies the engine-enforced layout grammar
(spec 03 section 3.1, rules 1-4 and 7) and event rules, and that every
`.expect.json` file is well formed and only references ids that exist.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[4]
SCHEMA_PATH = ROOT / "schemas" / "conveyorbench-0.1.schema.json"
GOLDEN_DIR = ROOT / "scenarios" / "golden"

BUNDLE = json.loads(SCHEMA_PATH.read_text())


def _validator(entry: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{entry}", "$defs": BUNDLE["$defs"]})


SCENARIO_VALIDATOR = _validator("Scenario")
ACTION_VALIDATOR = _validator("Action")

SCENARIO_FILES = sorted(p for p in GOLDEN_DIR.glob("G-*.json") if not p.name.endswith(".expect.json"))
EXPECT_FILES = sorted(GOLDEN_DIR.glob("G-*.expect.json"))

TRANSFER_DETAILS = set(BUNDLE["$defs"]["TransferDetail"]["enum"])
VIOLATION_CODES = set(BUNDLE["$defs"]["ViolationCode"]["enum"])
ERROR_CODES = set(BUNDLE["$defs"]["ActionErrorCode"]["enum"])
COUNTER_KEYS = set(BUNDLE["$defs"]["Counters"]["required"])
OUTCOMES = {"ON_TIME", "LATE", "MISSORTED", "REFUSED"}
EXPECT_KEYS = {"scenario", "rules", "description", "script", "checkpoints"}
CHECKPOINT_SHAPES = [
    {"after_tick", "item", "at"},
    {"after_tick", "tx"},
    {"after_tick", "violation"},
    {"after_tick", "outcome"},
    {"after_tick", "feedback"},
    {"end", "counters"},
]
# Phase-1 canonical order (spec 03 section 3.2): ends, starts, truck updates, announcements, arrivals.
EVENT_CLASS = {
    "DIVERTER_STUCK_END": 0, "SEGMENT_FAULT_END": 0, "CHUTE_BLOCK_END": 0, "LOCKOUT_END": 0,
    "DIVERTER_STUCK_START": 1, "SEGMENT_FAULT_START": 1, "CHUTE_BLOCK_START": 1, "LOCKOUT_START": 1,
    "TRUCK_UPDATE": 2, "ANNOUNCE_MAINTENANCE": 3, "ARRIVAL": 4,
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _index(scenario: dict) -> dict:
    layout = scenario["layout"]
    nodes = {n["id"]: n for n in layout["nodes"]}
    segments = {s["id"]: s for s in layout["segments"]}
    zones = {z["id"] for z in layout["zones"]}
    dests = {d["id"]: d for d in scenario["destinations"]}
    chutes = {nid for nid, n in nodes.items() if n["kind"] == "CHUTE"}
    inducts = {nid for nid, n in nodes.items() if n["kind"] == "INDUCT"}
    items = {e["item"] for e in scenario["events"] if e["kind"] == "ARRIVAL"}
    return {
        "nodes": nodes, "segments": segments, "zones": zones, "dests": dests,
        "chutes": chutes, "inducts": inducts, "items": items,
    }


def test_at_least_fifteen_goldens_exist():
    assert len(SCENARIO_FILES) >= 15, [p.name for p in SCENARIO_FILES]
    assert len(EXPECT_FILES) == len(SCENARIO_FILES)


def test_golden_numbering_is_contiguous():
    numbers = sorted(int(p.name[2:5]) for p in SCENARIO_FILES)
    assert numbers == list(range(1, len(numbers) + 1))
    assert all(re.fullmatch(r"G-\d{3}-[a-z0-9-]+\.json", p.name) for p in SCENARIO_FILES)


@pytest.mark.parametrize("path", SCENARIO_FILES, ids=lambda p: p.name)
def test_scenario_validates_against_schema(path: Path):
    scenario = _load(path)
    errors = sorted(SCENARIO_VALIDATOR.iter_errors(scenario), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors[:10])


@pytest.mark.parametrize("path", SCENARIO_FILES, ids=lambda p: p.name)
def test_scenario_identity_and_provenance(path: Path):
    scenario = _load(path)
    assert scenario["id"] == path.stem
    assert scenario["provenance"]["split"] == "golden"
    assert scenario["provenance"]["generator"] == "golden"
    assert scenario["provenance"]["index"] == int(path.name[2:5])
    assert scenario["objectives"] == {
        "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
        "missort_max_per_mille": 5, "refused_max_per_mille": 10, "s1_max": 0,
    }


@pytest.mark.parametrize("path", SCENARIO_FILES, ids=lambda p: p.name)
def test_layout_grammar(path: Path):
    scenario = _load(path)
    ix = _index(scenario)
    nodes, segments = ix["nodes"], ix["segments"]

    # Rule 7: ids unique across nodes, segments, zones, destinations and events.
    all_ids = ([n["id"] for n in scenario["layout"]["nodes"]] + [s["id"] for s in scenario["layout"]["segments"]]
               + [z["id"] for z in scenario["layout"]["zones"]] + [d["id"] for d in scenario["destinations"]]
               + sorted({e["event"] for e in scenario["events"] if "event" in e}))
    assert len(all_ids) == len(set(all_ids)), "duplicate ids"

    # Rule 1: every segment has one producer and one consumer, and both sides agree.
    produced: dict[str, str] = {}
    consumed: dict[str, str] = {}
    for nid, n in nodes.items():
        outs = [n["out"]] if "out" in n else list(n.get("exits", []))
        ins = [n["in"]] if isinstance(n.get("in"), str) else list(n.get("in", []))
        for sid in outs:
            assert sid in segments, f"{nid} produces unknown segment {sid}"
            assert sid not in produced, f"segment {sid} has two producers"
            produced[sid] = nid
            assert segments[sid]["from"] == nid, f"segment {sid}.from disagrees with node {nid}"
        for sid in ins:
            assert sid in segments, f"{nid} consumes unknown segment {sid}"
            assert sid not in consumed, f"segment {sid} has two consumers"
            consumed[sid] = nid
            assert segments[sid]["to"] == nid, f"segment {sid}.to disagrees with node {nid}"
    assert set(produced) == set(segments) == set(consumed)
    for s in segments.values():
        assert s["zone"] in ix["zones"], f"segment {s['id']} has unknown zone"

    # Rule 2: node degrees (DIVERT exits distinct is enforced by the schema).
    for n in nodes.values():
        if n["kind"] == "DIVERT":
            assert 0 <= n["default_exit"] < len(n["exits"])

    # Rule 3: each destination has >= 1 chute and each chute serves exactly one destination.
    chute_owner: dict[str, str] = {}
    for d in scenario["destinations"]:
        for c in d["chutes"]:
            assert c in ix["chutes"], f"destination {d['id']} lists non-chute {c}"
            assert c not in chute_owner, f"chute {c} serves two destinations"
            chute_owner[c] = d["id"]
            assert nodes[c]["dest"] == d["id"]
    assert set(chute_owner) == ix["chutes"], "every chute must belong to a destination"

    # Rule 4: cycles only through a MERGE. Remove merges and demand a DAG.
    adj: dict[str, set[str]] = {nid: set() for nid in nodes}
    for s in segments.values():
        if nodes[s["from"]]["kind"] != "MERGE" and nodes[s["to"]]["kind"] != "MERGE":
            adj[s["from"]].add(s["to"])
    state: dict[str, int] = {}

    def dfs(u: str) -> None:
        state[u] = 1
        for v in sorted(adj[u]):
            assert state.get(v) != 1, f"cycle without a MERGE through {v}"
            if v not in state:
                dfs(v)
        state[u] = 2

    for nid in sorted(nodes):
        if nid not in state:
            dfs(nid)


@pytest.mark.parametrize("path", SCENARIO_FILES, ids=lambda p: p.name)
def test_event_rules(path: Path):
    scenario = _load(path)
    ix = _index(scenario)
    horizon = scenario["horizon"]
    events = scenario["events"]

    keys = [(e["t"], EVENT_CLASS[e["kind"]], e.get("item", 0)) for e in events]
    assert keys == sorted(keys), "events must be sorted by t then canonical order"
    assert all(e["t"] < horizon for e in events)

    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    for d in ix["dests"]:
        indices = sorted(k for (dd, k) in trucks if dd == d)
        assert indices == list(range(len(indices))), f"truck indices for {d} must be 0..n-1"
    assert all(t < horizon for t in trucks.values()), "golden trucks all depart within the horizon"

    seen_items: set[int] = set()
    stuck_open: dict[str, str] = {}
    open_events: dict[str, str] = {}
    for e in events:
        kind = e["kind"]
        if kind == "ARRIVAL":
            assert e["dock"] in ix["inducts"], e
            assert e["dest"] in ix["dests"], e
            assert (e["dest"], e["due_truck"]) in trucks, f"item {e['item']} booked on unknown truck"
            assert e["item"] not in seen_items
            assert not seen_items or e["item"] > max(seen_items), "item ids are assigned in arrival order"
            seen_items.add(e["item"])
        elif kind == "TRUCK_UPDATE":
            key = (e["dest"], e["index"])
            assert key in trucks
            assert e["departs_at"] > trucks[key], "truck updates only delay"
            assert e["departs_at"] < horizon, "truck updates never cross the horizon"
            trucks[key] = e["departs_at"]
            ticks = [trucks[(dd, k)] for (dd, k) in sorted(trucks) if dd == e["dest"]]
            assert ticks == sorted(ticks) and len(set(ticks)) == len(ticks), "departure order must be kept"
        elif kind == "ANNOUNCE_MAINTENANCE":
            assert all(s in ix["segments"] for s in e["segments"])
            assert e["t"] <= e["start"] < e["end"]
        elif kind.endswith("_START"):
            target = e.get("node") or e.get("seg") or e.get("chute") or e.get("segments")
            if kind == "DIVERTER_STUCK_START":
                assert ix["nodes"][e["node"]]["kind"] == "DIVERT"
                assert e["exit"] < len(ix["nodes"][e["node"]]["exits"])
                assert e["node"] not in stuck_open, "overlapping DIVERTER_STUCK on one node"
                stuck_open[e["node"]] = e["event"]
            elif kind == "SEGMENT_FAULT_START":
                assert e["seg"] in ix["segments"]
            elif kind == "CHUTE_BLOCK_START":
                assert e["chute"] in ix["chutes"]
            else:
                assert all(s in ix["segments"] for s in e["segments"])
            assert e["event"] not in open_events
            open_events[e["event"]] = json.dumps(target, sort_keys=True)
        elif kind.endswith("_END"):
            assert e["event"] in open_events, f"{e['event']} ends before it starts"
            target = e.get("node") or e.get("seg") or e.get("chute") or e.get("segments")
            assert open_events.pop(e["event"]) == json.dumps(target, sort_keys=True)
            if kind == "DIVERTER_STUCK_END":
                assert stuck_open.pop(e["node"]) == e["event"]
    assert not open_events, f"events never end: {sorted(open_events)}"


@pytest.mark.parametrize("path", EXPECT_FILES, ids=lambda p: p.name)
def test_expect_file(path: Path):
    expect = _load(path)
    assert set(expect) == EXPECT_KEYS, set(expect) ^ EXPECT_KEYS
    scenario_path = GOLDEN_DIR / expect["scenario"]
    assert scenario_path.exists(), f"expect references missing scenario {expect['scenario']}"
    assert path.name == scenario_path.stem + ".expect.json"
    assert isinstance(expect["rules"], list) and expect["rules"]
    assert isinstance(expect["description"], str) and expect["description"]
    scenario = _load(scenario_path)
    ix = _index(scenario)
    horizon = scenario["horizon"]
    items, segments = ix["items"], ix["segments"]

    # Script: tick keys are decimal strings < horizon; every action is a schema-valid Action.
    script = expect["script"]
    assert isinstance(script, dict)
    for key, actions in script.items():
        assert re.fullmatch(r"(0|[1-9][0-9]*)", key), f"bad tick key {key!r}"
        assert int(key) < horizon
        assert isinstance(actions, list) and actions
        for i, action in enumerate(actions):
            errors = list(ACTION_VALIDATOR.iter_errors(action))
            assert not errors, f"tick {key} action {i}: {errors[0].message}"

    checkpoints = expect["checkpoints"]
    assert isinstance(checkpoints, list) and checkpoints
    assert any("end" in c for c in checkpoints), "every golden ends with a counters checkpoint"
    for c in checkpoints:
        assert set(c) in CHECKPOINT_SHAPES, f"undocumented checkpoint keys {sorted(c)}"
        if "end" in c:
            assert c["end"] is True
            assert set(c["counters"]) == COUNTER_KEYS
            assert all(isinstance(v, int) and v >= 0 for v in c["counters"].values())
            continue
        t = c["after_tick"]
        assert isinstance(t, int) and 0 <= t < horizon, c
        if "item" in c:
            assert c["item"] in items, c
            at = c["at"]
            if "seg" in at:
                assert set(at) == {"seg", "slot"} and at["seg"] in segments, c
                assert 0 <= at["slot"] < segments[at["seg"]]["length"], c
            elif "queue" in at:
                assert set(at) == {"queue", "pos"} and at["queue"] in ix["inducts"], c
                assert 0 <= at["pos"] < ix["nodes"][at["queue"]]["queue_capacity"], c
            elif "bin" in at:
                assert set(at) == {"bin"} and at["bin"] in ix["chutes"], c
            else:
                assert at == {"gone": True}, c
        elif "tx" in c:
            item, src, dst, detail = c["tx"]
            assert item in items and dst in segments and detail in TRANSFER_DETAILS, c
            if detail == "INDUCT":
                assert src in ix["inducts"] and ix["nodes"][src]["out"] == dst, c
            else:
                assert src in segments and segments[src]["to"] == segments[dst]["from"], c
        elif "violation" in c:
            code, item, seg = c["violation"]
            assert code in VIOLATION_CODES and item in items and seg in segments, c
        elif "outcome" in c:
            item, outcome = c["outcome"]
            assert item in items and outcome in OUTCOMES, c
        else:
            index, code = c["feedback"]
            assert code in ERROR_CODES, c
            assert str(t) in script and 0 <= index < len(script[str(t)]), f"feedback for unscripted action {c}"


def test_every_scenario_has_an_expect_file():
    assert [p.name for p in EXPECT_FILES] == [p.stem + ".expect.json" for p in SCENARIO_FILES]
