"""Always follows the layout's default recirculation exits: never tries to deliver."""

from conveyorbench.sdk import Controller


class Recirculate(Controller):
    def reset(self, info):
        self.exits = {node.id: node.default_exit for node in info.layout.nodes if node.kind == "DIVERT"}

    def step(self, obs):
        return [
            {"op": "route", "item": d.item, "node": d.node, "exit": self.exits[d.node]}
            for d in obs.decisions
        ]
