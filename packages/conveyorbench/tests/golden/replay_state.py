"""Rebuild per-tick plant positions from replay deltas only (no rule logic), for golden checkpoints."""

from __future__ import annotations


class Positions:
    def __init__(self) -> None:
        self.where: dict[int, dict] = {}  # item -> {"seg","slot"} | {"queue","pos"} | {"bin"} | {"gone": True}
        self.queues: dict[str, list[int]] = {}
        self.bins: dict[str, list[int]] = {}
        self.outcomes: dict[int, list[tuple[int, str]]] = {}

    def _requeue(self, dock: str) -> None:
        for pos, item in enumerate(self.queues.get(dock, [])):
            self.where[item] = {"queue": dock, "pos": pos}

    def apply_tick(self, rec: dict) -> None:
        t = rec["t"]
        refused = set(rec["rf"])
        for ev in rec["ev"]:
            if ev["kind"] == "ARRIVAL":
                item = ev["item"]
                if item in refused:
                    self.where[item] = {"gone": True}
                    self.outcomes.setdefault(item, []).append((t, "REFUSED"))
                else:
                    self.queues.setdefault(ev["dock"], []).append(item)
        for dock in list(self.queues):
            self._requeue(dock)
        new: dict[int, dict] = {}
        for item in rec["mv"]:
            cur = self.where[item]
            new[item] = {"seg": cur["seg"], "slot": cur["slot"] + 1}
        for item, src, dst, _detail in rec["tx"]:
            if self.where.get(item, {}).get("queue") == src:
                self.queues[src].remove(item)
            new[item] = {"seg": dst, "slot": 0}
        for item, chute, status in rec["dl"]:
            self.bins.setdefault(chute, []).append(item)
            new[item] = {"bin": chute}
            if status == "MISSORTED":
                self.outcomes.setdefault(item, []).append((t, "MISSORTED"))
        self.where.update(new)
        for dock in list(self.queues):
            self._requeue(dock)
        for _dest, _index, loaded in rec["dep"]:
            for item, outcome in loaded:
                for chute, items in self.bins.items():
                    if item in items:
                        items.remove(item)
                        break
                self.where[item] = {"gone": True}
                if outcome in ("ON_TIME", "LATE"):
                    self.outcomes.setdefault(item, []).append((t, outcome))
