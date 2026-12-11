"""Typed helpers for constructing schema-valid controller actions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class Route:
    item: int
    node: str
    exit: int

    def to_wire(self) -> dict:
        return {"op": "route", "item": self.item, "node": self.node, "exit": self.exit}


@dataclass(frozen=True, slots=True)
class Unroute:
    item: int
    node: str

    def to_wire(self) -> dict:
        return {"op": "unroute", "item": self.item, "node": self.node}


@dataclass(frozen=True, slots=True)
class SetTable:
    node: str
    table: Mapping[str, int]

    def to_wire(self) -> dict:
        return {"op": "set_table", "node": self.node, "table": dict(self.table)}


@dataclass(frozen=True, slots=True)
class MergePolicy:
    node: str
    policy: Literal["ROUND_ROBIN", "PRIORITY"] = "ROUND_ROBIN"
    order: Sequence[str] | None = None

    def to_wire(self) -> dict:
        wire = {"op": "merge_policy", "node": self.node, "policy": self.policy}
        if self.policy == "PRIORITY":
            wire["order"] = list(self.order or ())
        return wire


@dataclass(frozen=True, slots=True)
class Segment:
    seg: str
    run: bool

    def to_wire(self) -> dict:
        return {"op": "segment", "seg": self.seg, "run": self.run}


@dataclass(frozen=True, slots=True)
class Note:
    text: str
    item: int | None = None
    node: str | None = None
    seg: str | None = None

    def __post_init__(self) -> None:
        if sum(value is not None for value in (self.item, self.node, self.seg)) > 1:
            raise ValueError("note accepts at most one anchor")

    def to_wire(self) -> dict:
        wire: dict = {"op": "note", "text": self.text}
        for key in ("item", "node", "seg"):
            value = getattr(self, key)
            if value is not None:
                wire["anchor"] = {key: value}
        return wire


type Action = Route | Unroute | SetTable | MergePolicy | Segment | Note
