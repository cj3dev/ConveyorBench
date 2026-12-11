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
            choices = self.candidates(item, decision.node)
            chute = self.choose(item, decision.node, choices)
            wanted = (
                self.paths[(item.hazmat, item.weight == "H"), chute, decision.node]
                if chute
                else self.nodes[decision.node].default_exit
            )
            routes.append(ops.Route(item=item.id, node=decision.node, exit=wanted))
        return routes

    def choose(self, item, node, choices):
        return choices[item.id % len(choices)] if choices else None
