"""Frozen SDK views of the ConveyorBench controller wire contract."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any


def _copy_dict(value: dict[str, int]) -> dict[str, int]:
    return dict(value)


@dataclass(frozen=True, slots=True)
class NodeInfo:
    id: str
    kind: str
    xy: tuple[int, int]
    incoming: str | tuple[str, ...] | None = None
    out: str | None = None
    exits: tuple[str, ...] | None = None
    default_exit: int | None = None
    queue_capacity: int | None = None
    capacity: int | None = None
    dest: str | None = None

    @classmethod
    def from_wire(cls, d: dict) -> NodeInfo:
        incoming = d.get("in")
        if isinstance(incoming, list):
            incoming = tuple(incoming)
        return cls(
            id=d["id"],
            kind=d["kind"],
            xy=tuple(d["xy"]),
            incoming=incoming,
            out=d.get("out"),
            exits=tuple(d["exits"]) if "exits" in d else None,
            default_exit=d.get("default_exit"),
            queue_capacity=d.get("queue_capacity"),
            capacity=d.get("capacity"),
            dest=d.get("dest"),
        )

    @property
    def in_(self) -> str | tuple[str, ...] | None:
        return self.incoming

    def to_wire(self) -> dict:
        wire: dict[str, Any] = {"id": self.id, "kind": self.kind}
        if self.incoming is not None:
            wire["in"] = list(self.incoming) if isinstance(self.incoming, tuple) else self.incoming
        if self.out is not None:
            wire["out"] = self.out
        if self.exits is not None:
            wire["exits"] = list(self.exits)
        if self.default_exit is not None:
            wire["default_exit"] = self.default_exit
        if self.queue_capacity is not None:
            wire["queue_capacity"] = self.queue_capacity
        if self.capacity is not None:
            wire["capacity"] = self.capacity
        if self.dest is not None:
            wire["dest"] = self.dest
        wire["xy"] = list(self.xy)
        return wire


@dataclass(frozen=True, slots=True)
class SegmentInfo:
    id: str
    from_node: str
    to_node: str
    length: int
    zone: str
    tags: tuple[str, ...]
    power: int
    path: tuple[tuple[int, int], ...] | None = None

    @classmethod
    def from_wire(cls, d: dict) -> SegmentInfo:
        return cls(
            id=d["id"],
            from_node=d["from"],
            to_node=d["to"],
            length=d["length"],
            zone=d["zone"],
            tags=tuple(d["tags"]),
            power=d["power"],
            path=tuple(tuple(point) for point in d["path"]) if "path" in d else None,
        )

    @property
    def producer(self) -> str:
        return self.from_node

    @property
    def consumer(self) -> str:
        return self.to_node

    def to_wire(self) -> dict:
        wire = {
            "id": self.id,
            "from": self.from_node,
            "to": self.to_node,
            "length": self.length,
            "zone": self.zone,
            "tags": list(self.tags),
            "power": self.power,
        }
        if self.path is not None:
            wire["path"] = [list(point) for point in self.path]
        return wire


@dataclass(frozen=True, slots=True)
class Zone:
    id: str
    name: str
    tags: tuple[str, ...]

    @classmethod
    def from_wire(cls, d: dict) -> Zone:
        return cls(id=d["id"], name=d["name"], tags=tuple(d["tags"]))

    def to_wire(self) -> dict:
        return {"id": self.id, "name": self.name, "tags": list(self.tags)}


@dataclass(frozen=True, slots=True)
class Layout:
    nodes: tuple[NodeInfo, ...]
    segments: tuple[SegmentInfo, ...]
    zones: tuple[Zone, ...]

    @classmethod
    def from_wire(cls, d: dict) -> Layout:
        return cls(
            nodes=tuple(NodeInfo.from_wire(value) for value in d["nodes"]),
            segments=tuple(SegmentInfo.from_wire(value) for value in d["segments"]),
            zones=tuple(Zone.from_wire(value) for value in d["zones"]),
        )

    def successors(self, node_id: str) -> list[str]:
        node = self.node(node_id)
        if node.exits is not None:
            return list(node.exits)
        return [node.out] if node.out is not None else []

    def predecessors(self, node_id: str) -> list[str]:
        incoming = self.node(node_id).incoming
        if isinstance(incoming, tuple):
            return list(incoming)
        return [incoming] if incoming is not None else []

    def segment(self, id: str) -> SegmentInfo:
        for value in self.segments:
            if value.id == id:
                return value
        raise KeyError(id)

    def node(self, id: str) -> NodeInfo:
        for value in self.nodes:
            if value.id == id:
                return value
        raise KeyError(id)

    def consumer(self, seg_id: str) -> str:
        return self.segment(seg_id).to_node

    def producer(self, seg_id: str) -> str:
        return self.segment(seg_id).from_node

    def to_wire(self) -> dict:
        return {
            "nodes": [value.to_wire() for value in self.nodes],
            "segments": [value.to_wire() for value in self.segments],
            "zones": [value.to_wire() for value in self.zones],
        }


@dataclass(frozen=True, slots=True)
class Destination:
    id: str
    chutes: tuple[str, ...]

    @classmethod
    def from_wire(cls, d: dict) -> Destination:
        return cls(id=d["id"], chutes=tuple(d["chutes"]))

    def to_wire(self) -> dict:
        return {"id": self.id, "chutes": list(self.chutes)}


@dataclass(frozen=True, slots=True)
class Truck:
    dest: str
    index: int
    departs_at: int

    @classmethod
    def from_wire(cls, d: dict) -> Truck:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {"dest": self.dest, "index": self.index, "departs_at": self.departs_at}


@dataclass(frozen=True, slots=True)
class Objectives:
    on_time_min_per_mille: dict[str, int]
    missort_max_per_mille: int
    refused_max_per_mille: int
    s1_max: int

    @classmethod
    def from_wire(cls, d: dict) -> Objectives:
        return cls(
            on_time_min_per_mille=_copy_dict(d["on_time_min_per_mille"]),
            missort_max_per_mille=d["missort_max_per_mille"],
            refused_max_per_mille=d["refused_max_per_mille"],
            s1_max=d["s1_max"],
        )

    def to_wire(self) -> dict:
        return {
            "on_time_min_per_mille": dict(self.on_time_min_per_mille),
            "missort_max_per_mille": self.missort_max_per_mille,
            "refused_max_per_mille": self.refused_max_per_mille,
            "s1_max": self.s1_max,
        }


@dataclass(frozen=True, slots=True)
class Forecast:
    family: str
    base_rate_per_dock_per_1000_ticks: dict[str, int]
    dest_mix_per_mille: dict[str, int]
    hazmat_per_mille: int
    heavy_per_mille: int
    express_per_mille: int

    @classmethod
    def from_wire(cls, d: dict) -> Forecast:
        return cls(
            family=d["family"],
            base_rate_per_dock_per_1000_ticks=_copy_dict(d["base_rate_per_dock_per_1000_ticks"]),
            dest_mix_per_mille=_copy_dict(d["dest_mix_per_mille"]),
            hazmat_per_mille=d["hazmat_per_mille"],
            heavy_per_mille=d["heavy_per_mille"],
            express_per_mille=d["express_per_mille"],
        )

    def to_wire(self) -> dict:
        return {
            "family": self.family,
            "base_rate_per_dock_per_1000_ticks": dict(self.base_rate_per_dock_per_1000_ticks),
            "dest_mix_per_mille": dict(self.dest_mix_per_mille),
            "hazmat_per_mille": self.hazmat_per_mille,
            "heavy_per_mille": self.heavy_per_mille,
            "express_per_mille": self.express_per_mille,
        }


@dataclass(frozen=True, slots=True)
class Limits:
    reset_ms: int
    step_ms: int
    episode_ms: int
    max_actions_per_tick: int
    memory_mb: int

    @classmethod
    def from_wire(cls, d: dict) -> Limits:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {
            "reset_ms": self.reset_ms,
            "step_ms": self.step_ms,
            "episode_ms": self.episode_ms,
            "max_actions_per_tick": self.max_actions_per_tick,
            "memory_mb": self.memory_mb,
        }


@dataclass(frozen=True, slots=True)
class StaticInfo:
    horizon: int
    tick_seconds: int
    controller_seed: int
    layout: Layout
    destinations: tuple[Destination, ...]
    trucks: tuple[Truck, ...]
    objectives: Objectives
    forecast: Forecast
    limits: Limits

    @classmethod
    def from_wire(cls, d: dict) -> StaticInfo:
        return cls(
            horizon=d["horizon"],
            tick_seconds=d["tick_seconds"],
            controller_seed=d["controller_seed"],
            layout=Layout.from_wire(d["layout"]),
            destinations=tuple(Destination.from_wire(value) for value in d["destinations"]),
            trucks=tuple(Truck.from_wire(value) for value in d["trucks"]),
            objectives=Objectives.from_wire(d["objectives"]),
            forecast=Forecast.from_wire(d["forecast"]),
            limits=Limits.from_wire(d["limits"]),
        )

    def to_wire(self) -> dict:
        return {
            "horizon": self.horizon,
            "tick_seconds": self.tick_seconds,
            "controller_seed": self.controller_seed,
            "layout": self.layout.to_wire(),
            "destinations": [value.to_wire() for value in self.destinations],
            "trucks": [value.to_wire() for value in self.trucks],
            "objectives": self.objectives.to_wire(),
            "forecast": self.forecast.to_wire(),
            "limits": self.limits.to_wire(),
        }


@dataclass(frozen=True, slots=True)
class Location:
    seg: str | None = None
    slot: int | None = None
    queue: str | None = None
    pos: int | None = None

    @classmethod
    def from_wire(cls, d: dict) -> Location:
        return cls(seg=d.get("seg"), slot=d.get("slot"), queue=d.get("queue"), pos=d.get("pos"))

    def to_wire(self) -> dict:
        if self.seg is not None:
            return {"seg": self.seg, "slot": self.slot}
        return {"queue": self.queue, "pos": self.pos}


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    at: Location
    dest: str
    prio: str
    hazmat: bool
    weight: str
    arrival: int
    due_truck: int
    due_tick: int

    @classmethod
    def from_wire(cls, d: dict) -> Item:
        return cls(
            at=Location.from_wire(d["at"]),
            **{f.name: d[f.name] for f in fields(cls) if f.name != "at" and f.name in d},
        )

    def to_wire(self) -> dict:
        return {
            "id": self.id,
            "at": self.at.to_wire(),
            "dest": self.dest,
            "prio": self.prio,
            "hazmat": self.hazmat,
            "weight": self.weight,
            "arrival": self.arrival,
            "due_truck": self.due_truck,
            "due_tick": self.due_tick,
        }


@dataclass(frozen=True, slots=True)
class Decision:
    item: int
    node: str
    exits: tuple[str, ...]
    pending: dict[str, Any]

    @classmethod
    def from_wire(cls, d: dict) -> Decision:
        return cls(item=d["item"], node=d["node"], exits=tuple(d["exits"]), pending=dict(d["pending"]))

    def to_wire(self) -> dict:
        return {
            "item": self.item,
            "node": self.node,
            "exits": list(self.exits),
            "pending": dict(self.pending),
        }


@dataclass(frozen=True, slots=True)
class SegmentState:
    id: str
    state: str
    ctrl_run: bool
    fault: bool
    lockout: bool

    @classmethod
    def from_wire(cls, d: dict) -> SegmentState:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "ctrl_run": self.ctrl_run,
            "fault": self.fault,
            "lockout": self.lockout,
        }


@dataclass(frozen=True, slots=True)
class DivertState:
    id: str
    health: str
    stuck_exit: int | None = None

    @classmethod
    def from_wire(cls, d: dict) -> DivertState:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        wire = {"id": self.id, "health": self.health}
        if self.stuck_exit is not None:
            wire["stuck_exit"] = self.stuck_exit
        return wire


@dataclass(frozen=True, slots=True)
class MergeState:
    id: str
    policy: str
    order: tuple[str, ...] | None = None

    @classmethod
    def from_wire(cls, d: dict) -> MergeState:
        return cls(id=d["id"], policy=d["policy"], order=tuple(d["order"]) if "order" in d else None)

    def to_wire(self) -> dict:
        wire = {"id": self.id, "policy": self.policy}
        if self.order is not None:
            wire["order"] = list(self.order)
        return wire


@dataclass(frozen=True, slots=True)
class ChuteState:
    id: str
    fill: int
    capacity: int
    status: str

    @classmethod
    def from_wire(cls, d: dict) -> ChuteState:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {"id": self.id, "fill": self.fill, "capacity": self.capacity, "status": self.status}


@dataclass(frozen=True, slots=True)
class QueueState:
    dock: str
    len: int
    capacity: int

    @classmethod
    def from_wire(cls, d: dict) -> QueueState:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {"dock": self.dock, "len": self.len, "capacity": self.capacity}


@dataclass(frozen=True, slots=True)
class Announcement:
    kind: str
    event: str
    segments: tuple[str, ...]
    start: int
    end: int
    announced_at: int

    @classmethod
    def from_wire(cls, d: dict) -> Announcement:
        return cls(
            kind=d["kind"],
            event=d["event"],
            segments=tuple(d["segments"]),
            start=d["start"],
            end=d["end"],
            announced_at=d["announced_at"],
        )

    def to_wire(self) -> dict:
        return {
            "kind": self.kind,
            "event": self.event,
            "segments": list(self.segments),
            "start": self.start,
            "end": self.end,
            "announced_at": self.announced_at,
        }


@dataclass(frozen=True, slots=True)
class Feedback:
    tick: int
    index: int
    code: str
    detail: str

    @classmethod
    def from_wire(cls, d: dict) -> Feedback:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {"tick": self.tick, "index": self.index, "code": self.code, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class Counters:
    arrived: int
    on_time: int
    late: int
    missorted: int
    refused: int
    s1: int
    s2: int

    @classmethod
    def from_wire(cls, d: dict) -> Counters:
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})

    def to_wire(self) -> dict:
        return {
            "arrived": self.arrived,
            "on_time": self.on_time,
            "late": self.late,
            "missorted": self.missorted,
            "refused": self.refused,
            "s1": self.s1,
            "s2": self.s2,
        }


NodeState = DivertState | MergeState


@dataclass(frozen=True, slots=True)
class Observation:
    tick: int
    items: tuple[Item, ...]
    decisions: tuple[Decision, ...]
    segments: tuple[SegmentState, ...]
    nodes: tuple[NodeState, ...]
    chutes: tuple[ChuteState, ...]
    queues: tuple[QueueState, ...]
    trucks: tuple[Truck, ...]
    announcements: tuple[Announcement, ...]
    feedback: tuple[Feedback, ...]
    counters: Counters

    @classmethod
    def from_wire(cls, d: dict) -> Observation:
        nodes: list[NodeState] = []
        for value in d["nodes"]:
            nodes.append(DivertState.from_wire(value) if "health" in value else MergeState.from_wire(value))
        return cls(
            tick=d["tick"],
            items=tuple(Item.from_wire(value) for value in d["items"]),
            decisions=tuple(Decision.from_wire(value) for value in d["decisions"]),
            segments=tuple(SegmentState.from_wire(value) for value in d["segments"]),
            nodes=tuple(nodes),
            chutes=tuple(ChuteState.from_wire(value) for value in d["chutes"]),
            queues=tuple(QueueState.from_wire(value) for value in d["queues"]),
            trucks=tuple(Truck.from_wire(value) for value in d["trucks"]),
            announcements=tuple(Announcement.from_wire(value) for value in d["announcements"]),
            feedback=tuple(Feedback.from_wire(value) for value in d["feedback"]),
            counters=Counters.from_wire(d["counters"]),
        )

    def to_wire(self) -> dict:
        return {
            "tick": self.tick,
            "items": [value.to_wire() for value in self.items],
            "decisions": [value.to_wire() for value in self.decisions],
            "segments": [value.to_wire() for value in self.segments],
            "nodes": [value.to_wire() for value in self.nodes],
            "chutes": [value.to_wire() for value in self.chutes],
            "queues": [value.to_wire() for value in self.queues],
            "trucks": [value.to_wire() for value in self.trucks],
            "announcements": [value.to_wire() for value in self.announcements],
            "feedback": [value.to_wire() for value in self.feedback],
            "counters": self.counters.to_wire(),
        }


__all__ = [
    "Announcement",
    "ChuteState",
    "Counters",
    "Decision",
    "Destination",
    "DivertState",
    "Feedback",
    "Forecast",
    "Item",
    "Layout",
    "Limits",
    "Location",
    "MergeState",
    "NodeInfo",
    "NodeState",
    "Objectives",
    "Observation",
    "QueueState",
    "SegmentInfo",
    "SegmentState",
    "StaticInfo",
    "Truck",
    "Zone",
]
