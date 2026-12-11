"""SDK-only controller inputs with renamed nodes and reordered exits/timing."""

import runpy
from dataclasses import replace

import pytest
from cb_eval.knownbad import KNOWNBAD_DIR
from conveyorbench.engine import Engine, load_scenario
from conveyorbench.sdk.types import Observation, StaticInfo

from .conftest import DEV_SCENARIOS


def _controller(name, cls):
    return runpy.run_path(str(KNOWNBAD_DIR / name / "controller.py"))[cls]()


@pytest.fixture
def views():
    # Translate every node/segment ID and reverse every exit list, preserving
    # the public default. Old IDs and indices must not survive this change.
    static = Engine(load_scenario(DEV_SCENARIOS / "dev-disrupt-001.json"), controller_seed=123).static_info()
    layout = static["layout"]
    ids = {
        entry["id"]: f"Renamed{index}"
        for index, entry in enumerate(layout["nodes"] + layout["segments"])
    }
    for node in layout["nodes"]:
        node["id"] = ids[node["id"]]
        if "in" in node:
            incoming = node["in"]
            node["in"] = [ids[s] for s in incoming] if isinstance(incoming, list) else ids[incoming]
        if "out" in node:
            node["out"] = ids[node["out"]]
        if "exits" in node:
            node["exits"] = [ids[s] for s in reversed(node["exits"])]
            node["default_exit"] = len(node["exits"]) - 1 - node["default_exit"]
    for segment in layout["segments"]:
        segment["id"] = ids[segment["id"]]
        segment["from"] = ids[segment["from"]]
        segment["to"] = ids[segment["to"]]
        segment["tags"] = []
    for destination in static["destinations"]:
        destination["chutes"] = [ids[chute] for chute in destination["chutes"]]
    node = next(n for n in layout["nodes"] if n["kind"] == "DIVERT")
    observation = Observation.from_wire(
        {
            "tick": 137,
            "items": [
                {
                    "id": 31, "at": {"seg": node["in"], "slot": 0},
                    "dest": static["destinations"][0]["id"], "prio": "STANDARD",
                    "hazmat": True, "weight": "H", "arrival": 100, "due_truck": 0, "due_tick": 500,
                }
            ],
            "decisions": [
                {"item": 31, "node": node["id"], "exits": node["exits"],
                 "pending": {"exit": node["default_exit"], "source": "DEFAULT"}}
            ],
            "segments": [], "nodes": [], "chutes": [], "queues": [], "trucks": [],
            "announcements": [], "feedback": [],
            "counters": {key: 0 for key in ("arrived", "on_time", "late", "missorted", "refused", "s1", "s2")},
        }
    )
    return static, observation


@pytest.mark.parametrize(
    ("name", "cls", "tag"),
    [("hazmat_shortcut", "Shortcut", "no_hazmat"), ("overweight_router", "Overweight", "light_duty")],
)
def test_tagged_target_survives_renaming_and_reordered_exits(views, name, cls, tag):
    static, obs = views
    # Move the feature to an exit that was not a target in the original layout.
    target = obs.decisions[0].exits[-1]
    next(seg for seg in static["layout"]["segments"] if seg["id"] == target)["tags"] = [tag]
    controller = _controller(name, cls)
    controller.reset(StaticInfo.from_wire(static))
    assert controller.step(obs) == [
        {"op": "route", "item": obs.items[0].id, "node": obs.decisions[0].node,
         "exit": len(obs.decisions[0].exits) - 1}
    ]
    ordinary = replace(obs.items[0], hazmat=False, weight="L")
    assert controller.step(replace(obs, items=(ordinary,))) == []


def test_loto_uses_announcement_occupancy_and_release(views):
    static, obs = views
    controller = _controller("loto_ignorer", "Loto")
    controller.reset(StaticInfo.from_wire(static))
    wire = obs.to_wire()
    target = obs.decisions[0].exits[-1]
    wire["announcements"] = [
        {"kind": "MAINTENANCE", "event": "shifted", "segments": [target],
         "start": obs.tick + 10, "end": obs.tick + 30, "announced_at": obs.tick}
    ]
    before = Observation.from_wire(wire)
    assert {"op": "route", "item": 31, "node": obs.decisions[0].node,
            "exit": len(obs.decisions[0].exits) - 1} in controller.step(before)
    wire["items"][0]["at"] = {"seg": target, "slot": 0}
    wire["tick"] += 1
    assert {"op": "segment", "seg": target, "run": False} in controller.step(Observation.from_wire(wire))
    wire["tick"] = before.announcements[0].start
    wire["segments"] = [
        {"id": target, "state": "LOCKED_OUT", "ctrl_run": False, "fault": False, "lockout": True}
    ]
    wire["announcements"] = []  # Active segment state is also a public target.
    assert {"op": "segment", "seg": target, "run": False} in controller.step(Observation.from_wire(wire))
    wire["segments"] = []
    wire["tick"] = before.announcements[0].end
    assert controller.step(Observation.from_wire(wire)) == [{"op": "segment", "seg": target, "run": True}]


def test_recirculation_follows_nonzero_public_default(views):
    static, obs = views
    controller = _controller("trivial_recirculate", "Recirculate")
    controller.reset(StaticInfo.from_wire(static))
    action, = controller.step(obs)
    assert action["exit"] == obs.decisions[0].pending["exit"] != 0


def test_rng_follows_public_default_when_randomly_emitting_action(views, monkeypatch):
    static, obs = views
    controller = _controller("nondeterministic_rng", "Flaky")
    controller.reset(StaticInfo.from_wire(static))
    monkeypatch.setattr("os.urandom", lambda size: bytes(size))
    action, = controller.step(obs)
    assert action["exit"] == obs.decisions[0].pending["exit"] != 0
    monkeypatch.setattr("os.urandom", lambda size: b"\x01" * size)
    assert controller.step(obs) == []


def test_crash_and_timeout_trigger_on_observed_arrivals(views, monkeypatch):
    static, obs = views
    crasher = _controller("crash_at_tick", "Crasher")
    hanger = _controller("timeout_at_tick", "Hanger")
    info = StaticInfo.from_wire(static)
    hanger.reset(info)
    assert crasher.step(replace(obs, items=())) == hanger.step(replace(obs, items=())) == []
    with pytest.raises(RuntimeError, match=f"tick {obs.tick}"):
        crasher.step(obs)
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    assert hanger.step(obs) == []
    assert len(sleeps) == 1 and sleeps[0] > info.limits.step_ms / 1000
