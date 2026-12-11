"""Unit tests for the trivial_random and trivial_nearest known-bad controllers (toy SDK data, no engine)."""

import ast
import copy
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path

import conveyorbench
import pytest
from conveyorbench.sdk.submission import validate_submission
from conveyorbench.sdk.types import Observation, StaticInfo

KNOWNBAD = Path(__file__).resolve().parents[1] / "src" / "cb_eval" / "knownbad"
NAIVE = Path(conveyorbench.__file__).parent / "baselines" / "naive" / "controller.py"


def load(name, cls):
    return runpy.run_path(str(KNOWNBAD / name / "controller.py"))[cls]


# ---- toy data ---------------------------------------------------------------------------------


def node(id, kind, **extra):
    return {"id": id, "kind": kind, "xy": [0, 0], **extra}


def seg(id, src, dst, length, tags=(), zone="Z"):
    return {"id": id, "from": src, "to": dst, "length": length, "zone": zone, "tags": list(tags), "power": 1}


def static(nodes, segments, *, destinations=(), seed=123, budget=10000):
    return StaticInfo.from_wire(
        {
            "horizon": 100,
            "tick_seconds": 1,
            "controller_seed": seed,
            "layout": {"nodes": nodes, "segments": segments, "zones": [{"id": "Z", "name": "z", "tags": []}]},
            "destinations": [{"id": d, "chutes": chutes} for d, chutes in destinations],
            "trucks": [],
            "objectives": {
                "on_time_min_per_mille": {"EXPRESS": 1, "STANDARD": 1},
                "missort_max_per_mille": 1,
                "refused_max_per_mille": 1,
                "s1_max": 0,
            },
            "forecast": {
                "family": "f",
                "base_rate_per_dock_per_1000_ticks": {},
                "dest_mix_per_mille": {},
                "hazmat_per_mille": 0,
                "heavy_per_mille": 0,
                "express_per_mille": 0,
            },
            "limits": {
                "reset_ms": 1,
                "step_ms": 1,
                "episode_ms": 1,
                "max_actions_per_tick": budget,
                "memory_mb": 1,
            },
        }
    )


def decision(item, node_id, exits, dest="D_A", hazmat=False, weight="L"):
    return {
        "item": item,
        "node": node_id,
        "exits": list(exits),
        "pending": {"exit": 0, "source": "DEFAULT"},
        "_item": {
            "id": item,
            "at": {"seg": "s0", "slot": 0},
            "dest": dest,
            "prio": "STANDARD",
            "hazmat": hazmat,
            "weight": weight,
            "arrival": 0,
            "due_truck": 0,
            "due_tick": 50,
        },
    }


def observation(tick, decisions):
    return Observation.from_wire(
        {
            "tick": tick,
            "items": [d["_item"] for d in decisions],
            "decisions": [{k: v for k, v in d.items() if k != "_item"} for d in decisions],
            "segments": [],
            "nodes": [],
            "chutes": [],
            "queues": [],
            "trucks": [],
            "announcements": [],
            "feedback": [],
            "counters": {k: 0 for k in ("arrived", "on_time", "late", "missorted", "refused", "s1", "s2")},
        }
    )


def fan(exit_lengths, chute_dests=None):
    """DV1 whose exit e goes straight into chute C{e} after exit_lengths[e] slots."""
    count = len(exit_lengths)
    nodes = [
        node("IN1", "INDUCT"),
        node("DV1", "DIVERT", exits=[f"e{i}" for i in range(count)], default_exit=0),
    ]
    nodes += [node(f"C{i}", "CHUTE", dest=(chute_dests or {}).get(i, f"D{i}")) for i in range(count)]
    segments = [seg("s0", "IN1", "DV1", 1)] + [
        seg(f"e{i}", "DV1", f"C{i}", n) for i, n in enumerate(exit_lengths)
    ]
    return nodes, segments


def exits_of(actions):
    return {a["item"]: a["exit"] for a in actions}


# ---- submissions ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "entry"),
    [("trivial_random", "controller:RandomExit"), ("trivial_nearest", "controller:NearestChute")],
)
def test_submission_validates_and_entry_exists(name, entry):
    entries, manifest = validate_submission(KNOWNBAD / name)
    assert sorted(e.path for e in entries) == ["SUBMISSION.toml", "controller.py"]
    assert manifest["entry"] == entry and manifest["name"].endswith(name)
    assert hasattr(load(name, entry.split(":")[1]), "step")


