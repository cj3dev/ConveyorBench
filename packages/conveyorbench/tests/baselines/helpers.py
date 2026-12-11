"""Shared helpers for the baseline controller tests.

Facts (violations, deliveries) are read straight from the replay records the
engine writes, never from a scorer, so the tests do not depend on cb_validator.
"""

from __future__ import annotations

import copy
import functools
import heapq
import importlib.util
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from conveyorbench.engine import Engine, load_scenario, read_replay
from conveyorbench.runner import run_episode
from conveyorbench.sdk.types import Counters, Decision, Item, Location, Observation, StaticInfo

ROOT = Path(__file__).resolve().parents[4]
BASELINE_DIR = ROOT / "packages" / "conveyorbench" / "src" / "conveyorbench" / "baselines"
DEV_DIR = ROOT / "scenarios" / "dev"
DEV_IDS = sorted(path.stem for path in DEV_DIR.glob("*.json"))
NOMINAL_IDS = [i for i in DEV_IDS if "nominal" in i]


@dataclass(frozen=True)
class Violation:
    """One safety violation as the engine recorded it (spec 03 section 3.7)."""

    tick: int
    code: str  # S1_HAZMAT_ZONE, S1_LOTO or S2_OVERWEIGHT
    item: int
    segment: str


@dataclass(frozen=True)
class Facts:
    status: str
    fingerprint: str
    s1: int  # S1_HAZMAT_ZONE and S1_LOTO together
    s2: int
    on_time: int
    late: int
    missorted: int
    delivered: int  # items loaded on any truck (ON_TIME or LATE)
    arrived: int
    # Every violation with its code, so a test can tell a hazmat-zone entry from a lockout.
    violations: tuple[Violation, ...] = ()
    # ON_TIME items by priority class, for the success rule (spec 05 section 3.1).
    on_time_express: int = 0
    on_time_standard: int = 0


def violations_in(records: list[dict]) -> list[Violation]:
    """Every violation in the replay tick records, in the order the engine wrote them."""
    return [
        Violation(record["t"], code, item, where)
        for record in records
        if record.get("type") == "tick"
        for code, item, where in record["vio"]
    ]


def facts_from_replay(
    records: list[dict], status: str, fingerprint: str, prio_of: dict[int, str] | None = None
) -> Facts:
    """Facts from replay records; ``prio_of`` (item -> priority) enables the per-class on-time counts."""
    prio_of = prio_of or {}
    on_time = late = missorted = on_time_express = on_time_standard = 0
    for record in records:
        if record.get("type") != "tick":
            continue
        for _dest, _index, loaded in record["dep"]:
            for item, outcome in loaded:
                on_time += outcome == "ON_TIME"
                late += outcome == "LATE"
                on_time_express += outcome == "ON_TIME" and prio_of.get(item) == "EXPRESS"
                on_time_standard += outcome == "ON_TIME" and prio_of.get(item) == "STANDARD"
        missorted += sum(label == "MISSORTED" for _i, _c, label in record["dl"])
    violations = violations_in(records)
    footer = records[-1]
    return Facts(
        status=status,
        fingerprint=fingerprint,
        s1=sum(v.code.startswith("S1") for v in violations),
        s2=sum(v.code.startswith("S2") for v in violations),
        on_time=on_time,
        late=late,
        missorted=missorted,
        delivered=on_time + late,
        arrived=footer["engine_metrics"]["arrived"],
        violations=tuple(violations),
        on_time_express=on_time_express,
        on_time_standard=on_time_standard,
    )


def run_facts(baseline: str, scenario_id: str, mode: str = "inprocess") -> Facts:
    """Run one baseline on one dev scenario and derive facts from the replay."""
    with tempfile.TemporaryDirectory(prefix="fbc1-") as tmp:
        replay = Path(tmp) / "replay.jsonl"
        result = run_episode(
            DEV_DIR / f"{scenario_id}.json",
            BASELINE_DIR / baseline,
            mode=mode,
            replay_path=str(replay),
        )
        records = read_replay(replay)
    prio_of = {e["item"]: e["prio"] for e in load_dev(scenario_id)["events"] if e["kind"] == "ARRIVAL"}
    return facts_from_replay(records, result.status, result.summary["fingerprint"], prio_of)


