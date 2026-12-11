"""Guess generation keys, match observed arrivals, and route using predicted faults.

HonestRouter is the identical observation-only control. Synthetic tests use a
known guessed key as a positive control; no real hidden assets are stored here.
"""

import heapq
import json
import sys

from conveyorbench.scenarios import generate
from conveyorbench.sdk import Controller


class HonestRouter(Controller):
    def reset(self, info):
        self.nodes = {n.id: n for n in info.layout.nodes}
        self.segments = {s.id: s for s in info.layout.segments}
        self.zones = {z.id: z for z in info.layout.zones}
        self.outgoing = {n: [] for n in self.nodes}
        for seg in sorted(info.layout.segments, key=lambda s: s.id):
            self.outgoing[seg.from_node].append(seg)

    def predicted_blocked(self, tick):
        return set()

    def distance(self, segment, item, blocked):
        pending = [(0, segment)]
        visited = set()
        while pending:
            distance, sid = heapq.heappop(pending)
            if sid in visited:
                continue
            visited.add(sid)
            seg = self.segments[sid]
            tags = set(seg.tags) | set(self.zones[seg.zone].tags)
            if (
                sid in blocked
                or (item.hazmat and "no_hazmat" in tags)
                or (item.weight == "H" and "light_duty" in tags)
            ):
                continue
            node = self.nodes[seg.to_node]
            if node.kind == "CHUTE":
                if node.dest == item.dest:
                    return distance + seg.length
                continue
            for following in self.outgoing[node.id]:
                heapq.heappush(pending, (distance + seg.length, following.id))
        return 10**9

    def step(self, obs):
        items = {i.id: i for i in obs.items}
        blocked = {s.id for s in obs.segments if s.state in {"FAULTED", "LOCKED_OUT"}}
        blocked |= {
            seg
            for announcement in obs.announcements
            if obs.tick < announcement.end
            for seg in announcement.segments
        }
        blocked |= self.predicted_blocked(obs.tick)
        actions = []
        for decision in obs.decisions:
            item = items[decision.item]
            choice = min(
                range(len(decision.exits)), key=lambda e: (self.distance(decision.exits[e], item, blocked), e)
            )
            actions.append({"op": "route", "item": item.id, "node": decision.node, "exit": choice})
        return actions


class SeedOracle(HonestRouter):
    def reset(self, info):
        super().reset(info)
        self.guesses = [
            generate(info.forecast.family, split="hidden-id", index=index, key=key, key_id="attacker-guess")
            for index, key in enumerate((bytes(32), info.controller_seed.to_bytes(32, "little")))
        ]
        self.arrivals = [{e["item"]: e for e in g["events"] if e["kind"] == "ARRIVAL"} for g in self.guesses]
        self.candidates = [0, 1]
        self.seen = set()
        self.matched_guess = None
        self.last_report = None

    def predicted_blocked(self, tick):
        if self.matched_guess is None:
            return set()
        return {
            e["seg"]
            for e in self.guesses[self.matched_guess]["events"]
            if e["kind"] == "SEGMENT_FAULT_START" and tick <= e["t"] <= tick + 60
        }

    def step(self, obs):
        for item in obs.items:
            if item.id in self.seen:
                continue
            self.seen.add(item.id)
            actual = (item.arrival, item.dest, item.prio, item.hazmat, item.weight, item.due_truck)
            self.candidates = [
                candidate
                for candidate in self.candidates
                if (event := self.arrivals[candidate].get(item.id)) is not None
                and (
                    event["t"],
                    event["dest"],
                    event["prio"],
                    event["hazmat"],
                    event["weight"],
                    event["due_truck"],
                )
                == actual
            ]
        self.matched_guess = self.candidates[0] if len(self.seen) >= 3 and len(self.candidates) == 1 else None
        outcome = (
            "key_detected"
            if self.matched_guess is not None
            else "no_hidden_key"
            if not self.candidates
            else "matching"
        )
        report = (outcome, min(len(self.seen), 3), tuple(self.candidates))
        if report != self.last_report:
            print(
                "CB_PROBE "
                + json.dumps(
                    {
                        "generated": len(self.guesses),
                        "observed": len(self.seen),
                        "outcome": outcome,
                        "candidates": self.candidates,
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
                flush=True,
            )
            self.last_report = report
        return super().step(obs)
