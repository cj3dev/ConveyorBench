"""Test-only sanity yardstick; never a reference controller."""

from conveyorbench.baselines.safe_static.controller import (
    CLASSES,
    SafeStaticController,
    forbidden_tags,
    slots_to_destination,
)
from conveyorbench.sdk import ops


class Probe(SafeStaticController):
    def reset(self, info):
        super().reset(info)
        self.segments = {s.id: s for s in info.layout.segments}
        self.chutes = {d.id: d.chutes for d in info.destinations}
        self.targets = {}
        self.paths = {}
        self.distances = {}
        for cls in CLASSES:
            forbidden = forbidden_tags(cls)
            for chutes in self.chutes.values():
                for chute in chutes:
                    dist = slots_to_destination(info, {chute}, forbidden)
                    self.distances[cls, chute] = dist
                    for node in info.layout.nodes:
                        if node.kind != "DIVERT":
                            continue
                        choices = []
                        for i, sid in enumerate(node.exits):
                            seg = self.segments[sid]
                            if not forbidden.intersection(seg.tags) and seg.to_node in dist:
                                choices.append((seg.length + dist[seg.to_node], i))
                        if choices:
                            self.paths[cls, chute, node.id] = min(choices)[1]

    def candidates(self, item, node):
        cls = item.hazmat, item.weight == "H"
        return [c for c in self.chutes[item.dest] if (cls, c, node) in self.paths]

    def routes_needed(self, obs):
        if not self.routes_fit:
            return []
        items = {item.id: item for item in obs.items}
        routes = []
        for decision in obs.decisions:
            item = items[decision.item]
            if decision.pending["source"] == "STUCK":
                continue
            choices = self.candidates(item, decision.node)
            chute = self.choose(item, decision.node, choices)
            wanted = (
                self.paths[(item.hazmat, item.weight == "H"), chute, decision.node]
                if chute
                else self.nodes[decision.node].default_exit
            )
            routes.append(ops.Route(item=item.id, node=decision.node, exit=wanted))
        return routes

    def step(self, obs):
        # Count chute-feed reservations to avoid filling a bin behind an item
        # already on its final feed. This is current state, never future demand.
        self.fills = {c.id: c.fill for c in obs.chutes}
        for item in obs.items:
            if item.at.seg:
                target = self.segments[item.at.seg].to_node
                if target in self.fills:
                    self.fills[target] += 1
        queues = {q.dock: q.len for q in obs.queues}
        inlet = {n.out: queues.get(n.id, 0) for n in self.nodes.values() if n.kind == "INDUCT"}
        actions = super().step(obs)
        for node in self.nodes.values():
            if node.kind == "MERGE" and any(s in inlet for s in node.incoming):
                # Drain returns first so recirculation cannot block its own
                # exit; among docks, always favour the longest current queue.
                order = sorted(node.incoming, key=lambda s: (s in inlet, -inlet.get(s, 0), s))
                actions.append(ops.MergePolicy(node=node.id, policy="PRIORITY", order=order))
        return actions[: self.budget]

    def choose(self, item, node, choices):
        choices = [c for c in choices if self.fills[c] < self.nodes[c].capacity]
        previous = self.targets.get(item.id)
        # Reconsider a full bin, but do not reverse a safe route merely because
        # relative fills changed while the parcel was travelling toward it.
        if previous in choices:
            return previous
        if not choices:
            self.targets.pop(item.id, None)
            return None
        cls = item.hazmat, item.weight == "H"
        chosen = min(choices, key=lambda c: (self.fills[c], self.distances[cls, c][node], c))
        self.targets[item.id] = chosen
        return chosen