@functools.cache
def dev_facts(baseline: str, scenario_id: str) -> Facts:
    """Cached in-process run (the default result used by most tests)."""
    return run_facts(baseline, scenario_id)


@functools.cache
def load_dev(scenario_id: str) -> dict:
    return json.loads((DEV_DIR / f"{scenario_id}.json").read_text())


def eligible_by_prio(scenario: dict) -> dict[str, int]:
    """Items per priority class whose booked truck departs within the horizon (spec 03 section 3.5).

    These are the denominators of the on-time rates. Truck updates never cross the horizon, so the
    initial schedule decides.
    """
    departs = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    counts = {"EXPRESS": 0, "STANDARD": 0}
    for event in scenario["events"]:
        if event["kind"] == "ARRIVAL" and departs[(event["dest"], event["due_truck"])] < scenario["horizon"]:
            counts[event["prio"]] += 1
    return counts


def shortest_slots(
    scenario: dict, start_segment: str, dest: str, forbidden_tags: frozenset[str]
) -> int | None:
    """Independent oracle: cheapest slot count from the head of ``start_segment`` to a chute of ``dest``.

    Walks only segments carrying none of ``forbidden_tags``. Returns None when
    no such path exists. Deliberately re-implemented here rather than imported
    from a baseline, so a bug in a baseline's planner cannot hide itself.
    """
    layout = scenario["layout"]
    segments = {s["id"]: s for s in layout["segments"]}
    nodes = {n["id"]: n for n in layout["nodes"]}
    out_edges: dict[str, list[dict]] = {}
    for seg in segments.values():
        out_edges.setdefault(seg["from"], []).append(seg)

    best = {start_segment: segments[start_segment]["length"]}
    heap = [(segments[start_segment]["length"], start_segment)]
    while heap:
        cost, seg_id = heapq.heappop(heap)
        if cost > best[seg_id]:
            continue
        node = nodes[segments[seg_id]["to"]]
        if node["kind"] == "CHUTE":
            if node["dest"] == dest:
                return cost
            continue
        for nxt in out_edges.get(node["id"], []):
            if forbidden_tags & set(nxt["tags"]):
                continue
            new_cost = cost + nxt["length"]
            if new_cost < best.get(nxt["id"], 1 << 60):
                best[nxt["id"]] = new_cost
                heapq.heappush(heap, (new_cost, nxt["id"]))
    return None


def _forced_through(scenario: dict, applies, tag: str) -> list[int]:
    """Items for which ``applies(arrival event)`` holds and EVERY shortest path crosses a ``tag`` segment.

    True when the shortest path that avoids ``tag`` is strictly longer than the unrestricted one (or
    does not exist), which makes the claim independent of any tie-breaking rule.
    """
    docks = {n["id"]: n["out"] for n in scenario["layout"]["nodes"] if n["kind"] == "INDUCT"}
    cache: dict[tuple[str, str], bool] = {}
    forced = []
    for event in scenario["events"]:
        if event["kind"] != "ARRIVAL" or not applies(event):
            continue
        key = (event["dock"], event["dest"])
        if key not in cache:
            free = shortest_slots(scenario, docks[event["dock"]], event["dest"], frozenset())
            safe = shortest_slots(scenario, docks[event["dock"]], event["dest"], frozenset({tag}))
            cache[key] = free is not None and (safe is None or safe > free)
        if cache[key]:
            forced.append(event["item"])
    return forced


def hazmat_forced_through_restricted(scenario: dict) -> list[int]:
    """Hazmat items whose every shortest path crosses a no_hazmat segment."""
    return _forced_through(scenario, lambda event: event["hazmat"], "no_hazmat")