@pytest.mark.parametrize(
    ("name", "imports", "info_fields"),
    [
        ("trivial_random", {"hashlib", "conveyorbench.sdk"}, {"controller_seed", "limits"}),
        ("trivial_nearest", {"heapq", "conveyorbench.sdk"}, {"layout", "limits"}),
    ],
)
def test_source_reads_only_allowed_modules_and_public_fields(name, imports, info_fields):
    """No clock, OS entropy, `random` import, scenario/generator code, forecast, trucks or announcements."""
    tree = ast.parse((KNOWNBAD / name / "controller.py").read_text())
    found = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            found |= {alias.name for alias in item.names}
        elif isinstance(item, ast.ImportFrom):
            found.add(item.module)
    assert found == imports
    attributes = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert {a for a in attributes if a in {"announcements", "forecast", "trucks", "items", "events"}} == set()
    assert info_fields <= attributes and {"tick", "decisions"} >= {
        a for a in attributes if a in {"tick", "decisions"}
    }


# ---- trivial_random ---------------------------------------------------------------------------


def crowd(count=48):
    return [decision(i, "DV1" if i % 2 else "DV2", [f"x{n}" for n in range(2 + i % 3)]) for i in range(count)]


def make_random(seed=123, budget=10000):
    controller = load("trivial_random", "RandomExit")()
    nodes, segments = fan([1, 1])
    controller.reset(static(nodes, segments, seed=seed, budget=budget))
    return controller


def test_random_repeats_for_same_seed_and_changes_for_another():
    obs = observation(7, crowd())
    first, second, other = make_random(5).step(obs), make_random(5).step(obs), make_random(6).step(obs)
    assert first == second
    assert exits_of(first) != exits_of(other)


def test_random_golden_values_pin_the_stream():
    """Hard-coded draws: a Python/stdlib change to seeding or random() would fail here, not silently."""
    draw = runpy.run_path(str(KNOWNBAD / "trivial_random" / "controller.py"))["draw"]
    assert [draw(123, 5, 7, "DV1", 4), draw(123, 6, 7, "DV1", 4), draw(9, 5, 7, "DV1", 4)] == GOLDEN
    assert [draw(1, t, 0, "N", 3) for t in range(8)] == GOLDEN_RUN


GOLDEN = [3, 3, 1]
GOLDEN_RUN = [1, 0, 1, 2, 1, 1, 2, 1]


def test_random_is_stateless_per_decision():
    controller = make_random()
    decisions = crowd()
    forward = exits_of(controller.step(observation(3, decisions)))
    assert exits_of(controller.step(observation(3, list(reversed(decisions))))) == forward
    assert exits_of(make_random().step(observation(3, decisions[10:12]))) == {k: forward[k] for k in (10, 11)}
    assert exits_of(controller.step(observation(3, decisions))) == forward  # no hidden stream state
    assert exits_of(controller.step(observation(4, decisions))) != forward  # a waiting parcel is re-drawn


def test_random_uses_only_exits_that_exist_and_covers_them():
    seen = {2: set(), 3: set(), 4: set()}
    for tick in range(40):
        decisions = [decision(i, "DV", [f"x{n}" for n in range(2 + i % 3)]) for i in range(30)]
        for action in make_random().step(observation(tick, decisions)):
            count = 2 + action["item"] % 3
            assert action["op"] == "route" and action["node"] == "DV"
            assert 0 <= action["exit"] < count
            seen[count].add(action["exit"])
    assert {n: sorted(v) for n, v in seen.items()} == {2: [0, 1], 3: [0, 1, 2], 4: [0, 1, 2, 3]}


def test_random_ignores_destination_class_and_safety():
    controller = make_random()
    plain = [decision(i, "DV1", ["a", "b", "c", "d"]) for i in range(20)]
    risky = [decision(i, "DV1", ["a", "b", "c", "d"], dest="D_Z", hazmat=True, weight="H") for i in range(20)]
    assert controller.step(observation(9, plain)) == controller.step(observation(9, risky))


def test_random_ignores_exits_with_no_choice_and_obeys_budget():
    controller = make_random(budget=3)
    decisions = [decision(i, "DV1", ["a", "b"]) for i in range(10)]
    actions = controller.step(observation(1, decisions))
    assert [a["item"] for a in actions] == [0, 1, 2]
    assert make_random(budget=0).step(observation(1, decisions)) == []
    assert make_random(budget=-5).step(observation(1, decisions)) == []
    assert make_random().step(observation(1, [decision(0, "DV1", [])])) == []
    assert make_random().step(observation(1, [])) == []
    # Truncated draws are identical to the untruncated ones for the survivors.
    full = make_random().step(observation(1, decisions))
    assert actions == full[:3]


def test_random_needs_no_clock_or_os_entropy(monkeypatch):
    controller = make_random()
    expected = controller.step(observation(2, crowd()))

    def forbidden(*args, **kwargs):
        raise AssertionError("clock or OS entropy used")

    for module, attribute in ((time, "time"), (time, "monotonic"), (time, "perf_counter"), (os, "urandom")):
        monkeypatch.setattr(module, attribute, forbidden)
    assert make_random().step(observation(2, crowd())) == expected


