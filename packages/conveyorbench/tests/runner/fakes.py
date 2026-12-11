from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar


@dataclass
class FakeScenario:
    ticks: int = 2
    sha256: str = "0" * 64


def static_info(limits: dict) -> dict:
    return {
        "horizon": 2,
        "tick_seconds": 1,
        "controller_seed": 1,
        "layout": {
            "nodes": [
                {"id": "IN1", "kind": "INDUCT", "out": "s1", "queue_capacity": 4, "xy": [0, 0]},
                {"id": "C1", "kind": "CHUTE", "in": "s1", "capacity": 4, "dest": "D1", "xy": [1, 0]},
            ],
            "segments": [
                {"id": "s1", "from": "IN1", "to": "C1", "length": 1, "zone": "Z1", "tags": [], "power": 1}
            ],
            "zones": [{"id": "Z1", "name": "floor", "tags": []}],
        },
        "destinations": [{"id": "D1", "chutes": ["C1"]}],
        "trucks": [{"dest": "D1", "index": 0, "departs_at": 1}],
        "objectives": {
            "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
            "missort_max_per_mille": 5,
            "refused_max_per_mille": 10,
            "s1_max": 0,
        },
        "forecast": {
            "family": "NOMINAL",
            "base_rate_per_dock_per_1000_ticks": {"IN1": 0},
            "dest_mix_per_mille": {"D1": 1000},
            "hazmat_per_mille": 0,
            "heavy_per_mille": 0,
            "express_per_mille": 0,
        },
        "limits": limits,
    }


def observation(tick: int) -> dict:
    return {
        "tick": tick,
        "items": [],
        "decisions": [],
        "segments": [],
        "nodes": [],
        "chutes": [{"id": "C1", "fill": 0, "capacity": 4, "status": "OK"}],
        "queues": [{"dock": "IN1", "len": 0, "capacity": 4}],
        "trucks": [{"dest": "D1", "index": 0, "departs_at": 1}],
        "announcements": [],
        "feedback": [],
        "counters": {"arrived": 0, "on_time": 0, "late": 0, "missorted": 0, "refused": 0, "s1": 0, "s2": 0},
    }


class FakeEngine:
    instances: ClassVar[list[FakeEngine]] = []

    def __init__(self, scenario, *, controller_seed, limits=None, replay=None, controller_name="anonymous"):
        self.scenario = scenario
        self.controller_seed = controller_seed
        self.limits = {
            "reset_ms": 30000,
            "step_ms": 30000,
            "episode_ms": 120000,
            "max_actions_per_tick": 100,
            "memory_mb": 1024,
            **(limits or {}),
        }
        self.replay = replay
        self.controller_name = controller_name
        self.tick = 0
        self.done = False
        self.status = "OK"
        self.actions: list[list] = []
        type(self).instances.append(self)

    def static_info(self) -> dict:
        value = static_info(self.limits)
        value["controller_seed"] = self.controller_seed
        value["horizon"] = self.scenario.ticks
        return value

    def reset(self) -> dict:
        return observation(0)

    def step(self, actions: list) -> dict | None:
        self.actions.append(actions)
        if self.tick + 1 >= self.scenario.ticks:
            self.done = True
            self.tick = self.scenario.ticks
            return None
        self.tick += 1
        return observation(self.tick)

    def abort(self, status: str) -> None:
        self.status = status
        self.done = True

    def summary(self) -> dict:
        return {"status": self.status, "ticks": self.tick, "fingerprint": "f" * 64, "counts": {}}


def load_fake_scenario(src) -> FakeScenario:
    if isinstance(src, FakeScenario):
        return src
    if isinstance(src, dict):
        return FakeScenario(ticks=src.get("ticks", 2), sha256=src.get("sha256", "0" * 64))
    raise TypeError(src)