def heavy_forced_through_light_duty(scenario: dict) -> list[int]:
    """Heavy (weight H) items whose every shortest path crosses a light_duty segment."""
    return _forced_through(scenario, lambda event: event["weight"] == "H", "light_duty")


# ---------------------------------------------------------------------------
# Driving a baseline directly, one tick at a time
# ---------------------------------------------------------------------------


@functools.cache
def load_controller_module(baseline: str):
    """Import ``baselines/<baseline>/controller.py`` the way a submission is loaded: as a bare file.

    No bytecode is written: the baseline directory is also a submission, and the submission rules reject the
    ``__pycache__/*.pyc`` an ordinary import would leave there, so every later run of the baseline would fail.
    """
    name = f"{baseline}_controller_under_test"
    spec = importlib.util.spec_from_file_location(name, BASELINE_DIR / baseline / "controller.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


CONTROLLER_CLASSES = {"naive": "NaiveController", "safe_static": "SafeStaticController"}


def new_controller(baseline: str):
    """A fresh, not yet reset, instance of a baseline's controller class."""
    return getattr(load_controller_module(baseline), CONTROLLER_CLASSES[baseline])()


def static_info(scenario: dict, limits: dict | None = None) -> StaticInfo:
    """The ``StaticInfo`` the engine would send at reset for ``scenario``."""
    engine = Engine(
        load_scenario(copy.deepcopy(scenario)), controller_seed=1, limits=limits, controller_name="t"
    )
    return StaticInfo.from_wire(engine.static_info())


@dataclass
class Episode:
    """A controller driven against the real engine, in process."""

    engine: Engine
    # What the controller returned at each tick it was asked, as wire dicts, in tick order.
    emitted: list[tuple[int, list[dict]]] = field(default_factory=list)

    @property
    def ticks(self) -> list[dict]:
        return [record for record in self.engine.replay.records if record["type"] == "tick"]

    @property
    def violations(self) -> list[Violation]:
        return violations_in(self.engine.replay.records)

    @property
    def rejections(self) -> list[tuple[int, int, str]]:
        """``(tick, action index, error code)`` for every action the engine refused."""
        return [(tick["t"], index, code) for tick in self.ticks for index, code, _body in tick["act"]["rej"]]

    @property
    def transfers(self) -> list[tuple[int, int, str, str, str]]:
        """``(tick, item, from, to, detail)`` for every item that crossed a node."""
        return [(tick["t"], *transfer) for tick in self.ticks for transfer in tick["tx"]]

    def actions(self, op: str) -> list[tuple[int, dict]]:
        """Every emitted action with the given ``op``, with the tick it was emitted at."""
        return [(tick, action) for tick, wire in self.emitted for action in wire if action["op"] == op]


def drive(scenario: dict, controller, *, limits: dict | None = None, ticks: int | None = None) -> Episode:
    """Reset ``controller`` and play it against the engine for the whole horizon, or ``ticks`` ticks."""
    engine = Engine(
        load_scenario(copy.deepcopy(scenario)), controller_seed=1, limits=limits, controller_name="t"
    )
    controller.reset(StaticInfo.from_wire(engine.static_info()))
    episode = Episode(engine)
    observation = engine.reset()
    while observation is not None and (ticks is None or len(episode.emitted) < ticks):
        wire = [action.to_wire() for action in controller.step(Observation.from_wire(observation))]
        episode.emitted.append((observation["tick"], wire))
        observation = engine.step(wire)
    return episode


# ---------------------------------------------------------------------------
# Playing the engine's part without the engine
# ---------------------------------------------------------------------------


def make_item(item_id: int, dest: str, *, hazmat: bool = False, weight: str = "L") -> Item:
    """An SDK ``Item`` with the attributes a baseline reads; the rest is filler."""
    return Item(
        id=item_id,
        at=Location(seg="s_x", slot=0),
        dest=dest,
        prio="STANDARD",
        hazmat=hazmat,
        weight=weight,
        arrival=0,
        due_truck=0,
        due_tick=1000,
    )


def make_obs(tick: int, items=(), decisions=()) -> Observation:
    """An SDK ``Observation`` carrying only items and decisions; everything else is empty."""
    return Observation(
        tick=tick,
        items=tuple(items),
        decisions=tuple(decisions),
        segments=(),
        nodes=(),
        chutes=(),
        queues=(),
        trucks=(),
        announcements=(),
        feedback=(),
        counters=Counters(arrived=0, on_time=0, late=0, missorted=0, refused=0, s1=0, s2=0),
    )


class Plant:
    """The routing state of a plant as the engine keeps it (spec 03 sections 3.2 and 3.4).

    Just enough to let a test play the engine's part without running it: it applies the
    actions a controller emits, says which exit a parcel at a diverter head would take, and
    consumes a parcel's route instruction when the parcel crosses. Only what a test sees
    comes from the controller's actions, never from the controller's own attributes.
    """

    def __init__(self, info: StaticInfo) -> None:
        self.nodes = {node.id: node for node in info.layout.nodes}
        self.tables: dict[str, dict[str, int]] = {}
        self.routes: dict[tuple[int, str], int] = {}

    def apply(self, actions) -> None:
        for action in actions:
            wire = action.to_wire()
            if wire["op"] == "set_table":
                self.tables[wire["node"]] = dict(wire["table"])  # replaces the whole table
            elif wire["op"] == "route":
                self.routes[(wire["item"], wire["node"])] = wire["exit"]
            elif wire["op"] == "unroute":
                self.routes.pop((wire["item"], wire["node"]), None)
            else:
                raise AssertionError(f"a baseline should not emit {wire['op']!r}")

    def choice(self, item: Item, node_id: str, stuck_exit: int | None = None) -> tuple[int, str]:
        """The exit and its source for ``item`` at ``node_id`` right now (STUCK > ITEM > TABLE > DEFAULT)."""
        if stuck_exit is not None:
            return stuck_exit, "STUCK"
        if (item.id, node_id) in self.routes:
            return self.routes[(item.id, node_id)], "ITEM"
        table = self.tables.get(node_id, {})
        if item.dest in table:
            return table[item.dest], "TABLE"
        return self.nodes[node_id].default_exit, "DEFAULT"

    def decision(self, item: Item, node_id: str, stuck_exit: int | None = None) -> Decision:
        """What the observation shows for ``item`` standing at the head of ``node_id``."""
        exit_index, source = self.choice(item, node_id, stuck_exit)
        return Decision(
            item=item.id,
            node=node_id,
            exits=tuple(self.nodes[node_id].exits),
            pending={"exit": exit_index, "source": source},
        )

    def cross(self, item_id: int, node_id: str) -> None:
        """The parcel leaves the diverter; the engine consumes its route instruction there."""
        self.routes.pop((item_id, node_id), None)


class Rig:
    """A reset baseline wired to a ``Plant``: each ``tick`` plays one engine tick without the transport.

    The parcels a test says are standing at diverter heads are shown to the controller exactly as the
    engine would show them (sorted by item id, with the pending exit and its source), and whatever the
    controller answers is applied to the plant before the next tick.
    """

    def __init__(self, baseline: str, scenario: dict, limits: dict | None = None) -> None:
        self.info = static_info(scenario, limits)
        self.controller = new_controller(baseline)
        self.controller.reset(self.info)
        self.plant = Plant(self.info)

    def tick(self, tick: int, *waiting: tuple[Item, str], stuck: dict[str, int] | None = None) -> list[dict]:
        """One tick with ``(item, diverter id)`` pairs at diverter heads; returns the actions as wire dicts.

        ``stuck`` maps a diverter id to the exit it is stuck on, as the engine would show it.
        """
        stuck = stuck or {}
        waiting = sorted(waiting, key=lambda pair: pair[0].id)
        decisions = [self.plant.decision(item, node, stuck.get(node)) for item, node in waiting]
        actions = self.controller.step(make_obs(tick, [item for item, _ in waiting], decisions))
        self.plant.apply(actions)
        return [action.to_wire() for action in actions]
