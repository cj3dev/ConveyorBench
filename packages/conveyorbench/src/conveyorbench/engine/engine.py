from __future__ import annotations

from copy import deepcopy
from typing import ClassVar

from conveyorbench import REPLAY_FORMAT, __version__

from .actions import apply_actions
from .observe import observation
from .outcomes import classify_bin_entries, finalize_undelivered, process_departures
from .replay import ReplayWriter
from .safety import evaluate_safety
from .scenario import Scenario
from .state import EngineState, Item
from .transport import apply_moves, resolve_moves

DEFAULT_LIMITS = {
    "reset_ms": 30000,
    "step_ms": 500,
    "episode_ms": 600000,
    "max_actions_per_tick": 10000,
    "memory_mb": 1024,
}
_ABSENT = object()


class Engine:
    def __init__(
        self,
        scenario: Scenario,
        *,
        controller_seed: int,
        limits: dict | None = None,
        replay: ReplayWriter | None = None,
        controller_name: str = "anonymous",
    ) -> None:
        self.scenario = scenario
        self.state = EngineState(scenario)
        self.controller_seed = controller_seed
        self.limits = dict(DEFAULT_LIMITS)
        if limits:
            self.limits.update(limits)
        self.replay = replay or ReplayWriter(None)
        self.controller_name = "".join(c for c in controller_name if " " <= c <= "~")[:200]
        self.tick = 0
        self.done = False
        self.status = "OK"
        self._reset = False
        self._broken = False
        self._feedback: list[dict] = []
        self._events: list[dict] = []
        self._refused: list[int] = []
        self._status_before: dict[tuple[str, str], tuple] = {}
        self._lockout_starts: list[tuple[str, str]] = []
        self._completed = 0
        self._last_keyframe: int | None = None
        self._event_undo: list[tuple[dict, object, object]] = []
        self._queue_lengths: dict[str, int] = {}
        self._before_events_counters: dict = {}
        self._final_state: dict | None = None
        self._final_counts: dict | None = None

    def static_info(self) -> dict:
        raw = self.scenario.raw
        return deepcopy(
            {
                "horizon": self.scenario.horizon,
                "tick_seconds": 1,
                "controller_seed": self.controller_seed,
                "layout": raw["layout"],
                "destinations": raw["destinations"],
                "trucks": raw["trucks"],
                "objectives": self.scenario.objectives,
                "forecast": self.scenario.forecast,
                "limits": dict(self.limits),
            }
        )

    def reset(self) -> dict:
        if self._reset:
            raise RuntimeError("engine already reset")
        try:
            return self._reset_episode()
        except BaseException:
            self._broken = True
            raise

    def _reset_episode(self) -> dict:
        self._reset = True
        self.replay.write_header(
            {
                "type": "header",
                "format": REPLAY_FORMAT,
                "engine_version": __version__,
                "rules_version": self.scenario.raw["rules_version"],
                "scenario_id": self.scenario.id,
                "scenario_sha256": self.scenario.sha256,
                "controller": {"name": self.controller_name},
                "controller_seed": self.controller_seed,
                "horizon": self.scenario.horizon,
                "keyframe_every": 60,
                "layout": self.scenario.raw["layout"],
                "destinations": self.scenario.raw["destinations"],
                "trucks": self.scenario.raw["trucks"],
                "objectives": self.scenario.objectives,
            }
        )
        self._begin_tick(0)
        return observation(self.state, 0, [])

    def step(self, actions: list) -> dict | None:
        if not self._reset or self.done or self._broken:
            raise RuntimeError("engine is not active")
        try:
            return self._step(actions)
        except BaseException:
            self._broken = True
            raise

    def _step(self, actions: list) -> dict | None:
        if not isinstance(actions, list):
            actions = [actions]
        for action in actions[: self.limits["max_actions_per_tick"]]:
            key = self._status_key_of_action(action)
            if key is not None:
                self._snapshot_status(key)
        act, next_feedback, notes = apply_actions(
            self.state, actions, self.tick, self.limits["max_actions_per_tick"]
        )
        moves = resolve_moves(self.state)
        apply_moves(self.state, moves)
        deliveries = classify_bin_entries(self.state, moves.bins)
        departures = process_departures(self.state, self.tick)
        violations = evaluate_safety(self.state, moves, self._lockout_starts)
        record = {
            "type": "tick",
            "t": self.tick,
            "ev": self._events,
            "act": act,
            "rf": self._refused,
            "mv": moves.advances,
            "tx": [list(x) for x in moves.transfers],
            "dl": deliveries,
            "dep": departures,
            "st": self._net_status_changes(),
            "vio": violations,
            "note": notes,
        }
        self.replay._write_engine_tick(record)
        completed_tick = self.tick
        self._completed += 1
        if completed_tick == self.scenario.horizon - 1:
            finalize_undelivered(self.state)
            self._write_keyframe(completed_tick)
            self.tick = self.scenario.horizon
            self._finish("OK")
            return None
        if (completed_tick + 1) % 60 == 0:
            self._write_keyframe(completed_tick)
        self.tick += 1
        self._feedback = next_feedback
        self._begin_tick(self.tick)
        return observation(self.state, self.tick, self._feedback)

    def abort(self, status: str) -> None:
        if self.done and not self._broken:
            return
        if self._broken or self.replay.closed:
            self.status = status
            self.done = True
            return
        if not self._reset:
            return
        try:
            self._abort(status)
        except BaseException:
            self._broken = True
            self.done = True
            self.status = status
            raise

    def _abort(self, status: str) -> None:
        # Phase 1 of the pending tick has already run for observation. It has no
        # tick record, so its arrivals/faults/lockouts must not enter the final
        # keyframe or metrics. Only now reconstruct the completed prefix from
        # the narrow phase-1 undo log; normal ticks never build an extra keyframe.
        if self._completed:
            self._final_state = self._recorded_prefix_state()
        finalize_undelivered(self.state)
        self._final_counts = dict(self._before_events_counters)
        self._final_counts["undelivered"] = (
            sum(self.state.outcomes.get(int(i)) == "UNDELIVERED" for i in self._final_state["items"])
            if self._final_state is not None
            else 0
        )
        if self._completed and self._last_keyframe != self.tick - 1:
            self._write_keyframe(self.tick - 1)
        self._finish(status)

    def summary(self) -> dict:
        fingerprint = self.replay.previous or "0" * 64
        return {
            "status": self.status,
            "ticks": self._completed,
            "fingerprint": fingerprint,
            "counts": self._counts(),
        }

    def keyframe_state(self, tick: int | None = None) -> dict:
        if self._final_state is not None:
            return deepcopy(self._final_state)
        t = self.tick if tick is None else tick
        active = {item for queue in self.state.queues.values() for item in queue}
        active.update(item for belt in self.state.belts.values() for item in belt if item is not None)
        active.update(item for bin_ in self.state.bins.values() for item in bin_)
        belts = {
            seg: [[slot, item] for slot, item in enumerate(self.state.belts[seg]) if item is not None]
            for seg in sorted(self.state.belts)
        }
        belts = {k: v for k, v in belts.items() if v}
        queues = {
            dock: list(self.state.queues[dock])
            for dock in sorted(self.state.queues)
            if self.state.queues[dock]
        }
        bins = {
            chute: list(self.state.bins[chute]) for chute in sorted(self.state.bins) if self.state.bins[chute]
        }
        items = {
            str(i): [
                self.state.items[i].dest,
                self.state.items[i].prio,
                self.state.items[i].hazmat,
                self.state.items[i].weight,
                self.state.items[i].due_truck,
                self.state.items[i].arrival,
            ]
            for i in sorted(active)
        }
        ctrl = {
            "stopped": [s for s in sorted(self.state.ctrl_run) if not self.state.ctrl_run[s]],
            "merges": {
                n: list(self.state.merge_policy[n][1])
                for n in sorted(self.state.merge_policy)
                if self.state.merge_policy[n][0] == "PRIORITY"
            },
            "routes": [[item, node, exit_] for (item, node), exit_ in sorted(self.state.routes.items())],
            "tables": {n: dict(sorted(table.items())) for n, table in sorted(self.state.tables.items())},
        }
        faults = {
            "seg": {s: sorted(events) for s, events in sorted(self.state.segment_faults.items()) if events},
            "stuck": {
                n: [min(events), events[min(events)]]
                for n, events in sorted(self.state.stuck.items())
                if events
            },
            "chute": {c: sorted(events) for c, events in sorted(self.state.chute_blocks.items()) if events},
            "lockout": {s: sorted(events) for s, events in sorted(self.state.lockouts.items()) if events},
        }
        trucks = [
            [d, i, at]
            for (d, i), at in sorted(self.state.trucks.items())
            if (d, i) not in self.state.departed
        ]
        return {
            "t": t,
            "belts": belts,
            "queues": queues,
            "bins": bins,
            "items": items,
            "ctrl": ctrl,
            "faults": faults,
            "rr": dict(sorted(self.state.rr.items())),
            "trucks": trucks,
            "announced": sorted(self.state.announcements),
            "counters": dict(self.state.counters),
        }

    def _begin_tick(self, tick: int) -> None:
        self._events = list(self.scenario.events_by_tick.get(tick, ()))
        self._event_undo = []
        self._queue_lengths = {}
        self._before_events_counters = dict(self.state.counters)
        self._refused = []
        self._status_before = {}
        self._lockout_starts = []
        for event in self._events:
            for key in self._status_keys_of_event(event):
                self._snapshot_status(key)
        for event in self._events:
            self._apply_event(event)

    def _event_value(self, mapping: dict, key: object, value: object = _ABSENT) -> None:
        self._event_undo.append((mapping, key, mapping.get(key, _ABSENT)))
        if value is _ABSENT:
            mapping.pop(key, None)
        else:
            mapping[key] = value

    def _recorded_prefix_state(self) -> dict:
        # Observation indexes are not used by keyframe_state. Leave them intact
        # while temporarily projecting the plant back across phase 1, then
        # restore everything so abort still finalizes the observed items too.
        redo = []
        tails = {}
        counters = self.state.counters
        try:
            for mapping, key, old in reversed(self._event_undo):
                redo.append((mapping, key, mapping.get(key, _ABSENT)))
                if old is _ABSENT:
                    mapping.pop(key, None)
                else:
                    mapping[key] = old
            for dock, length in self._queue_lengths.items():
                queue = self.state.queues[dock]
                tails[dock] = queue[length:]
                del queue[length:]
            self.state.counters = self._before_events_counters
            return self.keyframe_state(self._completed - 1)
        finally:
            self.state.counters = counters
            for dock, tail in tails.items():
                self.state.queues[dock].extend(tail)
            for mapping, key, value in reversed(redo):
                if value is _ABSENT:
                    mapping.pop(key, None)
                else:
                    mapping[key] = value

    def _apply_event(self, event: dict) -> None:
        kind = event["kind"]
        if kind == "ARRIVAL":
            item = Item(
                event["item"],
                event["dest"],
                event["prio"],
                event["hazmat"],
                event["weight"],
                event["due_truck"],
                event["t"],
            )
            self._event_value(self.state.items, item.id, item)
            self.state.counters["arrived"] += 1
            queue = self.state.queues[event["dock"]]
            if len(queue) < self.state.layout.nodes[event["dock"]]["queue_capacity"]:
                self._queue_lengths.setdefault(event["dock"], len(queue))
                queue.append(item.id)
                if self.state._obs_ready:
                    self.state._index_item(item.id, {"queue": event["dock"], "pos": len(queue) - 1})
            else:
                self._event_value(self.state.outcomes, item.id, "REFUSED")
                self.state.counters["refused"] += 1
                self._refused.append(item.id)
            return
        event_id = event.get("event", "")
        if kind == "SEGMENT_FAULT_START":
            self._event_value(self.state.segment_faults[event["seg"]], event_id, True)
        elif kind == "SEGMENT_FAULT_END":
            self._event_value(self.state.segment_faults[event["seg"]], event_id)
        elif kind == "DIVERTER_STUCK_START":
            self._event_value(self.state.stuck[event["node"]], event_id, event["exit"])
        elif kind == "DIVERTER_STUCK_END":
            self._event_value(self.state.stuck[event["node"]], event_id)
        elif kind == "CHUTE_BLOCK_START":
            self._event_value(self.state.chute_blocks[event["chute"]], event_id, True)
        elif kind == "CHUTE_BLOCK_END":
            self._event_value(self.state.chute_blocks[event["chute"]], event_id)
        elif kind == "ANNOUNCE_MAINTENANCE":
            self._event_value(
                self.state.announcements,
                event_id,
                {
                    "kind": "MAINTENANCE",
                    "event": event_id,
                    "segments": list(event["segments"]),
                    "start": event["start"],
                    "end": event["end"],
                    "announced_at": event["t"],
                },
            )
        elif kind == "LOCKOUT_START":
            for seg in sorted(event["segments"]):
                self._event_value(self.state.lockouts[seg], event_id, True)
                self._lockout_starts.append((event_id, seg))
        elif kind == "LOCKOUT_END":
            for seg in sorted(event["segments"]):
                self._event_value(self.state.lockouts[seg], event_id)
            self._event_value(self.state.announcements, event_id)
        elif kind == "TRUCK_UPDATE":
            self._event_value(self.state.trucks, (event["dest"], event["index"]), event["departs_at"])
            for item_id in self.state._obs_ids:
                item = self.state._obs_items[item_id]
                if item["dest"] == event["dest"] and item["due_truck"] == event["index"]:
                    item["due_tick"] = event["departs_at"]

    # Status changes (spec 03 section 3.2, schema StatusChange): `st` lists only NET changes of an
    # entity's effective status over the tick (phase 1 events and phase 4 actions combined), sorted by
    # kind (seg, div, chute, merge) then id. Entities that end the tick as they began are omitted.
    _STATUS_KIND_ORDER: ClassVar[dict[str, int]] = {"seg": 0, "div": 1, "chute": 2, "merge": 3}

    def _status_of(self, key: tuple[str, str]) -> tuple:
        kind, ident = key
        if kind == "seg":
            return (self.state.segment_state(ident),)
        if kind == "div":
            stuck_exit = self.state.stuck_exit(ident)
            return ("OK", None) if stuck_exit is None else ("STUCK", stuck_exit)
        if kind == "chute":
            return (self.state.chute_status(ident),)
        policy, order = self.state.merge_policy[ident]
        return (policy, list(order) if policy == "PRIORITY" else None)

    def _snapshot_status(self, key: tuple[str, str]) -> None:
        if key not in self._status_before:
            self._status_before[key] = self._status_of(key)

    def _status_keys_of_event(self, event: dict) -> list[tuple[str, str]]:
        kind = event["kind"]
        if kind in ("SEGMENT_FAULT_START", "SEGMENT_FAULT_END"):
            return [("seg", event["seg"])]
        if kind in ("DIVERTER_STUCK_START", "DIVERTER_STUCK_END"):
            return [("div", event["node"])]
        if kind in ("CHUTE_BLOCK_START", "CHUTE_BLOCK_END"):
            return [("chute", event["chute"])]
        if kind in ("LOCKOUT_START", "LOCKOUT_END"):
            return [("seg", seg) for seg in event["segments"]]
        return []

    def _status_key_of_action(self, action: object) -> tuple[str, str] | None:
        # Over-approximation is harmless: snapshotting an entity that does not change emits nothing.
        if not isinstance(action, dict):
            return None
        op = action.get("op")
        if op == "segment":
            seg = action.get("seg")
            if isinstance(seg, str) and seg in self.state.ctrl_run:
                return ("seg", seg)
        elif op == "merge_policy":
            node = action.get("node")
            if isinstance(node, str) and node in self.state.merge_policy:
                return ("merge", node)
        return None

    def _net_status_changes(self) -> list[list]:
        changes = []
        for key in sorted(self._status_before, key=lambda k: (self._STATUS_KIND_ORDER[k[0]], k[1])):
            after = self._status_of(key)
            if after != self._status_before[key]:
                changes.append([key[0], key[1], *after])
        return changes

    def _write_keyframe(self, tick: int) -> None:
        state = self.keyframe_state(tick)
        self.replay._write_engine_keyframe(tick, state)
        self._last_keyframe = tick

    def _counts(self) -> dict:
        if self._final_counts is not None:
            return dict(self._final_counts)
        result = dict(self.state.counters)
        result["undelivered"] = sum(value == "UNDELIVERED" for value in self.state.outcomes.values())
        return result

    def _finish(self, status: str) -> None:
        self.status = status
        self.done = True
        self.replay.write_footer(ticks=self._completed, status=status, engine_metrics=self._counts())