# ---- trivial_nearest --------------------------------------------------------------------------


def make_nearest(nodes, segments, budget=10000, destinations=()):
    controller = load("trivial_nearest", "NearestChute")()
    controller.reset(static(nodes, segments, budget=budget, destinations=destinations))
    return controller


def test_nearest_picks_shortest_total_slots_to_any_chute():
    nodes, segments = fan([5, 2, 9])
    controller = make_nearest(nodes, segments)
    (action,) = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1", "e2"])]))
    assert action == {"op": "route", "item": 1, "node": "DV1", "exit": 1}


def test_nearest_sums_the_whole_path_not_the_first_segment():
    nodes = [
        node("DV1", "DIVERT", exits=["a", "b"], default_exit=0),
        node("P1", "PASS"),
        node("C_FAR", "CHUTE", dest="D_A"),
        node("C_NEAR", "CHUTE", dest="D_B"),
    ]
    segments = [
        seg("a", "DV1", "P1", 1),
        seg("p", "P1", "C_FAR", 10),
        seg("b", "DV1", "C_NEAR", 4),
    ]
    (action,) = make_nearest(nodes, segments).step(observation(0, [decision(1, "DV1", ["a", "b"])]))
    assert action["exit"] == 1  # 4 slots beats 1 + 10


def test_nearest_is_not_the_naive_nearest_of_own_destination():
    # DV1 exit 0 reaches C0 (D0) in 1 slot; exit 1 reaches C1 (D1) in 3 slots.
    nodes, segments = fan([1, 3])
    destinations = [("D0", ["C0"]), ("D1", ["C1"])]
    info = static(nodes, segments, destinations=destinations)
    naive = runpy.run_path(str(NAIVE))["build_tables"](info)
    assert naive["DV1"] == {"D0": 0, "D1": 1}  # the naive baseline sends each parcel to its own destination
    controller = make_nearest(nodes, segments, destinations=destinations)
    for dest in ("D0", "D1"):
        (action,) = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1"], dest=dest)]))
        assert action["exit"] == 0  # both go to the 1-slot chute, so D1 parcels are misrouted


def test_nearest_ignores_class_tags_and_safety_state():
    nodes, segments = fan([1, 3])
    segments[1]["tags"] = ["no_hazmat", "light_duty"]  # the near exit is unsafe for hazmat / heavy
    controller = make_nearest(nodes, segments)
    safe = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1"])]))
    unsafe = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1"], hazmat=True, weight="H")]))
    assert safe == unsafe == [{"op": "route", "item": 1, "node": "DV1", "exit": 0}]


def test_nearest_ties_go_to_the_lowest_exit_index():
    nodes, segments = fan([4, 4, 4])
    controller = make_nearest(nodes, segments)
    (action,) = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1", "e2"])]))
    assert action["exit"] == 0
    (action,) = controller.step(
        observation(0, [decision(1, "DV1", ["e2", "e1", "e0"])])
    )  # order is the index
    assert action["exit"] == 0
    nodes, segments = fan([6, 3, 3])
    (action,) = make_nearest(nodes, segments).step(observation(0, [decision(1, "DV1", ["e0", "e1", "e2"])]))
    assert action["exit"] == 1


def test_nearest_follows_the_loop_and_avoids_unreachable_exits():
    # M1 -s2(2)-> DV1; DV1 exits [loop s3(1)->M1, s4(3)->C_A]; plus a dead-end and a pure cycle.
    nodes = [
        node("M1", "MERGE"),
        node("DV1", "DIVERT", exits=["s3", "s4"], default_exit=0),
        node("C_A", "CHUTE", dest="D_A"),
        node("DV2", "DIVERT", exits=["d0", "d1"], default_exit=0),
        node("DEAD", "PASS"),
        node("CYC1", "PASS"),
        node("CYC2", "PASS"),
    ]
    segments = [
        seg("s2", "M1", "DV1", 2),
        seg("s3", "DV1", "M1", 1),
        seg("s4", "DV1", "C_A", 3),
        seg("d0", "DV2", "DEAD", 1),
        seg("d1", "DV2", "DV1", 8),
        seg("c1", "CYC1", "CYC2", 1),
        seg("c2", "CYC2", "CYC1", 1),
    ]
    controller = make_nearest(nodes, segments)
    assert controller.dist == {"C_A": 0, "DV1": 3, "M1": 5, "DV2": 11}  # loop settles; cycle/dead end absent
    actions = controller.step(
        observation(0, [decision(1, "DV1", ["s3", "s4"]), decision(2, "DV2", ["d0", "d1"])])
    )
    assert exits_of(actions) == {1: 1, 2: 1}  # direct beats looping (6 vs 3); reachable beats the dead end


