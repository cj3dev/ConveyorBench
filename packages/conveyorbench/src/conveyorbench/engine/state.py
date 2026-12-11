from __future__ import annotations

from bisect import bisect_left, insort
from dataclasses import dataclass

from .scenario import Scenario


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    dest: str
    prio: str
    hazmat: bool
    weight: str
    due_truck: int
    arrival: int


class EngineState:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.layout = scenario.layout
        # Layout entity ids are fixed for the episode. Cache their canonical order,
        # but read mutable status, capacities and contents from state each tick.
        self.segment_ids = tuple(sorted(self.layout.segments))
        self.node_ids = tuple(sorted(self.layout.nodes))
        self.items: dict[int, Item] = {}
        self.belts: dict[str, list[int | None]] = {
            seg_id: [None] * seg["length"] for seg_id, seg in sorted(self.layout.segments.items())
        }
        self.queues: dict[str, list[int]] = {
            node_id: [] for node_id, node in sorted(self.layout.nodes.items()) if node["kind"] == "INDUCT"
        }
        self.bins: dict[str, list[int]] = {
            node_id: [] for node_id, node in sorted(self.layout.nodes.items()) if node["kind"] == "CHUTE"
        }
        self.ctrl_run = {seg_id: True for seg_id in sorted(self.layout.segments)}
        self.merge_policy: dict[str, tuple[str, tuple[str, ...]]] = {
            node_id: ("ROUND_ROBIN", tuple(node["in"]))
            for node_id, node in sorted(self.layout.nodes.items())
            if node["kind"] == "MERGE"
        }
        self.rr = {node_id: -1 for node_id in self.merge_policy}
        self.routes: dict[tuple[int, str], int] = {}
        self.tables: dict[str, dict[str, int]] = {}
        self.segment_faults: dict[str, dict[str, bool]] = {seg: {} for seg in sorted(self.layout.segments)}
        self.lockouts: dict[str, dict[str, bool]] = {seg: {} for seg in sorted(self.layout.segments)}
        self.stuck: dict[str, dict[str, int]] = {
            node_id: {} for node_id, node in sorted(self.layout.nodes.items()) if node["kind"] == "DIVERT"
        }
        self.chute_blocks: dict[str, dict[str, bool]] = {chute: {} for chute in sorted(self.bins)}
        self.trucks = {(dest, index): tick for dest, index, tick in scenario.trucks}
        self.departed: set[tuple[str, int]] = set()
        self.announcements: dict[str, dict] = {}
        self.outcomes: dict[int, str] = {}
        self.loto_counted: set[int] = set()
        self.counters = {k: 0 for k in ("arrived", "on_time", "late", "missorted", "refused", "s1", "s2")}
        # Episode-wide diagnostic retention budget, not simulation/wire state.
        self.retained_reject_body_bytes = 0
        self._tick_reject_body_bytes = 0
        self._tick_reject_body_budget_exhausted = False
        self._reject_body_budget_exhausted = False
        # Observation templates cover queues and belts only. Initialized lazily so
        # synthetic states can be populated before reset; afterward arrivals,
        # apply_moves and TRUCK_UPDATE maintain them. Never return these dicts.
        self._obs_ready = False
        self._obs_ids: list[int] = []
        self._obs_items: dict[int, dict] = {}

    def _index_item(self, item_id: int, at: dict) -> None:
        item = self.items[item_id]
        self._obs_items[item_id] = {
            "id": item_id,
            "at": at,
            "dest": item.dest,
            "prio": item.prio,
            "hazmat": item.hazmat,
            "weight": item.weight,
            "arrival": item.arrival,
            "due_truck": item.due_truck,
            "due_tick": self.trucks[(item.dest, item.due_truck)],
        }
        insort(self._obs_ids, item_id)

    def _unindex_item(self, item_id: int) -> None:
        del self._obs_items[item_id]
        self._obs_ids.pop(bisect_left(self._obs_ids, item_id))

    def segment_running(self, seg_id: str) -> bool:
        return self.ctrl_run[seg_id] and not self.segment_faults[seg_id] and not self.lockouts[seg_id]

    def segment_state(self, seg_id: str) -> str:
        if self.lockouts[seg_id]:
            return "LOCKED_OUT"
        if self.segment_faults[seg_id]:
            return "FAULTED"
        if not self.ctrl_run[seg_id]:
            return "STOPPED"
        return "RUNNING"

    def chute_status(self, chute: str) -> str:
        return "BLOCKED" if self.chute_blocks[chute] else "OK"

    def stuck_exit(self, node: str) -> int | None:
        active = self.stuck[node]
        if not active:
            return None
        return active[min(active)]

    def location(self, item_id: int) -> tuple[str, str, int] | None:
        if self._obs_ready:
            item = self._obs_items.get(item_id)
            if item is not None:
                at = item["at"]
                if "seg" in at:
                    return ("seg", at["seg"], at["slot"])
                return ("queue", at["queue"], at["pos"])
            return None
        # Standalone transport tests may populate physical state without observing
        # it. The active Engine initializes the maintained indexes at reset().
        for dock in sorted(self.queues):
            try:
                return ("queue", dock, self.queues[dock].index(item_id))
            except ValueError:
                pass
        for seg in sorted(self.belts):
            try:
                return ("seg", seg, self.belts[seg].index(item_id))
            except ValueError:
                pass
        for chute in sorted(self.bins):
            try:
                return ("bin", chute, self.bins[chute].index(item_id))
            except ValueError:
                pass
        return None


def divert_choice(state: EngineState, item_id: int, node_id: str) -> tuple[int, str]:
    stuck = state.stuck_exit(node_id)
    if stuck is not None:
        return stuck, "STUCK"
    instruction = state.routes.get((item_id, node_id))
    if instruction is not None:
        return instruction, "ITEM"
    item = state.items[item_id]
    table = state.tables.get(node_id, {})
    if item.dest in table:
        return table[item.dest], "TABLE"
    return state.layout.nodes[node_id]["default_exit"], "DEFAULT"