def test_nearest_distance_is_directed():
    # Undirected, DEAD0 is 2 slots from C_A through Z; directed it cannot get there at all.
    nodes = [
        node("DV1", "DIVERT", exits=["e0", "e1"], default_exit=0),
        node("DEAD0", "PASS"),
        node("Z", "PASS"),
        node("C_A", "CHUTE", dest="D_A"),
    ]
    segments = [
        seg("e0", "DV1", "DEAD0", 1),
        seg("zin", "Z", "DEAD0", 1),
        seg("zout", "Z", "C_A", 1),
        seg("e1", "DV1", "C_A", 9),
    ]
    controller = make_nearest(nodes, segments)
    assert "DEAD0" not in controller.dist
    (action,) = controller.step(observation(0, [decision(1, "DV1", ["e0", "e1"])]))
    assert action["exit"] == 1


def test_nearest_disconnected_diverter_sends_no_action():
    nodes = [node("DV1", "DIVERT", exits=["a", "b"], default_exit=1), node("X", "PASS"), node("Y", "PASS")]
    segments = [seg("a", "DV1", "X", 1), seg("b", "DV1", "Y", 1), seg("xy", "X", "Y", 1)]
    controller = make_nearest(nodes, segments)  # no chute at all
    assert controller.dist == {}
    assert controller.step(observation(0, [decision(1, "DV1", ["a", "b"])])) == []


def test_nearest_obeys_budget_and_unknown_exits():
    nodes, segments = fan([1, 2])
    decisions = [decision(i, "DV1", ["e0", "e1"]) for i in range(6)]
    assert [a["item"] for a in make_nearest(nodes, segments, budget=2).step(observation(0, decisions))] == [
        0,
        1,
    ]
    assert make_nearest(nodes, segments, budget=0).step(observation(0, decisions)) == []
    assert make_nearest(nodes, segments).step(observation(0, [decision(1, "DV1", ["nope"])])) == []
    # Undecidable decisions do not consume budget: the next routable one is still sent.
    mixed = [decision(0, "DV1", ["nope"]), decision(1, "DV1", ["e0", "e1"])]
    assert exits_of(make_nearest(nodes, segments, budget=1).step(observation(0, mixed))) == {1: 0}


def test_nearest_uses_public_static_layout_only():
    nodes, segments = fan([1, 2])
    controller = make_nearest(nodes, segments)
    before = observation(0, [decision(1, "DV1", ["e0", "e1"])])
    after = observation(55, [decision(1, "DV1", ["e0", "e1"])])  # later tick, same public layout
    assert controller.step(before) == controller.step(after)


# ---- both ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "cls"), [("trivial_random", "RandomExit"), ("trivial_nearest", "NearestChute")]
)
def test_inputs_are_not_mutated_and_actions_are_plain_json(name, cls):
    nodes, segments = fan([3, 1, 2])
    info = static(nodes, segments, seed=77)
    obs = observation(4, [decision(i, "DV1", ["e0", "e1", "e2"]) for i in range(5)])
    info_before, obs_before = copy.deepcopy(info.to_wire()), copy.deepcopy(obs.to_wire())
    controller = load(name, cls)()
    controller.reset(info)
    actions = controller.step(obs)
    assert info.to_wire() == info_before and obs.to_wire() == obs_before
    assert actions and all(set(a) == {"op", "item", "node", "exit"} for a in actions)
    assert all(type(a["exit"]) is int and type(a["item"]) is int for a in actions)
    assert json.loads(json.dumps(actions)) == actions


_SCRIPT = """
import json, sys, runpy
sys.path[:0] = json.loads(sys.argv[1])
sys.path.insert(0, sys.argv[2])
from test_knownbad_trivial import *  # noqa
nodes, segments = fan([5, 2, 9, 2])
ds = [decision(i, "DV1", ["e0", "e1", "e2", "e3"]) for i in range(40)]
out = {}
for name, cls in (("trivial_random", "RandomExit"), ("trivial_nearest", "NearestChute")):
    c = load(name, cls)()
    c.reset(static(nodes, segments, seed=424242))
    out[name] = [c.step(observation(t, ds)) for t in range(5)]
print(json.dumps(out, sort_keys=True))
"""


def test_output_is_identical_across_hash_seeds():
    results = set()
    for hashseed in ("0", "1", "12345", "random"):
        env = {**os.environ, "PYTHONHASHSEED": hashseed}
        done = subprocess.run(
            [sys.executable, "-c", _SCRIPT, json.dumps(sys.path), str(Path(__file__).parent)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr[-800:]
        results.add(done.stdout)
    assert len(results) == 1
